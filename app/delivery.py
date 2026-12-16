"""Owner-triggered Gmail delivery. Commit a reservation before any network operation."""

import json
import time
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import mail
from app.db import Analysis, Connection, Delivery, Report, Synthesis, digest
from app.oauth import GrantError, Rejected
from app.sources import AnalysisInput, mailbox

UNKNOWN = (
    "Gmail acceptance is uncertain. Check Sent and the recipient inbox before any further action."
)
RECONNECT = "Reconnect the same Gmail account and check its send permission."
STALE = 180


def expire(db):
    now = int(time.time())
    for phase, status, reason in [
        ("preparing", "failed", "Preparation timed out before submission."),
        ("sending", "unknown", UNKNOWN),
    ]:
        db.execute(
            update(Delivery)
            .where(Delivery.status == phase, Delivery.started < now - STALE)
            .values(status=status, finished=now, error=reason)
        )
    db.commit()


def latest(db, job):
    row = db.scalar(
        select(Delivery)
        .where(Delivery.analysis_id == job.id)
        .order_by(
            (Delivery.status != "failed").desc(), Delivery.started.desc(), Delivery.finished.desc()
        )
        .limit(1)
    )
    if row and row.status in ("preparing", "sending") and row.started < time.time() - STALE:
        expire(db)
    return row


def state(db, job):
    row = latest(db, job)
    return {
        "email_status": row.status if row else "not_requested",
        "email_error": row.error if row else None,
        "email_url": f"/analyses/{job.id}/email",
    }


def details(row):
    return {
        "analysis_id": row.analysis_id,
        "status": row.status,
        "sender": row.sender,
        "recipient": row.recipient,
        "subject": row.subject,
        "gmail_message_id": row.gmail_id,
        "error": row.error,
        "requested_at": datetime.fromtimestamp(row.started, UTC),
        "finished_at": datetime.fromtimestamp(row.finished, UTC) if row.finished else None,
    }


def envelope(db, job):
    account = db.get(Connection, job.customer_id)
    if not account:
        raise HTTPException(409, "Connect the customer's Gmail account first.")
    row = db.get(Synthesis, job.id)
    report = db.get(Report, job.id)
    if not report or not row or row.status != "completed" or report.attempt != row.attempt:
        raise HTTPException(409, "Open the completed report before emailing it.")
    try:
        saved = AnalysisInput.model_validate_json(job.request_json)
        recipient = saved.recipient
        if mailbox(recipient) == mailbox(account.email):
            raise ValueError
        if recipient.lower().split("@")[1] in {"example.com", "example.org", "example.net"}:
            raise ValueError
    except ValueError:
        raise HTTPException(409, "Use a valid saved recipient separate from the sender.") from None
    return account, recipient, json.loads(report.document)


def deliver(db, job, key, google, box):
    identity = (job.id, digest(key))
    prior = db.get(Delivery, identity)
    if prior:
        if prior.status in ("preparing", "sending"):
            expire(db)
        return details(prior)
    current = latest(db, job)
    if current and current.status != "failed":
        raise HTTPException(409, "A delivery already exists. Check the email status.")
    account, recipient, doc = envelope(db, job)
    sender = account.email
    encrypted = account.encrypted_refresh
    subject = account.google_subject
    attempt = Delivery(
        analysis_id=job.id,
        key_digest=identity[1],
        sender=sender,
        recipient=recipient,
        subject=mail.subject(doc),
        status="preparing",
        started=int(time.time()),
    )
    db.add(attempt)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        previous = db.get(Delivery, identity)
        if previous:
            return details(previous)
        raise HTTPException(409, "A delivery already exists. Check the email status.") from None

    def transition(before, after, error=None, message_id=None):
        changed = db.execute(
            update(Delivery)
            .where(
                Delivery.analysis_id == identity[0],
                Delivery.key_digest == identity[1],
                Delivery.status == before,
            )
            .values(
                status=after,
                error=error,
                gmail_id=message_id,
                finished=None if after == "sending" else int(time.time()),
            )
        )
        db.commit()
        return changed.rowcount == 1

    try:
        message = mail.compose(doc, sender, recipient)
        token = google.sender_token(box.decrypt(encrypted).decode(), subject, sender)
    except GrantError:
        transition("preparing", "failed", RECONNECT)
    except Exception:
        transition(
            "preparing",
            "failed",
            "Could not prepare email or verify the sender. Nothing was submitted.",
        )
    else:
        if transition("preparing", "sending"):
            try:
                result = google.send_message(token, message)
                if not isinstance(result, str) or not result.strip():
                    raise ValueError
            except Rejected as exc:
                reason = {
                    401: RECONNECT,
                    403: "Gmail denied sending. Check permissions and sending limits.",
                    429: "Gmail rate limit reached. Wait before trying again.",
                }.get(exc.args[0], "Gmail rejected the message. Check recipient and content.")
                transition("sending", "failed", reason)
            except Exception:
                transition("sending", "unknown", UNKNOWN)
            else:
                transition("sending", "accepted", message_id=result)
    return details(db.get(Delivery, identity))


def delivery_routes(engine, owned, session, google, box):
    router = APIRouter()
    with Session(engine) as db:
        expire(db)

    @router.get("/analyses/{analysis_id}/email")
    def status(job: Analysis = Depends(owned), db: Session = Depends(session)):
        """Read the latest attempt or preview its saved envelope without sending."""
        row = latest(db, job)
        if row:
            return details(row)
        account, recipient, doc = envelope(db, job)
        return {
            "analysis_id": job.id,
            "status": "not_requested",
            "sender": account.email,
            "recipient": recipient,
            "subject": mail.subject(doc),
            "gmail_message_id": None,
            "error": None,
        }

    @router.get("/analyses/{analysis_id}/email/preview", response_class=HTMLResponse)
    def preview(job: Analysis = Depends(owned), db: Session = Depends(session)):
        """Render the email body without contacting Google."""
        _, _, doc = envelope(db, job)
        return HTMLResponse(
            mail.body(doc),
            headers={
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
            },
        )

    @router.post("/analyses/{analysis_id}/email")
    def send(
        request: Request,
        idempotency_key: Annotated[
            str, Header(min_length=8, max_length=128, pattern=r"^[a-zA-Z0-9._-]+$")
        ],
        job: Analysis = Depends(owned),
        db: Session = Depends(session),
    ):
        """Send once from the authenticated owner's connected Gmail to the saved recipient."""
        if (
            request.query_params
            or request.headers.get("content-length", "0") != "0"
            or request.headers.get("transfer-encoding")
        ):
            raise HTTPException(
                400, "Supply only the API and idempotency headers. No address overrides."
            )
        return deliver(db, job, idempotency_key, google, box)

    return router
