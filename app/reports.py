"""Render an owner-scoped, offline report from a completed synthesis."""

import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app import gemini
from app.db import Analysis, Report, Synthesis

templates = Environment(
    loader=FileSystemLoader(Path(__file__).with_name("templates")),
    autoescape=select_autoescape(["html"]),
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Claim(Record):
    text: str
    refs: list[str]


class Profile(Record):
    company: str
    product: Claim
    packaging: Claim
    message: Claim
    audience: Claim
    strength: Claim
    tradeoff: Claim


class TestPlan(Record):
    action: str
    rationale: Claim
    metric: str


class Copy(Record):
    sector: str
    theme: Literal["teal", "blue"] = "teal"
    decision: Claim
    comparison: Claim
    profiles: list[Profile] = Field(min_length=3, max_length=3)
    price_note: str
    opportunity: Claim
    threat: Claim
    hypothesis: Claim
    actions: list[TestPlan] = Field(min_length=3, max_length=3)


def automatic(data):
    """Only promote risk-screened fields. Leave the original insights intact."""

    def claim(*points):
        texts, refs = [], []
        for p in points:
            if p.get("review_required") or p["text"] == "Unavailable":
                continue
            if p["text"] not in texts:
                texts.append(p["text"])
            if p.get("source_id"):
                refs.append(p["source_id"])
            refs.extend(data["evidence"][ref]["source_id"] for ref in p.get("evidence", []))
        return Claim(text=" ".join(texts), refs=list(dict.fromkeys(refs)))

    decision = claim(data["executive_summary"])
    comparison = claim(data["common_ground"], data["differentiators"])
    # A blocked or paragraph-length summary should not leave an empty or oversized headline.
    # Use a separately sourced experiment, never a fragment of the blocked claim.
    if not decision.text or len(decision.text) > 205:
        for a in data["recommendations"]:
            if not a.get("review_required") and not any(
                re.search(pattern, a["action"], re.I) for pattern, _ in gemini.REVIEW_RULES
            ):
                decision = claim({"text": a["action"], "evidence": a["evidence"]})
                break
    if not comparison.text:
        facts = []
        for profile in data["profiles"][1:]:
            point = profile["product"]
            if not point.get("review_required") and point["text"] != "Unavailable":
                facts.append({**point, "text": profile["company"] + " — " + point["text"]})
        comparison = claim(*facts)
    if not decision.text:
        decision = claim(data["opportunity"])
    threat = claim(data["threat"])
    if not threat.text:
        # Keep an unverified outcome out of the report. Ask a buyer question instead.
        for profile in data["profiles"][1:]:
            product = claim(profile["product"])
            if product.text:
                threat = Claim(
                    text=f"Ask buyers who also evaluated {profile['company']} which part of its offer, if any, influenced their decision.",
                    refs=product.refs,
                )
                break
    return Copy(
        sector="Market overview",
        decision=decision,
        comparison=comparison,
        profiles=[
            Profile(
                company=p["company"],
                product=claim(p["product"], p["features"]),
                packaging=claim(p["packaging"], p["published_price"]),
                message=claim(p["positioning"], p["marketing"]),
                audience=claim(p["target_customers"]),
                strength=claim(p["strength"]),
                tradeoff=claim(p["weakness"]),
            )
            for p in data["profiles"]
        ],
        price_note="Verify billing periods, usage limits and included features with each vendor before comparing total cost.",
        opportunity=claim(data["opportunity"]),
        threat=threat,
        hypothesis=claim(data["market_gap"]),
        actions=[
            TestPlan(
                action=a["action"],
                rationale=claim({**a, "text": a["rationale"]}),
                metric=a["success_metric"],
            )
            for a in data["recommendations"]
        ],
    )


def document(row: Synthesis, reviewed: Copy | None = None):
    """Editorial copy is an internal option. Links and names always come from saved evidence."""
    data = gemini.for_review(json.loads(row.result))
    sources = {}
    for source in data["sources"]:
        url = source["url"]
        if not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?:/[a-zA-Z0-9_./~-]*)?", url):
            raise ValueError("Unsafe source link")
        sources[source["source_id"]] = {
            "company": source["company"],
            "url": url,
            "date": datetime.fromisoformat(source["checked_at"]).strftime("%d %b %Y"),
        }
    copy = reviewed or automatic(data)
    if [p.company for p in copy.profiles] != [p["company"] for p in data["profiles"]]:
        raise ValueError("Company mismatch")

    def validate_refs(obj, company=None):
        if isinstance(obj, Claim):
            if bool(obj.text) != bool(obj.refs) or any(
                ref not in sources or (company and sources[ref]["company"] != company)
                for ref in obj.refs
            ):
                raise ValueError("Invalid report citation")
        elif isinstance(obj, Record):
            for _, value in obj:
                validate_refs(value, obj.company if isinstance(obj, Profile) else company)
        elif isinstance(obj, list):
            for item in obj:
                validate_refs(item, company)

    validate_refs(copy)
    return {
        **copy.model_dump(),
        "company": copy.profiles[0].company,
        "date": datetime.fromtimestamp(row.finished, UTC).strftime("%d %B %Y"),
        "reviewed": reviewed is not None,
        "model": data["model"],
        "sources": sources,
        "limitations": data["limitations"],
        "withheld": 0 if reviewed else len(data["review_flags"]),
    }


def render(doc):
    return templates.get_template("report.html").render(**doc)


def save(db, row, doc):
    """A unique row per analysis prevents concurrent downloads from creating duplicates."""
    values = {
        "analysis_id": row.analysis_id,
        "attempt": row.attempt,
        "created": int(time.time()),
        "document": json.dumps(doc, ensure_ascii=False),
        "html": render(doc),
    }
    statement = insert(Report).values(**values)
    db.execute(
        statement.on_conflict_do_update(
            index_elements=["analysis_id"], set_=values, where=Report.attempt != row.attempt
        )
    )
    db.commit()
    return db.get(Report, row.analysis_id)


def report_routes(owned, session):
    router = APIRouter()

    @router.get(
        "/analyses/{analysis_id}/report",
        response_class=HTMLResponse,
        responses={200: {"content": {"application/json": {}}}},
    )
    def report(
        format: Literal["html", "json"] = "html",
        download: bool = False,
        job: Analysis = Depends(owned),
        db: Session = Depends(session),
    ):
        """View or download a saved comparison. No external requests or message delivery."""
        row = db.get(Synthesis, job.id)
        if not row or row.status != "completed" or not row.result:
            raise HTTPException(409, "A completed analysis is required for this report.")
        saved = db.get(Report, job.id)
        if not saved or saved.attempt != row.attempt:
            try:
                saved = save(db, row, document(row))
            except ValueError as exc:
                raise HTTPException(409, "Review the saved evidence before rendering.") from exc
        doc = json.loads(saved.document)
        headers = {}
        if download:
            slug = re.sub(r"[^A-Za-z0-9]+", "-", doc["company"]).strip("-") or "Company"
            headers["Content-Disposition"] = (
                f'attachment; filename="{slug}-Competitive-Report.{format}"'
            )
        if format == "json":
            return JSONResponse(doc, headers=headers)
        return HTMLResponse(saved.html, headers=headers)

    return router
