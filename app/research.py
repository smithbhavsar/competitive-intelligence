"""Queue, claim, and validate an evidence collection job."""

import json
import re
import secrets
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException
from pydantic import Field, StringConstraints, model_validator
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app import delivery, reports, synthesis
from app.db import Analysis, Connection, Customer, Source
from app.integration import credential
from app.sources import SITES, AnalysisInput, Strict, mailbox, plan

WEBHOOK = "http://127.0.0.1:5678/webhook/competitive-research"
Excerpt = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]


class PageResult(Strict):
    source_id: str = Field(pattern=r"^S[1-9]$")
    url: str = Field(max_length=500)
    status: Literal[
        "ok",
        "network_error",
        "http_error",
        "not_html",
        "too_large",
        "no_text",
        "redirect",
        "access_denied",
    ]
    http_status: int | None = Field(default=None, ge=100, le=599)
    title: str = Field(default="", max_length=240)
    overview: str = Field(default="", max_length=500)
    features: list[Excerpt] = Field(default_factory=list, max_length=12)
    pricing: list[Excerpt] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def valid(self):
        if self.status == "ok" and (
            self.http_status != 200
            or not (self.features or self.pricing or len(self.overview) > 30)
        ):
            raise ValueError("Successful sources require content.")
        if self.status != "ok" and (self.title or self.overview or self.features or self.pricing):
            raise ValueError("Unavailable pages cannot supply facts.")
        return self


class Findings(Strict):
    pages: list[PageResult] = Field(min_length=1, max_length=9)


def annotated_evidence(source):
    if not source.evidence:
        return {}
    data = json.loads(source.evidence)
    prices = data.get("pricing", [])
    if prices:
        multiple = any(
            len(re.findall(r"[$€£₹]\s*\d", q)) > 1
            or re.search(r"/year /month|\d+monitors\d+", q, re.I)
            for q in prices
        )
        data["pricing_note"] = (
            "Multiple amounts or billing intervals appear together. Check the original page before citing a price."
            if multiple
            else "Source excerpts only. Check plan, currency, volume and billing period before comparing."
        )
    elif "pricing" in source.purpose:
        data["pricing_note"] = "No reliable pricing excerpt available."
    return data


def dispatch(engine, run_id, key):
    try:
        result = httpx.post(
            WEBHOOK,
            json={"run_id": run_id},
            headers={"X-Workflow-Key": key},
            timeout=10,
            follow_redirects=False,
            trust_env=False,
        )
        result.raise_for_status()
    except httpx.HTTPError:
        with Session(engine) as db:
            db.execute(
                update(Analysis)
                .where(Analysis.run_id == run_id, Analysis.status == "queued")
                .values(
                    status="failed",
                    error="n8n did not accept the job. Check that the workflow is published.",
                )
            )
            db.commit()


def expire(db):
    db.execute(
        update(Analysis)
        .where(Analysis.status.in_(["queued", "running"]), Analysis.deadline <= time.time())
        .values(status="failed", error="Research timed out before the workflow returned evidence.")
    )
    db.commit()


def read_sources(db, job):
    return db.scalars(
        select(Source).where(Source.analysis_id == job.id).order_by(Source.source_id)
    ).all()


