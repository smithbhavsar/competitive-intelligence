import hashlib
import os
from pathlib import Path

from sqlalchemy import URL, ForeignKey, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def private_dir() -> Path:
    return Path(os.environ.get("INTEL_DATA_DIR", ".private")).resolve()


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class Base(DeclarativeBase):
    pass


class Customer(Base):
    __tablename__ = "customers"
    id: Mapped[int] = mapped_column(primary_key=True)
    label: Mapped[str] = mapped_column(unique=True)
    key_digest: Mapped[str] = mapped_column(unique=True)


class OAuthSession(Base):
    __tablename__ = "oauth_sessions"
    cookie_digest: Mapped[str] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    expires_at: Mapped[int]
    state_digest: Mapped[str | None] = mapped_column(unique=True)
    protected_data: Mapped[bytes | None]


class Connection(Base):
    __tablename__ = "email_connections"
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), primary_key=True)
    google_subject: Mapped[str] = mapped_column(unique=True)
    email: Mapped[str] = mapped_column(unique=True)
    encrypted_refresh: Mapped[bytes]


def make_engine(folder: Path):
    engine = create_engine(
        URL.create("sqlite", database=str(folder / "app.db")), hide_parameters=True
    )

    @event.listens_for(engine, "connect")
    def set_fk(connection, record):
        connection.execute("PRAGMA foreign_keys=ON")

    return engine


class Analysis(Base):
    __tablename__ = "analyses"
    id: Mapped[str] = mapped_column(primary_key=True)
    run_id: Mapped[str] = mapped_column(unique=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    request_json: Mapped[str]
    status: Mapped[str]
    created: Mapped[int]
    deadline: Mapped[int]
    error: Mapped[str | None]


class Source(Base):
    __tablename__ = "sources"
    analysis_id: Mapped[str] = mapped_column(ForeignKey("analyses.id"), primary_key=True)
    source_id: Mapped[str] = mapped_column(primary_key=True)
    company: Mapped[str]
    purpose: Mapped[str]
    url: Mapped[str]
    status: Mapped[str]
    retrieved: Mapped[int | None]
    evidence: Mapped[str | None]


class Synthesis(Base):
    __tablename__ = "syntheses"
    analysis_id: Mapped[str] = mapped_column(ForeignKey("analyses.id"), primary_key=True)
    attempt: Mapped[str]
    status: Mapped[str]
    started: Mapped[int]
    finished: Mapped[int | None]
    error: Mapped[str | None]
    result: Mapped[str | None]


class Report(Base):
    __tablename__ = "reports"
    analysis_id: Mapped[str] = mapped_column(ForeignKey("syntheses.analysis_id"), primary_key=True)
    attempt: Mapped[str]
    created: Mapped[int]
    document: Mapped[str]
    html: Mapped[str]


class Delivery(Base):
    __tablename__ = "deliveries"
    analysis_id: Mapped[str] = mapped_column(ForeignKey("reports.analysis_id"), primary_key=True)
    key_digest: Mapped[str] = mapped_column(primary_key=True)
    sender: Mapped[str]
    recipient: Mapped[str]
    subject: Mapped[str]
    status: Mapped[str]
    started: Mapped[int]
    finished: Mapped[int | None]
    gmail_id: Mapped[str | None]
    error: Mapped[str | None]
