"""Keep the shareable proof tied to the actual templates and sample inputs."""

import hashlib
import json
from pathlib import Path

from app.mail import body
from app.reports import render

ROOT = Path(__file__).resolve().parents[1]


def test_demo_artifacts():
    base = ROOT / "examples"
    receipts = json.loads((base / "delivery-evidence.json").read_text())["deliveries"]
    assert len({r["sender_alias"] for r in receipts}) == 2
    assert len({r["message_id_sha256"] for r in receipts}) == 2
    for slug, entry in zip(["analytics", "uptime"], receipts, strict=True):
        req = json.loads((base / f"{slug}.json").read_text())
        doc = json.loads((base / "reports" / f"{slug}.json").read_text())
        html = (base / "reports" / f"{slug}.html").read_text()
        assert render(doc) == html
        assert hashlib.sha256(html.encode()).hexdigest() == entry["html_sha256"]
        assert entry["company"] == req["company"]["name"] == doc["company"]
        assert entry["sender_alias"] != entry["recipient_alias"]
        assert entry["attempts"] == 1 and entry["status"] == "accepted"
        assert len(doc["actions"]) == 3
        assert [p["company"] for p in doc["profiles"]] == [
            x["name"] for x in [req["company"], *req["competitors"]]
        ]
        for source in doc["sources"].values():
            assert source["url"] in html and source["url"] in body(doc)


def test_workflow_exports_have_no_pinned_data_or_inline_auth():
    for filename in ["research", "check"]:
        flow = json.loads((ROOT / "n8n" / f"{filename}.json").read_text())
        assert not flow.get("pinData")
        assert flow["settings"]["saveDataSuccessExecution"] == "none"
        assert flow["settings"]["saveDataErrorExecution"] == "none"
        for node in flow["nodes"]:
            for credential in node.get("credentials", {}).values():
                assert set(credential) == {"name", "id"}
                assert credential["id"] in ("LocalInboundKey1", "LocalCallbackKey")
            if node["name"] == "Fetch public pages":
                assert not node.get("credentials")
                assert not node["parameters"]["options"]["redirect"]["redirect"]["followRedirects"]