def research_routes(folder: Path, engine, owner, session, google, box):
    routes = APIRouter()
    with Session(engine) as db:
        expire(db)

    def service(x_callback_key: str = Header(default="")):
        if not secrets.compare_digest(
            x_callback_key.encode(), credential(folder, "callback.key").encode()
        ):
            raise HTTPException(401, "Service authorization required.")

    def owned(
        analysis_id: UUID, customer: Customer = Depends(owner), db: Session = Depends(session)
    ):
        job = db.scalar(
            select(Analysis).where(
                Analysis.id == str(analysis_id), Analysis.customer_id == customer.id
            )
        )
        if not job:
            raise HTTPException(404, "Analysis not found.")
        if job.status in ("queued", "running") and job.deadline <= time.time():
            expire(db)
        return job

    routes.include_router(synthesis.synthesis_routes(engine, folder, owned, session))

    routes.include_router(reports.report_routes(owned, session))

    routes.include_router(delivery.delivery_routes(engine, owned, session, google, box))

    @routes.get("/research/sites")
    def sites():
        return [{"name": s["name"], "website": "https://" + h} for h, s in SITES.items()]

    @routes.post("/analyses", status_code=202)
    def submit(
        body: AnalysisInput,
        tasks: BackgroundTasks,
        customer: Customer = Depends(owner),
        db: Session = Depends(session),
    ):
        account = db.get(Connection, customer.id)
        if account and mailbox(account.email) == mailbox(body.recipient):
            raise HTTPException(422, "Choose a recipient separate from the sender.")
        key = credential(folder, "workflow.key")
        analysis_id, run_id = str(uuid4()), str(uuid4())
        now = int(time.time())
        db.add(
            Analysis(
                id=analysis_id,
                run_id=run_id,
                customer_id=customer.id,
                request_json=body.model_dump_json(),
                status="queued",
                created=now,
                deadline=now + 300,
            )
        )
        db.commit()
        tasks.add_task(dispatch, engine, run_id, key)
        return {
            "analysis_id": analysis_id,
            "stage": "research",
            "status": "queued",
            "status_url": f"/analyses/{analysis_id}",
        }

    @routes.get("/analyses")
    def recent(customer: Customer = Depends(owner), db: Session = Depends(session)):
        expire(db)
        jobs = db.scalars(
            select(Analysis)
            .where(Analysis.customer_id == customer.id)
            .order_by(Analysis.created.desc(), Analysis.id.desc())
            .limit(20)
        )
        return [
            {
                "analysis_id": j.id,
                "company": json.loads(j.request_json)["company"]["name"],
                **synthesis.state(db, j),
                **delivery.state(db, j),
                "created": datetime.fromtimestamp(j.created, UTC),
                "research_url": f"/analyses/{j.id}/research",
            }
            for j in jobs
        ]

    @routes.get("/analyses/{analysis_id}")
    def status(job: Analysis = Depends(owned), db: Session = Depends(session)):
        return {
            "analysis_id": job.id,
            **synthesis.state(db, job),
            "research_url": f"/analyses/{job.id}/research",
            **delivery.state(db, job),
        }

    @routes.get("/analyses/{analysis_id}/research")
    def research(job: Analysis = Depends(owned), db: Session = Depends(session)):
        request = json.loads(job.request_json)
        pages = read_sources(db, job)
        return {
            "analysis_id": job.id,
            "stage": "research",
            "status": job.status,
            "error": job.error,
            "company": request["company"],
            "competitors": request["competitors"],
            "priorities": request["priorities"],
            "sources": [
                {
                    "source_id": p.source_id,
                    "company": p.company,
                    "purpose": p.purpose,
                    "url": p.url,
                    "status": p.status,
                    "checked_at": datetime.fromtimestamp(p.retrieved, UTC) if p.retrieved else None,
                    **annotated_evidence(p),
                }
                for p in pages
            ],
        }

    @routes.post(
        "/internal/runs/{run_id}/start", dependencies=[Depends(service)], include_in_schema=False
    )
    def start(run_id: UUID, db: Session = Depends(session)):
        row = db.execute(
            update(Analysis)
            .where(
                Analysis.run_id == str(run_id),
                Analysis.status == "queued",
                Analysis.deadline > time.time(),
            )
            .values(status="running")
            .returning(Analysis.id, Analysis.request_json)
        ).one_or_none()
        db.commit()
        if not row:
            raise HTTPException(409, "Unknown, expired or already claimed run.")
        pages = plan(AnalysisInput.model_validate_json(row.request_json))
        targets = []
        for page in pages:
            db.add(Source(analysis_id=row.id, **page))
            if page["status"] == "pending":
                targets.append({k: page[k] for k in ("source_id", "purpose", "url")})
        if not targets:
            db.execute(
                update(Analysis)
                .where(Analysis.id == row.id)
                .values(
                    status="failed",
                    error="No approved pages available. Check the sites' access rules.",
                )
            )
        db.commit()
        return {"run_id": str(run_id), "pages": targets}

    @routes.post(
        "/internal/runs/{run_id}/result", dependencies=[Depends(service)], include_in_schema=False
    )
    def finish(
        run_id: UUID, results: Findings, tasks: BackgroundTasks, db: Session = Depends(session)
    ):
        # Reserve the transition and persist evidence in one transaction. An invalid
        # response rolls back the reservation, allowing a valid callback to follow.
        row = db.execute(
            update(Analysis)
            .where(
                Analysis.run_id == str(run_id),
                Analysis.status == "running",
                Analysis.deadline > time.time(),
            )
            .values(status="completed")
            .returning(Analysis.id, Analysis.request_json)
        ).one_or_none()
        if not row:
            raise HTTPException(409, "Run is no longer accepting results.")
        job = db.get(Analysis, row.id)
        sources = {p.source_id: p for p in read_sources(db, job) if p.status == "pending"}
        if len(sources) != len(results.pages) or set(sources) != {
            p.source_id for p in results.pages
        }:
            raise HTTPException(422, "The response must cover each requested page exactly once.")
        covered = set()
        for page in results.pages:
            record = sources[page.source_id]
            if record.url != page.url:
                raise HTTPException(422, "Source URL mismatch.")
            record.status = page.status
            record.retrieved = int(time.time())
            record.evidence = page.model_dump_json(exclude={"status", "source_id", "url"})
            if page.status == "ok":
                covered.add(record.company)
        request = AnalysisInput.model_validate_json(row.request_json)
        missing = [
            c.name
            for c in [request.company, *request.competitors]
            if c.website and c.name not in covered
        ]
        if missing:
            job.status = "failed"
            job.error = (
                "No usable public evidence for " + ", ".join(missing) + ". Review source statuses."
            )
        else:
            synthesis.enqueue(db, engine, folder, job.id, tasks)
        outcome = job.status
        db.commit()
        return {"status": outcome}

    return routes
