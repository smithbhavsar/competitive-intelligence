"""Local-only server. Query strings can contain short-lived Google codes."""

import os

import uvicorn

from app.db import private_dir
from app.main import create_app
from app.setup import prepare

if __name__ == "__main__":
    os.umask(0o077)
    prepare(private_dir())
    uvicorn.run(create_app(), host="127.0.0.1", port=8000, access_log=False)
