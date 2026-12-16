import asyncio
import base64
import json
from email.parser import BytesParser
from email.policy import default
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import Analysis, Connection, Customer, Delivery, Report, Synthesis, make_engine
from app.main import create_app
from app.oauth import SEND, Google, GrantError, Rejected
from app.setup import prepare


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Provider:
    def __init__(self):
        self.sent = []
        self.error = None

    def sender_token(self, refresh, subject, email):
        if self.error == "revoked":
            raise GrantError
        assert refresh == "refresh-" + subject and email == subject.lower() + "@gmail.com"
        return "access-" + subject

    def send_message(self, access, message):
        self.sent.append((access, BytesParser(policy=default).parsebytes(message)))
        if self.error:
            raise self.error
        return "gmail-" + str(len(self.sent))


def seed(folder):
    prepare(folder)
    engine = make_engine(folder)
    box = Fernet((folder / "encryption.key").read_bytes())
    routes = {}
    with Session(engine) as db:
        for user in db.scalars(select(Customer)).all():
            letter = user.label
            job_id = str(uuid4())
            routes[letter] = "/analyses/" + job_id + "/email"
            db.add(
                Connection(
                    customer_id=user.id,
                    google_subject=letter,
                    email=letter.lower() + "@gmail.com",
                    encrypted_refresh=box.encrypt(("refresh-" + letter).encode()),
                )
            )
            example = "analytics" if letter == "A" else "uptime"
            req = json.loads(
                (Path(__file__).resolve().parents[1] / "examples" / (example + ".json")).read_text()
            )
            req["recipient"] = "receiver@demo.test"
            db.add(
                Analysis(
                    id=job_id,
                    run_id=str(uuid4()),
                    customer_id=user.id,
                    request_json=json.dumps(req),
                    status="completed",
                    created=1,
                    deadline=2,
                )
            )
            db.flush()
            db.add(
                Synthesis(
                    analysis_id=job_id,
                    attempt="one",
                    status="completed",
                    started=1,
                    finished=2,
                    result="{}",
                )
            )
            db.flush()
            point = {"text": "Hello <script>test</script>", "refs": ["S1"]}
            doc = {
                "company": req["company"]["name"],
                "date": "01 Jan 2026",
                "sector": "Tech",
                "theme": "teal",
                "reviewed": True,
                "withheld": 0,
                "price_note": "Check terms.",
                "profiles": [
                    {
                        "company": co["name"],
                        **dict.fromkeys(
                            ["product", "message", "audience", "strength", "tradeoff", "packaging"],
                            point,
                        ),
                    }
                    for co in [req["company"], *req["competitors"]]
                ],
                **dict.fromkeys(
                    ["comparison", "decision", "hypothesis", "opportunity", "threat"], point
                ),
                "actions": [{"action": "Test now", "metric": "Conversion", "rationale": point}] * 3,
                "sources": {
                    "S1": {"url": "https://vendor.test/", "company": "Test", "date": "01 Jan"}
                },
            }
            db.add(
                Report(
                    analysis_id=job_id,
                    attempt="one",
                    created=1,
                    document=json.dumps(doc),
                    html="unused",
                )
            )
        db.commit()
    engine.dispose()
    return routes


@pytest.fixture
async def demo(tmp_path):
    folder = tmp_path / "private"
    routes = seed(folder)
    provider = Provider()

    def headers(who, key="attempt-1"):
        return {"X-API-Key": (folder / f"customer-{who}.key").read_text(), "Idempotency-Key": key}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(folder, provider)),
        base_url="http://localhost:8000",
    ) as c:
        yield c, provider, routes, headers, folder


@pytest.mark.anyio
async def test_two_senders_owner_only_and_previews(demo):
    c, provider, paths, h, _ = demo
    for letter, other, company in [("A", "B", "Plausible"), ("B", "A", "UptimeRobot")]:
        route = paths[letter]
        assert (await c.get(route)).status_code == 401
        assert (await c.get(route + "/preview", headers=h(other))).status_code == 404
        assert (await c.post(route, headers=h(other))).status_code == 404
        assert (
            await c.post(route, headers=h(letter), json={"recipient": "stranger@example.org"})
        ).status_code == 400
        assert (await c.post(route + "?sender=x", headers=h(letter))).status_code == 400
        before = len(provider.sent)
        assert (await c.get(route, headers=h(letter))).json()["status"] == "not_requested"
        preview = await c.get(route + "/preview", headers=h(letter))
        assert "<script>" not in preview.text and "&lt;script&gt;" in preview.text
        assert len(provider.sent) == before
        r = await c.post(route, headers=h(letter))
        assert r.json()["status"] == "accepted" and r.json()["gmail_message_id"]
        assert (await c.get(route, headers=h(letter))).json() == r.json()
        assert (await c.get(route[:-6], headers=h(letter))).json()["email_status"] == "accepted"
        assert (await c.post(route, headers=h(letter))).json() == r.json()
        assert (await c.post(route, headers=h(letter, "different"))).status_code == 409
        assert len(provider.sent) == before + 1
        token, msg = provider.sent[-1]
        assert token == "access-" + letter and msg["From"] == letter.lower() + "@gmail.com"
        assert msg["To"] == "receiver@demo.test" and not msg["Cc"] and not msg["Bcc"]
        assert company in str(msg["Subject"])
        assert msg.get_content_type() == "multipart/alternative"
        plain, html = msg.iter_parts()
        assert company in plain.get_content() and "https://vendor.test/" in plain.get_content()
        assert html.get_content().replace("\r\n", "\n").strip() == preview.text.strip()
        assert "refresh-" not in r.text and "access-" not in r.text


