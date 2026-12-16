import json
import time
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.orm import Session

from app import gemini as ai
from app.db import Analysis, Source, make_engine
from app.main import create_app
from app.setup import prepare


@pytest.fixture
def anyio_backend():
    return "asyncio"


def companies():
    return [
        {"name": name, "website": f"https://{name.lower()}.example"}
        for name in ["Alpha", "Beta", "Gamma"]
    ]


def inputs():
    first, b, c = companies()
    req = {
        "company": {**first, "description": "private-brief"},
        "competitors": [b, c],
        "recipient": "owner@example.com",
        "priorities": ["alerts", "private-note"],
    }
    rows = []
    for n, co in enumerate([first, b, c], 1):
        doc = {
            "overview": "Plans start at $10/month for one project.",
            "features": [
                "Status alerts via chat.",
                "Evaluation includes a 30-day proof of concept.",
                "Please contact owner@example.com.",
                "Everything is $20$10/month.",
            ],
            "pricing": ["Promo $10$15/month"],
        }
        rows.append(
            SimpleNamespace(
                company=co["name"],
                source_id=f"S{n}",
                url=co["website"],
                purpose="pricing",
                status="ok",
                retrieved=100,
                evidence=json.dumps(doc),
            )
        )
    return req, rows


def sample():
    def p(ref):
        return {"text": "Status alerts via chat.", "evidence": [ref]}

    profiles = [
        {"company": co["name"], **{k: p(ref) for k in ai.Profile.model_fields if k != "company"}}
        for co, ref in zip(companies(), ["A1", "B1", "C1"], strict=True)
    ]
    return {
        "profiles": profiles,
        **{k: p("C1") for k in ai.Brief.model_fields if k not in ("profiles", "recommendations")},
        "recommendations": [
            {
                "action": "Evaluate " + item,
                "rationale": "Compare response routes.",
                "success_metric": "Activation rate",
                "evidence": ["B1"],
            }
            for item in ("alerts", "trial", "plans")
        ],
    }


