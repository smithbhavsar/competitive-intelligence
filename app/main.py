import json
import secrets
import time
from pathlib import Path

from cryptography.fernet import Fernet
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.security import APIKeyHeader
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.db import Connection, Customer, OAuthSession, digest, make_engine, private_dir
from app.integration import integration_routes
from app.oauth import Google, GrantError
from app.research import research_routes

COOKIE = "connection_session"
HEADER = APIKeyHeader(name="X-API-Key", auto_error=False)
TTL = 600


def create_app(folder=None, provider=None):
    folder = folder or private_dir()
    box = Fernet((folder / "encryption.key").read_bytes())
    engine = make_engine(folder)
    google = provider or Google()
    app = FastAPI(title="Competitive Intelligence", version="0.1.0", redoc_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, exc: RequestValidationError):
        # Default validation responses can echo an entire rejected payload or header.
        errors = [{"loc": list(e["loc"]), "type": e["type"], "msg": e["msg"]} for e in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": errors})

    @app.middleware("http")
    async def privacy(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def session():
        with Session(engine) as db:
            yield db

    def owner(key: str | None = Depends(HEADER), db: Session = Depends(session)):
        customer = (
            db.scalar(select(Customer).where(Customer.key_digest == digest(key))) if key else None
        )
        if customer is None:
            raise HTTPException(401, "Valid customer key required.")
        return customer

    @app.get("/", include_in_schema=False)
    def landing():
        return FileResponse(Path(__file__).with_name("connect.html"))

    @app.get("/health")
    def health(db: Session = Depends(session)):
        db.execute(select(Customer.id).limit(1))
        return {"status": "ok"}

    @app.get("/me")
    def me(customer: Customer = Depends(owner)):
        return {"customer": customer.label}

    @app.get("/gmail/status")
    def status(customer: Customer = Depends(owner), db: Session = Depends(session)):
        account = db.get(Connection, customer.id)
        return {
            "customer": customer.label,
            "connected": account is not None,
            "sender": account.email if account else None,
        }

    @app.post("/gmail/connect", status_code=204)
    def connect(customer: Customer = Depends(owner), db: Session = Depends(session)):
        cookie = secrets.token_urlsafe(32)
        db.execute(delete(OAuthSession).where(OAuthSession.expires_at <= time.time()))
        db.add(
            OAuthSession(
                cookie_digest=digest(cookie),
                customer_id=customer.id,
                expires_at=int(time.time()) + TTL,
            )
        )
        db.commit()
        response = Response(status_code=204)
        response.set_cookie(
            COOKIE, cookie, max_age=TTL, httponly=True, samesite="lax", path="/gmail"
        )
        return response

    @app.get("/gmail/authorize", include_in_schema=False)
    def authorize(request: Request, db: Session = Depends(session)):
        state, nonce, verifier = [secrets.token_urlsafe(40) for _ in range(3)]
        result = db.execute(
            update(OAuthSession)
            .where(
                OAuthSession.cookie_digest == digest(request.cookies.get(COOKIE, "")),
                OAuthSession.expires_at > time.time(),
                OAuthSession.state_digest.is_(None),
            )
            .values(
                state_digest=digest(state),
                protected_data=box.encrypt(json.dumps([nonce, verifier]).encode()),
            )
        )
        if result.rowcount != 1:
            raise HTTPException(400, "Start a fresh Gmail connection.")
        db.commit()
        return RedirectResponse(google.url(state, nonce, verifier), status_code=303)

    @app.get("/gmail/callback", include_in_schema=False)
    def callback(request: Request, db: Session = Depends(session)):
        state = request.query_params.get("state", "")
        code = request.query_params.get("code", "")
        # Consume the challenge exactly once, even when Google denies access.
        entry = db.execute(
            delete(OAuthSession)
            .where(
                OAuthSession.cookie_digest == digest(request.cookies.get(COOKIE, "")),
                OAuthSession.state_digest == digest(state),
                OAuthSession.expires_at > time.time(),
            )
            .returning(OAuthSession.customer_id, OAuthSession.protected_data)
        ).one_or_none()
        db.commit()
        if not entry:
            raise HTTPException(400, "Invalid or expired connection. Start again.")
        if not code or "error" in request.query_params:
            raise HTTPException(400, "Google authorization was cancelled or denied.")
        nonce, verifier = json.loads(box.decrypt(entry.protected_data))
        try:
            grant = google.exchange(code, nonce, verifier)
        except GrantError as error:
            raise HTTPException(
                400, "Google could not confirm your email and send permission."
            ) from error
        account = db.get(Connection, entry.customer_id)
        if account and account.google_subject != grant.subject:
            raise HTTPException(409, "Reconnect using the same Google account.")
        if not account:
            if not grant.refresh:
                raise HTTPException(
                    400, "Google did not provide offline access. Reconnect with consent."
                )
            account = Connection(customer_id=entry.customer_id, google_subject=grant.subject)
            db.add(account)
        account.email = grant.email
        if grant.refresh:
            account.encrypted_refresh = box.encrypt(grant.refresh.encode())
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(
                409, "This connection conflicts with an existing account."
            ) from None
        response = RedirectResponse("/?connected=1", status_code=303)
        response.delete_cookie(COOKIE, path="/gmail")
        return response

    app.include_router(integration_routes(folder, owner))
    app.include_router(research_routes(folder, engine, owner, session, google, box))
    return app
