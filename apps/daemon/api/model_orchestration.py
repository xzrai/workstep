"""Chain-based model orchestration config API (host-level settings)."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict

from services.model_orchestration import (
    OrchestrationConflictError,
    get_config,
    provider_options,
    save_config,
)

router = APIRouter(prefix="/api/model-orchestration")


class OrchestrationSaveRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    enabled_default: bool = True
    entries: list[dict]
    expected_revision: int | None = None


@router.get("/config")
async def read_config():
    return await asyncio.to_thread(get_config)


@router.get("/provider-options/{engine_id}")
async def read_provider_options(engine_id: str):
    def load():
        return {"options": provider_options(engine_id)}
    return await asyncio.to_thread(load)


@router.put("/config")
async def write_config(request: OrchestrationSaveRequest):
    payload = request.model_dump()
    expected = payload.pop("expected_revision", None)

    def save():
        try:
            return save_config(payload, expected_revision=expected)
        except OrchestrationConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return await asyncio.to_thread(save)