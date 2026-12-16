"""Provision the research and diagnostic workflows with separate service keys."""

import json
import os
import secrets
import subprocess
import tempfile
from pathlib import Path

from app.db import private_dir
from app.setup import write_private

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "n8n/local"
WORKFLOWS = [ROOT / "n8n/check.json", ROOT / "n8n/research.json"]


def main():
    os.umask(0o077)
    private = private_dir()
    if not private.is_dir() or private.stat().st_mode & 0o077:
        raise SystemExit("Initialize the private directory with python -m app.setup first.")
    credentials = []
    for filename, cred_id, title, header in (
        ("workflow.key", "LocalInboundKey1", "FastAPI to n8n", "X-Workflow-Key"),
        ("callback.key", "LocalCallbackKey", "n8n to FastAPI", "X-Callback-Key"),
    ):
        path = private / filename
        if not path.exists():
            write_private(path, secrets.token_urlsafe(32).encode())
        credentials.append(
            {
                "id": cred_id,
                "name": title,
                "type": "httpHeaderAuth",
                "data": {"name": header, "value": path.read_text().strip()},
            }
        )

    # n8n encrypts credential records on import. Keep the transient CLI input
    # private even if the import fails, then unlink it on context exit.
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", dir=private) as f:
        json.dump(credentials, f)
        f.flush()
        subprocess.run([CLI, "import:credentials", "--input=" + f.name], check=True)
    for workflow in WORKFLOWS:
        publish(workflow)


def publish(workflow):
    subprocess.run([CLI, "import:workflow", "--input=" + str(workflow)], check=True)
    subprocess.run(
        [CLI, "publish:workflow", "--id=" + json.loads(workflow.read_text())["id"]], check=True
    )


if __name__ == "__main__":
    main()
