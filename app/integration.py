"""Check one authenticated request in both directions, without customer data."""

import secrets
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict

PROBE = "http://127.0.0.1:5678/webhook/competitive-intelligence-check"


class Probe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    challenge: UUID


def credential(folder: Path, name: str) -> str:
    try:
        value = (folder / name).read_text().strip()
        if len(value) >= 32:
            return value
    except OSError:
        pass
    raise HTTPException(503, "Workflow credentials unavailable. Run n8n setup.")


def integration_routes(folder: Path, owner) -> APIRouter:
    routes = APIRouter()
    # Each local server has a single worker. This short-lived challenge verifies
    # that a callback actually arrived, even if a webhook returns the right JSON.
    pending: set[UUID] = set()

    @routes.post("/internal/n8n/check", include_in_schema=False)
    async def callback(body: Probe, x_callback_key: str = Header(default="")):
        if not secrets.compare_digest(
            x_callback_key.encode(), credential(folder, "callback.key").encode()
        ):
            raise HTTPException(401, "Service authorization required.")
        if body.challenge not in pending:
            raise HTTPException(409, "Unknown or expired challenge.")
        pending.remove(body.challenge)
        return {"challenge": str(body.challenge), "acknowledged": True}

    @routes.post("/integrations/n8n/check", dependencies=[Depends(owner)])
    async def check():
        key = credential(folder, "workflow.key")
        challenge = uuid4()
        pending.add(challenge)
        try:
            async with httpx.AsyncClient(
                trust_env=False, timeout=12, follow_redirects=False
            ) as client:
                response = await client.post(
                    PROBE,
                    headers={"X-Workflow-Key": key},
                    json={"challenge": str(challenge)},
                )
            response.raise_for_status()
            if challenge in pending or response.json() != {
                "challenge": str(challenge),
                "acknowledged": True,
            }:
                raise ValueError
        except (httpx.HTTPError, ValueError):
            raise HTTPException(
                502, "n8n did not complete the callback. Check the local workflow."
            ) from None
        finally:
            pending.discard(challenge)
        return {"status": "ok", "webhook": "verified", "callback": "verified"}

    return routes
