import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import Connection, make_engine
from app.main import create_app
from app.oauth import CALLBACK, SEND, Google, Grant, GrantError
from app.setup import prepare

BASE = "http://localhost:8000"


@pytest.fixture
def anyio_backend():
    return "asyncio"


class FakeGoogle(Google):
    def __init__(self):
        self.client_id = "test-client"

    def exchange(self, code, nonce, verifier):
        if code == "denied":
            raise GrantError
        return Grant(code, f"{code}@example.com", None if code == "empty" else "refresh-" + code)


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "private"
    prepare(root)
    return root


def auth(folder, who):
    return {"X-API-Key": (folder / f"customer-{who}.key").read_text()}


def client(folder):
    app = create_app(folder, FakeGoogle())
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE)


async def begin(c, folder, who):
    response = await c.post("/gmail/connect", headers=auth(folder, who))
    assert response.status_code == 204
    assert "httponly" in response.headers["set-cookie"].lower()
    r = await c.get("/gmail/authorize")
    assert r.status_code == 303
    url = urlsplit(r.headers["location"])
    assert url.netloc == "accounts.google.com"
    args = parse_qs(url.query)
    assert args["redirect_uri"] == [CALLBACK]
    assert set(args["scope"][0].split()) == {"openid", "email", SEND}
    assert args["access_type"] == ["offline"] and args["code_challenge_method"] == ["S256"]
    return args["state"][0]


async def finish(c, state, code):
    return await c.get("/gmail/callback", params={"state": state, "code": code})


@pytest.mark.anyio
async def test_identity_and_auth(folder):
    async with client(folder) as c:
        assert (await c.get("/health")).json() == {"status": "ok"}
        assert (await c.get("/gmail/status")).status_code == 401
        assert (await c.post("/gmail/connect", headers={"X-API-Key": "unknown"})).status_code == 401
        assert (await c.get("/me?customer_id=2", headers=auth(folder, "A"))).json() == {
            "customer": "A"
        }
        assert (await c.get("/me", headers=auth(folder, "B"))).json() == {"customer": "B"}
        assert (await c.get("/gmail/authorize")).status_code == 400


@pytest.mark.anyio
async def test_separation_encryption_and_restart(folder):
    async with client(folder) as c:
        assert (await finish(c, await begin(c, folder, "A"), "first")).status_code == 303
        b = await c.get("/gmail/status?customer_id=1", headers=auth(folder, "B"))
        assert b.json() == {"customer": "B", "connected": False, "sender": None}
        assert (await finish(c, await begin(c, folder, "B"), "first")).status_code == 409
        assert (await finish(c, await begin(c, folder, "B"), "second")).status_code == 303
        assert (await finish(c, await begin(c, folder, "A"), "third")).status_code == 409
    prepare(folder)
    async with client(folder) as c:
        for who, expected in (("A", "first"), ("B", "second")):
            status = await c.get("/gmail/status", headers=auth(folder, who))
            assert status.json() == {
                "customer": who,
                "connected": True,
                "sender": expected + "@example.com",
            }
            assert status.headers["cache-control"] == "no-store"
    engine = make_engine(folder)
    with Session(engine) as db:
        box = Fernet((folder / "encryption.key").read_bytes())
        rows = db.scalars(select(Connection)).all()
        assert {box.decrypt(r.encrypted_refresh) for r in rows} == {
            b"refresh-first",
            b"refresh-second",
        }
    engine.dispose()
    raw = (folder / "app.db").read_bytes()
    assert b"refresh-first" not in raw
    assert (folder / "customer-A.key").read_bytes() not in raw


@pytest.mark.anyio
async def test_browser_binding_and_replay(folder):
    async with client(folder) as c, client(folder) as other:
        state = await begin(c, folder, "A")
        assert (await c.get("/gmail/authorize")).status_code == 400
        assert (await finish(other, state, "first")).status_code == 400
        assert (await finish(c, "mismatch", "first")).status_code == 400
        cookies = dict(c.cookies)
        assert (await finish(c, state, "first")).status_code == 303
        c.cookies.update(cookies)
        assert (await finish(c, state, "first")).status_code == 400


@pytest.mark.anyio
@pytest.mark.parametrize("code", ["denied", "empty", ""])
async def test_incomplete_grant(folder, code):
    async with client(folder) as c:
        assert (await finish(c, await begin(c, folder, "A"), code)).status_code == 400
        assert (await c.get("/gmail/status", headers=auth(folder, "A"))).json()[
            "connected"
        ] is False


def test_google_exchange_checks_nonce_and_scope(tmp_path, monkeypatch):
    cfg = tmp_path / "fixture.json"
    cfg.write_text(
        json.dumps(
            {"web": {"client_id": "test", "client_secret": "stub", "redirect_uris": [CALLBACK]}}
        )
    )
    monkeypatch.setenv("GOOGLE_CLIENT_FILE", str(cfg))
    data = {
        "scope": "openid email",
        "id_token": "stub",
        "access_token": "mock",
        "refresh_token": "foo",
    }

    def fake_post(url, **kwargs):
        assert url == "https://oauth2.googleapis.com/token"
        return httpx.Response(200, request=httpx.Request("POST", url), json=data)

    monkeypatch.setattr(httpx, "post", fake_post)
    identity = {
        "email": "a@example.com",
        "sub": "subject",
        "email_verified": True,
        "nonce": "expected",
    }
    monkeypatch.setattr("app.oauth.id_token.verify_oauth2_token", lambda *a: identity)
    google = Google()
    with pytest.raises(GrantError):
        google.exchange("code", "expected", "v")
    data["scope"] += " " + SEND
    with pytest.raises(GrantError):
        google.exchange("code", "wrong", "v")
    assert google.exchange("code", "expected", "v").subject == "subject"


@pytest.mark.anyio
async def test_workflow_keys_and_callback_proof(folder, monkeypatch):
    from app.integration import PROBE

    async with client(folder) as c:
        path = "/integrations/n8n/check"
        callback = "/internal/n8n/check"
        assert (await c.post(path)).status_code == 401
        assert (await c.post(path, headers=auth(folder, "A"))).status_code == 503
        (folder / "workflow.key").write_text("a" * 43)
        (folder / "callback.key").write_text("b" * 43)
        original = httpx.AsyncClient.post
        mode = "echo"

        async def post(self, url, **kwargs):
            if url != PROBE:
                return await original(self, url, **kwargs)
            assert kwargs["headers"] == {"X-Workflow-Key": "a" * 43}
            body = kwargs["json"]
            assert list(body) == ["challenge"]
            if mode == "offline":
                raise httpx.ConnectError("no service")
            if mode == "callback":
                assert (await c.post(callback, json=body)).status_code == 401
                headers = {"X-Callback-Key": "b" * 43}
                response = await c.post(callback, json=body, headers=headers)
                assert response.status_code == 200
                assert (await c.post(callback, json=body, headers=headers)).status_code == 409
                return response
            return httpx.Response(
                200, json={**body, "acknowledged": True}, request=httpx.Request("POST", url)
            )

        monkeypatch.setattr(httpx.AsyncClient, "post", post)
        for mode in ["echo", "offline", "callback"]:
            response = await c.post(path, headers=auth(folder, "A"))
            assert response.status_code == (200 if mode == "callback" else 502)
