"""Run both live research jobs and validate their saved reports without sending email."""

import argparse
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from html import unescape
from pathlib import Path
from uuid import UUID

import httpx

BASE = "http://127.0.0.1:8000"
ROOT = Path(__file__).resolve().parents[1]
FOLDER = Path(os.environ.get("INTEL_DATA_DIR", ROOT / ".private")).resolve()
SAMPLES = {"A": "analytics", "B": "uptime"}


def auth(who):
    return {"X-API-Key": (FOLDER / f"customer-{who}.key").read_text().strip()}


def check(who, run):
    opposite = "A" if who == "B" else "B"
    sample = json.loads((ROOT / "examples" / f"{SAMPLES[who]}.json").read_text())
    sample["recipient"] = os.environ["TEST_RECIPIENT"]
    names = [c["name"] for c in [sample["company"], *sample["competitors"]]]
    with httpx.Client(base_url=BASE, headers=auth(who), timeout=15, trust_env=False) as api:

        def get(path):
            return api.get(path).raise_for_status().json()

        sender = get("/gmail/status")
        assert sender["customer"] == who and sender["connected"]
        path_file = run / f"path-{who}"
        resumed = path_file.exists()
        if resumed:
            path = "/analyses/" + str(UUID(path_file.read_text()))
        else:
            res = api.post("/analyses", json=sample)
            res.raise_for_status()
            assert res.status_code == 202
            job_id = str(UUID(res.json()["analysis_id"]))
            path = "/analyses/" + job_id
            path_file.write_text(job_id)
        history = []
        stop = time.monotonic() + 490
        while time.monotonic() < stop:
            state = get(path)
            stage = state["stage"] + " " + state["status"]
            if stage not in history:
                history.append(stage)
                print(who, stage, state.get("error") or "", flush=True)
            if state["status"] in ("completed", "failed"):
                break
            time.sleep(1)
        evidence = get(path + "/research")
        (run / f"research-{who}.json").write_text(json.dumps(evidence, ensure_ascii=False))
        assert state["research_status"] == state["synthesis_status"] == "completed", state["error"]
        expected_status = state["email_status"] if resumed else "not_requested"
        assert state["email_status"] == expected_status
        good = [s for s in evidence["sources"] if s["status"] == "ok"]
        assert set(names) == {s["company"] for s in good}
        ai = get(path + "/insights")["insights"]
        assert len(ai["recommendations"]) == 3 and ai["evidence"]
        assert [p["company"] for p in ai["profiles"]] == names
        assert {x["url"] for x in ai["sources"]} == {x["url"] for x in good}
        doc = get(path + "/report?format=json")
        assert [p["company"] for p in doc["profiles"]] == names and len(doc["actions"]) == 3
        html = api.get(path + "/report").raise_for_status().text
        assert html == api.get(path + "/report?download=true").raise_for_status().text
        assert get(path)["report_status"] == "generated"
        envelope = get(path + "/email")
        assert (
            envelope["sender"] == sender["sender"] and envelope["recipient"] == sample["recipient"]
        )
        assert envelope["status"] == expected_status and names[0] in envelope["subject"]
        if expected_status == "accepted":
            assert envelope["gmail_message_id"] and not envelope["error"]
        mail = api.get(path + "/email/preview").raise_for_status().text
        assert doc["decision"]["text"] and doc["comparison"]["text"]
        for text in (html, mail):
            decoded = unescape(text)
            assert doc["decision"]["text"] in decoded
            assert all(a["action"] in decoded and a["metric"] in decoded for a in doc["actions"])
            assert all(name in text for name in names)
            assert all(s["url"] in text for s in good)
            assert not any(
                x in text
                for x in (
                    "<script",
                    "X-API-Key",
                    sample["recipient"],
                    sender["sender"],
                    auth(who)["X-API-Key"],
                    auth(opposite)["X-API-Key"],
                )
            )
        paths = [
            "",
            "/research",
            "/insights",
            "/report",
            "/report?format=json",
            "/email",
            "/email/preview",
        ]
        for suffix in paths:
            assert api.get(path + suffix, headers=auth(opposite)).status_code == 404
        assert path.split("/")[-1] not in {
            j["analysis_id"] for j in api.get("/analyses", headers=auth(opposite)).json()
        }
        assert get(path)["email_status"] == expected_status
        for name, text in [
            ("insights", json.dumps(ai, ensure_ascii=False)),
            ("report", json.dumps(doc, ensure_ascii=False)),
        ]:
            (run / f"{name}-{who}.json").write_text(text)
        (run / f"report-{who}.html").write_text(html)
        (run / f"email-{who}.html").write_text(mail)
        stats = {
            "company": names[0],
            "pages": len(good),
            "planned": len(evidence["sources"]),
            "model": ai["model"],
            "requests": ai["requests"],
            "tokens": ai["total_tokens"],
            "excerpts": len(ai["evidence"]),
            "withheld": doc["withheld"],
            "actions": len(doc["actions"]),
            "isolation": len(paths),
            "email_status": expected_status,
            "stages": history,
        }
        (run / f"stats-{who}.json").write_text(json.dumps(stats))
        print(who, stats, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run",
        default=datetime.now(UTC).strftime("%Y%m%d%H%M%S"),
        help="Unique run label. Repeat to resume the same jobs.",
    )
    args = parser.parse_args()
    if not args.run.isalnum() or not os.getenv("TEST_RECIPIENT") or not __debug__:
        parser.error("Use an alphanumeric run label and set TEST_RECIPIENT. Enable assertions.")
    os.umask(0o077)
    folder = FOLDER / ("workflow-" + args.run)
    folder.mkdir(mode=0o700, exist_ok=True)
    print("Run", args.run, flush=True)
    with httpx.Client(base_url=BASE, trust_env=False, timeout=20) as api:
        assert api.get("/health").raise_for_status().json()["status"] == "ok"
        assert api.get("/analyses").status_code == 401
        identities = [
            api.get("/gmail/status", headers=auth(w)).raise_for_status().json() for w in SAMPLES
        ]
        assert (
            all(i["connected"] for i in identities) and len({i["sender"] for i in identities}) == 2
        )
        result = api.post("/integrations/n8n/check", headers=auth("A")).raise_for_status().json()
        assert result["webhook"] == result["callback"] == "verified"
        print("API, sender separation, n8n webhook and callback OK", flush=True)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda who: check(who, folder), SAMPLES))
    assert (folder / "path-A").read_text() != (folder / "path-B").read_text()


if __name__ == "__main__":
    main()