def response(draft):
    return httpx.Response(
        200,
        json={
            "candidates": [
                {"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(draft)}]}}
            ],
            "usageMetadata": {"totalTokenCount": 100},
        },
    )


def test_private_data_and_mixed_price_removed():
    req, rows = inputs()
    public, _, prices, _ = ai.build_input(req, rows)
    prompt = json.dumps(ai.prompt_data(public))
    assert not prices
    assert all(v not in prompt for v in ("private-brief", "private-note", "@", "$", "https:"))
    assert public["priorities"] == ["alerts"]
    rows[0].evidence = json.dumps({"overview": "Plans start at $10/month for one project."})
    assert ai.build_input(req, rows)[2]["Alpha"]["source_id"] == "S1"
    req["company"] = {"name": "private-company", "description": "private-brief"}
    assert "private-company" not in json.dumps(ai.build_input(req, rows[1:])[0])


@pytest.mark.parametrize(
    "change",
    ["unknown", "cross_company", "invented_url", "unsupported_number", "price", "duplicate"],
)
def test_reject_bad_draft(change):
    public, *_ = ai.build_input(*inputs())
    brief = ai.Brief.model_validate(sample())
    point = brief.profiles[0].features
    if change == "unknown":
        point.evidence = ["Z9"]
    if change == "cross_company":
        point.evidence = ["B1"]
    if change == "invented_url":
        point.text = "See https://invented.example"
    if change == "unsupported_number":
        point.text = "Provides 500 free monitors."
    if change == "price":
        point.text = "Starts at $100/month."
    if change == "duplicate":
        brief.recommendations[1].action = brief.recommendations[0].action
    with pytest.raises(ai.AnalysisError):
        ai.validate(brief, public, [])


def test_supplement_same_company_and_withhold_unsupported():
    public, *_ = ai.build_input(*inputs())
    brief = ai.Brief.model_validate(sample())
    brief.profiles[0].packaging.text = "A 30-day proof of concept."
    brief.profiles[1].marketing.text = "Over 999 sites."
    limitations = []
    used = ai.validate(brief, public, limitations)
    assert "A2" in used and "B2" not in used
    assert limitations and brief.profiles[1].marketing.text == "Unavailable"


def test_retry_once_and_resolve_urls(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-token")
    calls = []

    def post(url, **kwargs):
        assert url == ai.URL and "fake-token" not in json.dumps(kwargs["json"])
        calls.append(url)
        return response({} if len(calls) == 1 else sample())

    monkeypatch.setattr(httpx, "post", post)
    result = ai.generate(tmp_path, *inputs())
    assert result["requests"] == len(calls) == 2 and result["total_tokens"] == 200
    result["recommendations"][0]["rationale"] = "Growth is driven by alerts."
    report = ai.for_review(result)
    assert report["recommendations"][0]["review_required"]
    assert report["profiles"][0]["features"]["source_urls"] == ["https://alpha.example"]
    assert report["profiles"][0]["published_price"]["text"] == "Unavailable"


@pytest.mark.anyio
async def test_quota_isolation_recovery_and_cache(tmp_path, monkeypatch):
    folder = tmp_path / "demo"
    prepare(folder)
    monkeypatch.setenv("GEMINI_API_KEY", "test-only")
    req, rows = inputs()
    job = str(uuid4())
    engine = make_engine(folder)
    with Session(engine) as db:
        db.add(
            Analysis(
                id=job,
                run_id=str(uuid4()),
                customer_id=1,
                request_json=json.dumps(req),
                status="completed",
                created=int(time.time()),
                deadline=int(time.time()) + 300,
            )
        )
        db.flush()
        db.add_all([Source(analysis_id=job, **vars(row)) for row in rows])
        db.commit()
    engine.dispose()
    calls = []

    def post(*args, **kwargs):
        calls.append(1)
        return (
            httpx.Response(429, text="do not expose provider details")
            if len(calls) == 1
            else response(sample())
        )

    monkeypatch.setattr(httpx, "post", post)
    path = f"/analyses/{job}/insights"
    a, b = [{"X-API-Key": (folder / f"customer-{who}.key").read_text()} for who in "AB"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(folder, object())),
        base_url="http://localhost:8000",
    ) as c:
        assert (await c.post(path, headers=b)).status_code == 404
        assert (await c.post(path, headers=a)).status_code == 202
        route = f"/analyses/{job}/report"
        assert (await c.get(route, headers=a)).status_code == 409
        failure = (await c.get(path, headers=a)).json()
        assert failure["research_status"] == "completed" and failure["status"] == "failed"
        assert "quota" in failure["error"] and len(calls) == 1
        assert (await c.post(path, headers=a)).status_code == 202
        assert (await c.post(path, headers=a)).json()["status"] == "completed"
        assert len(calls) == 2
        assert (await c.get(path, headers=b)).status_code == 404
        result = await c.get(path, headers=a)
        assert result.json()["insights"]["model"] == ai.MODEL
        assert result.json()["report_status"] == "available"
        assert (await c.get(route)).status_code == 401
        assert (await c.get(route, headers=b)).status_code == 404
        html = await c.get(route + "?download=true", headers=a)
        assert html.status_code == 200 and "text/html" in html.headers["content-type"]
        assert "Alpha-Competitive-Report.html" in html.headers["content-disposition"]
        assert (await c.get(route, headers=a)).text == html.text
        assert (await c.get(route + "?format=json", headers=a)).json()["company"] == "Alpha"
        assert (await c.get(route + "?format=json", headers=b)).status_code == 404
        assert (await c.get(route + "?format=pdf", headers=a)).status_code == 422
        assert (await c.get(path, headers=a)).json()["report_status"] == "generated"
        assert len(calls) == 2
        assert all(
            x not in result.text for x in ("owner@example.com", "test-only", "private-brief")
        )


@pytest.fixture
def finished_row(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-token")
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: response(sample()))
    return SimpleNamespace(result=json.dumps(ai.generate(tmp_path, *inputs())), finished=100)


def test_report_escapes_text_and_withholds_review(finished_row):
    from app import reports

    data = json.loads(finished_row.result)
    data["profiles"][0]["product"]["text"] = "<script>alert(1)</script>"
    data["recommendations"][0]["rationale"] = "Growth is driven by alerts."
    finished_row.result = json.dumps(data)
    doc = reports.document(finished_row)
    html = reports.render(doc)
    assert "Growth is driven" not in json.dumps(doc)
    assert doc["withheld"] >= 1
    assert "<script" not in html and "&lt;script&gt;" in html
    assert 'href="https://alpha.example"' in html
    assert "owner@example.com" not in html and "private-" not in html


@pytest.mark.parametrize(
    "url", ["javascript:alert(1)", "https://x@bad.example/", "http://bad.example"]
)
def test_report_rejects_unsafe_source(finished_row, url):
    from app import reports

    data = json.loads(finished_row.result)
    data["sources"][0]["url"] = url
    finished_row.result = json.dumps(data)
    with pytest.raises(ValueError, match="Unsafe source"):
        reports.document(finished_row)


def test_edited_report_cannot_swap_evidence(finished_row):
    from app import reports

    edited = reports.automatic(ai.for_review(json.loads(finished_row.result)))
    edited.profiles[0].product.refs = ["S2"]
    with pytest.raises(ValueError, match="citation"):
        reports.document(finished_row, edited)
    edited.profiles.reverse()
    with pytest.raises(ValueError, match="Company mismatch"):
        reports.document(finished_row, edited)


def test_flagged_summary_uses_separate_evidence(finished_row):
    from app import reports

    data = json.loads(finished_row.result)
    for name in ("executive_summary", "common_ground", "differentiators", "threat"):
        data[name]["text"] = "The highest ranking is unverified."
    data["recommendations"][0]["rationale"] = "Growth is driven by alerts."
    finished_row.result = json.dumps(data)
    doc = reports.document(finished_row)
    assert "highest ranking" not in str(doc)
    assert doc["decision"]["text"] == data["recommendations"][1]["action"]
    assert doc["decision"]["refs"] == ["S2"]
    assert doc["comparison"]["refs"] == ["S2", "S3"]
    assert "Beta" in doc["comparison"]["text"] and "Gamma" in doc["comparison"]["text"]
    assert doc["threat"]["text"].startswith("Ask buyers")


def test_description_only_keeps_name_local_and_features_unavailable(tmp_path, monkeypatch):
    req, rows = inputs()
    req["company"] = {"name": "Internal Example", "description": "Confidential brief"}
    draft = sample()
    draft["profiles"][0] = {
        "company": "Customer product",
        **{
            key: {"text": "Unavailable", "evidence": []}
            for key in ai.Profile.model_fields
            if key != "company"
        },
    }

    def post(url, **kwargs):
        payload = json.dumps(kwargs["json"])
        assert "Internal Example" not in payload and "Confidential brief" not in payload
        return response(draft)

    monkeypatch.setenv("GEMINI_API_KEY", "test-only")
    monkeypatch.setattr(httpx, "post", post)
    result = ai.generate(tmp_path, req, rows[1:])
    assert result["profiles"][0]["company"] == "Internal Example"
    assert result["profiles"][0]["product"]["text"] == "Unavailable"
    assert "Confidential brief" not in json.dumps(result)
