import json
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.orm import Session

from app import research, sources
from app.db import Analysis, make_engine
from app.main import create_app
from app.setup import prepare


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def sample():
    return json.loads((Path(__file__).parents[1] / "examples/analytics.json").read_text())


def test_robots_limited_wildcard(monkeypatch):
    monkeypatch.setattr(sources, "public_host", lambda _: True)

    @contextmanager
    def robots(*args, **kwargs):
        yield httpx.Response(
            200, text="User-agent: *\nDisallow: /api/_snippets/*\nDisallow: /private/\n"
        )

    monkeypatch.setattr(httpx, "stream", robots)
    rules = sources.permission("https://usefathom.com")
    assert rules.can_fetch(sources.AGENT, "/pricing")
    assert not rules.can_fetch(sources.AGENT, "/api/_snippets/hidden")
    assert not rules.can_fetch(sources.AGENT, "/private/info")
    assert sources.permission("https://localhost") is None
    monkeypatch.setattr(sources, "public_host", lambda _: False)
    assert sources.permission("https://usefathom.com") is None


@pytest.mark.parametrize(
    "address",
    [
        "http://127.0.0.1",
        "https://plausible.io@localhost",
        "https://plausible.io:443",
        "https://plausible.io/private",
        "https://unknown.example",
    ],
)
def test_rejects_unapproved_origins(sample, address):
    sample["company"]["website"] = address
    with pytest.raises(ValueError):
        sources.AnalysisInput.model_validate(sample)


def test_input_rules(sample):
    assert sources.mailbox("A.B+tag@gmail.com") == sources.mailbox("ab@googlemail.com")
    with pytest.raises(ValueError):
        sources.AnalysisInput.model_validate({**sample, "customer_id": "B"})
    with pytest.raises(ValueError):
        sources.AnalysisInput.model_validate({**sample, "competitors": [sample["company"]] * 2})
    with pytest.raises(ValueError):
        sources.AnalysisInput.model_validate({**sample, "competitors": sample["competitors"][:1]})


@pytest.fixture
def demo(tmp_path, monkeypatch):
    folder = tmp_path / "local"
    prepare(folder)
    (folder / "workflow.key").write_text("w" * 43)
    (folder / "callback.key").write_text("c" * 43)
    sent = []

    def send(url, **kw):
        assert url == research.WEBHOOK
        assert set(kw["json"]) == {"run_id"}
        sent.append(kw["json"]["run_id"])
        return httpx.Response(202, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", send)

    class Allowed:
        def can_fetch(self, agent, url):
            return True

    monkeypatch.setattr(sources, "permission", lambda origin: Allowed())
    app = create_app(folder, provider=object())
    keys = [{"X-API-Key": (folder / f"customer-{who}.key").read_text()} for who in "AB"]
    return (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000"),
        sent,
        keys,
        folder,
    )


@pytest.mark.anyio
@pytest.mark.parametrize("missing", [True, False])
async def test_callback_validation_and_ownership(demo, sample, missing):
    client, sent, (a, b), folder = demo
    service = {"X-Callback-Key": "c" * 43}
    async with client as c:
        resp = await c.post("/analyses", headers=a, json=sample)
        assert resp.status_code == 202
        url = resp.json()["status_url"]
        run = f"/internal/runs/{sent[0]}"
        assert (await c.get(url, headers=b)).status_code == 404
        assert (await c.get("/analyses", headers=b)).json() == []
        assert (await c.get("/analyses", headers=a)).json()[0]["status"] == "queued"
        assert (await c.post(run + "/start", headers=a)).status_code == 401
        claim = await c.post(run + "/start", headers=service)
        assert claim.status_code == 200 and sample["recipient"] not in claim.text
        assert (await c.post(run + "/start", headers=service)).status_code == 409
        assert (await c.get(url, headers=a)).json()["status"] == "running"
        results = []
        for page in claim.json()["pages"]:
            result = {"source_id": page["source_id"], "url": page["url"]}
            if missing and "usefathom" in result["url"]:
                result.update(status="access_denied", http_status=403)
            else:
                result.update(
                    status="ok",
                    http_status=200,
                    features=["One public feature"],
                    pricing=["Plan $10$8/month"],
                )
            results.append(result)

        async def finish(data):
            return await c.post(run + "/result", headers=service, json={"pages": data})

        assert (await finish(results[:-1])).status_code == 422
        assert (
            await finish([{**results[0], "url": "https://other.example"}, *results[1:]])
        ).status_code == 422
        assert (await finish(results)).json()["status"] == ("failed" if missing else "completed")
        assert (await finish(results)).status_code == 409
        assert (await c.get(url + "/research", headers=b)).status_code == 404
        evidence = (await c.get(url + "/research", headers=a)).json()
        assert "recipient" not in evidence
        assert len(evidence["sources"]) == 5
        assert "Multiple amounts" in evidence["sources"][0]["pricing_note"]


@pytest.mark.anyio
async def test_dispatch_failure_and_timeout(demo, sample, monkeypatch):
    client, sent, (a, b), folder = demo
    async with client as c:
        url = (await c.post("/analyses", headers=a, json=sample)).json()["status_url"]
        engine = make_engine(folder)
        with Session(engine) as db:
            db.execute(update(Analysis).values(deadline=0))
            db.commit()
        engine.dispose()
        assert "timed out" in (await c.get(url, headers=a)).json()["error"]

        def fail(*args, **kw):
            raise httpx.ConnectError("offline")

        monkeypatch.setattr(httpx, "post", fail)
        url = (await c.post("/analyses", headers=b, json=sample)).json()["status_url"]
        assert (await c.get(url, headers=b)).json()["status"] == "failed"
        assert (await c.get("/analyses/" + str(uuid4()), headers=a)).status_code == 404


@pytest.mark.anyio
async def test_invalid_input_is_not_reflected(demo, sample):
    client, sent, (a, _), _folder = demo
    async with client as c:
        bad = {**sample, "competitors": [], "unexpected": "confidential-value"}
        r = await c.post("/analyses", headers=a, json=bad)
        assert r.status_code == 422
        assert "confidential-value" not in r.text and sample["recipient"] not in r.text
        sample["company"] = {"name": "Line one\nLine two", "description": "A product"}
        assert (await c.post("/analyses", headers=a, json=sample)).status_code == 422
        assert not sent
