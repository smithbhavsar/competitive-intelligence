"""Run synthesis once per job, keeping successful results across restarts."""

import json
import time
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy import select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app import gemini
from app.db import Analysis, Report, Source, Synthesis

TIMEOUT = 180


def mark_expired(db: Session):
    db.execute(
        update(Synthesis)
        .where(
            Synthesis.status.in_(["queued", "running"]), Synthesis.started < time.time() - TIMEOUT
        )
        .values(
            status="failed",
            finished=int(time.time()),
            error="Gemini analysis timed out. Retry from the saved research.",
        )
    )
    db.commit()


def run(engine, folder, analysis_id, attempt):
    with Session(engine) as db:
        match = (Synthesis.analysis_id == analysis_id, Synthesis.attempt == attempt)
        claimed = db.execute(
            update(Synthesis).where(*match, Synthesis.status == "queued").values(status="running")
        )
        db.commit()
        if claimed.rowcount != 1:
            return
        try:
            job = db.get(Analysis, analysis_id)
            request = json.loads(job.request_json)
            sources = db.scalars(
                select(Source).where(Source.analysis_id == job.id).order_by(Source.source_id)
            ).all()
            db.expunge_all()
            db.rollback()
            result = gemini.generate(folder, request, sources)
            outcome = {
                "status": "completed",
                "result": json.dumps(result, ensure_ascii=False),
                "error": None,
            }
        except gemini.AnalysisError as exc:
            outcome = {"status": "failed", "error": str(exc)}
        except Exception:
            # Never log request bodies, provider exceptions or credentials.
            outcome = {
                "status": "failed",
                "error": "Unable to process the comparison. Research is saved.",
            }
        db.execute(
            update(Synthesis)
            .where(*match, Synthesis.status == "running")
            .values(**outcome, finished=int(time.time()))
        )
        db.commit()


def enqueue(db, engine, folder, analysis_id, tasks):
    attempt = str(uuid4())
    new = {
        "analysis_id": analysis_id,
        "attempt": attempt,
        "status": "queued",
        "started": int(time.time()),
    }
    action = (
        insert(Synthesis)
        .values(**new)
        .on_conflict_do_update(
            index_elements=["analysis_id"],
            set_={**new, "error": None, "result": None, "finished": None},
            where=Synthesis.status == "failed",
        )
    )
    if db.execute(action).rowcount:
        tasks.add_task(run, engine, folder, analysis_id, attempt)


def state(db, job):
    row = db.get(Synthesis, job.id)
    if row and row.status in ("queued", "running") and row.started < time.time() - TIMEOUT:
        mark_expired(db)
    ready = row is not None and row.status == "completed"
    report_status = "pending"
    if ready:
        saved_attempt = db.scalar(select(Report.attempt).where(Report.analysis_id == job.id))
        report_status = "generated" if saved_attempt == row.attempt else "available"
    return {
        "report_status": report_status,
        "report_url": f"/analyses/{job.id}/report" if ready else None,
        "stage": "synthesis" if row else "research",
        "status": row.status if row else job.status,
        "research_status": job.status,
        "synthesis_status": row.status if row else "not_started",
        "error": row.error if row else job.error,
        "insights_url": f"/analyses/{job.id}/insights",
    }


def synthesis_routes(engine, folder, owned, session):
    router = APIRouter()
    with Session(engine) as db:
        mark_expired(db)

    @router.post("/analyses/{analysis_id}/insights", status_code=202)
    def start_synthesis(
        tasks: BackgroundTasks, job: Analysis = Depends(owned), db: Session = Depends(session)
    ):
        """Analyse existing research or retry a failed attempt. Completed runs are reused."""
        if job.status != "completed":
            raise HTTPException(409, "Only completed research can be analysed.")
        mark_expired(db)
        enqueue(db, engine, folder, job.id, tasks)
        db.commit()
        return state(db, job)

    @router.get("/analyses/{analysis_id}/insights")
    def insights(job: Analysis = Depends(owned), db: Session = Depends(session)):
        """Return validated comparison JSON and its source index for the authenticated owner."""
        info = state(db, job)
        row = db.get(Synthesis, job.id)
        return {
            "analysis_id": job.id,
            **info,
            "insights": gemini.for_review(json.loads(row.result)) if row and row.result else None,
        }

    return router