@pytest.mark.anyio
@pytest.mark.parametrize(
    "error,status",
    [(Rejected(429), "failed"), ("revoked", "failed"), (httpx.ReadTimeout("private"), "unknown")],
)
async def test_recovery_and_ambiguous_send(demo, error, status):
    c, provider, paths, h, _ = demo
    route = paths["A"]
    provider.error = error
    result = await c.post(route, headers=h("A"))
    assert result.json()["status"] == status and "private" not in result.text
    provider.error = None
    assert (await c.post(route, headers=h("A"))).json() == result.json()
    new = await c.post(route, headers=h("A", "attempt-2"))
    if status == "unknown":
        assert new.status_code == 409 and len(provider.sent) == 1
    else:
        assert new.json()["status"] == "accepted"
        assert (await c.post(route, headers=h("A"))).json() == result.json()


@pytest.mark.anyio
async def test_concurrent_send_once_and_stale_restart(demo):
    c, provider, paths, h, folder = demo
    route = paths["A"]
    responses = await asyncio.gather(
        *(c.post(route, headers=h("A", f"request-{n}")) for n in range(5))
    )
    assert sorted(r.status_code for r in responses) == [200, 409, 409, 409, 409]
    assert len(provider.sent) == 1
    engine = make_engine(folder)
    with Session(engine) as db:
        row = db.scalar(select(Delivery))
        row.started = 1
        row.status = "sending"
        row.gmail_id = None
        db.commit()
    engine.dispose()
    create_app(folder, provider)
    assert (await c.get(route, headers=h("A"))).json()["status"] == "unknown"
    assert (await c.post(route, headers=h("A", "another-key"))).status_code == 409


@pytest.mark.anyio
async def test_check_recipient_again_and_report_version(demo):
    c, provider, paths, h, folder = demo
    engine = make_engine(folder)
    with Session(engine) as db:
        job = db.get(Analysis, paths["A"].split("/")[2])
        req = json.loads(job.request_json)
        req["recipient"] = "a+alias@googlemail.com"
        job.request_json = json.dumps(req)
        db.get(Report, paths["B"].split("/")[2]).attempt = "old"
        db.commit()
    engine.dispose()
    for k in "AB":
        assert (await c.post(paths[k], headers=h(k))).status_code == 409
    assert not provider.sent


def test_gmail_message_encoding_and_identity(monkeypatch):
    google = Google.__new__(Google)
    google.client_id = "public"
    google.secret = "fake"

    def post(url, **kwargs):
        assert url == "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
        assert kwargs["headers"]["Authorization"] == "Bearer fake-access"
        assert base64.urlsafe_b64decode(kwargs["json"]["raw"]) == b"mail bytes"
        return httpx.Response(200, json={"id": "123"}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    assert google.send_message("fake-access", b"mail bytes") == "123"

    def handle(req):
        if req.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "fake-access", "scope": SEND})
        assert req.headers["authorization"] == "Bearer fake-access"
        return httpx.Response(
            200, json={"email": "a@gmail.com", "sub": "A", "email_verified": True}
        )

    client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(handle), **kw)
    )
    assert google.sender_token("fake", "A", "a@gmail.com") == "fake-access"
    with pytest.raises(GrantError):
        google.sender_token("fake", "B", "b@gmail.com")


@pytest.mark.anyio
async def test_walkthrough(demo):
    """Show denial, revoked consent, independent state and recovery without real mail."""
    c, provider, paths, auth, _ = demo
    print("Offline simulation with isolated SQLite and a fake Google provider")
    for letter, other in [("A", "B"), ("B", "A")]:
        route = paths[letter]
        job = route.removesuffix("/email")
        assert (await c.get(job + "/report", headers=auth(other))).status_code == 404
        assert (await c.post(route, headers=auth(other))).status_code == 404
        print(f"Customer {other} -> {letter}'s report and send request: 404, 404")
        if letter == "A":
            provider.error = "revoked"
            failed = (await c.post(route, headers=auth(letter))).json()
            state = (await c.get(job, headers=auth(letter))).json()
            assert state["status"] == "completed" and state["email_status"] == "failed"
            assert failed["gmail_message_id"] is None and not provider.sent
            assert (await c.get(job + "/report", headers=auth(letter))).status_code == 200
            print("Analysis completed | Email failed | Report still readable |", failed["error"])
            provider.error = None
        headers = auth(letter, "after-reconnect")
        receipt = (await c.post(route, headers=headers)).json()
        assert receipt["status"] == "accepted"
        assert (await c.post(route, headers=headers)).json() == receipt
        token, message = provider.sent[-1]
        assert token == "access-" + letter
        assert message["From"] == letter.lower() + "@gmail.com"
        assert message["To"] == "receiver@demo.test"
        print(f"Customer {letter} | {message['Subject']} | simulated sender {letter} | accepted")
    assert len(provider.sent) == 2
    print("Two distinct simulated senders, two accepted messages, no duplicates")
