"""Run database migrations and provision demo customers without logging secrets."""

import os
import secrets
from pathlib import Path

from alembic import command
from alembic.config import Config
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import Customer, digest, make_engine, private_dir


def write_private(path, value):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(value)


def prepare(folder: Path):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.stat().st_mode & 0o077:
        raise RuntimeError("Choose a private data directory with mode 700.")
    key = folder / "encryption.key"
    if not key.exists():
        if (folder / "app.db").exists():
            raise RuntimeError("Restore the original encryption key before starting.")
        write_private(key, Fernet.generate_key())
    Fernet(key.read_bytes())
    engine = make_engine(folder)
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "migrations"))
    cfg.attributes["engine"] = engine
    command.upgrade(cfg, "head")
    with Session(engine) as db:
        for label in ("A", "B"):
            path = folder / f"customer-{label}.key"
            existing = db.scalar(select(Customer).where(Customer.label == label))
            if existing:
                if not path.exists() or digest(path.read_text()) != existing.key_digest:
                    raise RuntimeError(f"Restore the original key for customer {label}.")
                continue
            if not path.exists():
                write_private(path, secrets.token_urlsafe(32).encode())
            db.add(Customer(label=label, key_digest=digest(path.read_text())))
        db.commit()
    engine.dispose()


if __name__ == "__main__":
    os.umask(0o077)
    prepare(private_dir())
    print("Database ready. Customer A and B credentials are in private storage.")
