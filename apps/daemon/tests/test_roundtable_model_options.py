"""Verified model choices for roundtable members."""

from types import SimpleNamespace
import asyncio
import threading

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from services.remote_access import ActorSnapshot, actor_context


def test_roundtable_catalog_accepts_approval_only_engines_and_keeps_test_and_note_filters(monkeypatch):
    from services import roundtable_model_options as catalog

    monkeypatch.setattr(catalog, "get_available_engines", lambda: [
        {"id": engine, "installed": True, "configured": True}
        for engine in ("codex", "antigravity", "unverified")
    ])
    monkeypatch.setattr(catalog, "create_engine", lambda engine: SimpleNamespace(
        permission_modes=lambda: ["ask"] if engine == "antigravity" else ["read-only", "workspace-write"],
        resolve_provider_catalog=lambda provider_id: (provider_id, "openai_responses") if provider_id else None,
    ))
    monkeypatch.setattr(catalog, "config_store", SimpleNamespace(
        is_engine_verified=lambda engine: engine != "unverified",
        is_engine_enabled=lambda engine: True,
        get_providers=lambda: [{"id": "provider-a", "name": "Provider A", "verified": True}],
        get_engine_models=lambda _engine: {"models": [
            {"id": "fast", "label": "Fast", "description": "Fast coding work"},
        ]},
        get_provider=lambda provider: {"name": "Provider A", "verified": provider == "provider-a",
                                       "protocols": ["openai_responses", "openai_chat_completions"]},
        get_model_pricing=lambda: {"notes": [
            {"provider_id": None, "engine_id": "codex", "model": "fast", "selection_note": "小范围改动"},
            {"provider_id": None, "engine_id": "antigravity", "model": "fast", "selection_note": "日常开发"},
            {"provider_id": None, "engine_id": "unverified", "model": "fast", "selection_note": "未测试"},
            {"provider_id": "provider-a", "engine_id": None, "model": "fast", "selection_note": "不匹配"},
            {"provider_id": "provider-a", "engine_id": None, "model": "strong", "selection_note": "架构设计"},
            {"provider_id": "provider-a", "engine_id": None, "model": "chat-only-model", "selection_note": "Other protocol"},
            {"provider_id": "provider-a", "engine_id": None, "model": "gpt-6.2-astra", "selection_note": "  "},
        ]},
    ))
    catalog.config_store.get_provider_models = lambda _provider, protocol="": {"models": [
        {"id": "strong", "label": "Strong", "description": "Complex planning", "supported_reasoning_efforts": ["high"]},
        {"id": "gpt-6.2-astra", "description": "openai"},
    ] if protocol == "openai_responses" else [{"id": "chat-only-model", "description": "Chat only"}]}

    assert catalog.list_options(SimpleNamespace(id="project")) == [
        {"engine": "codex", "model": "fast", "provider_id": "", "provider_name": "",
         "label": "Fast", "description": "小范围改动", "reasoning_efforts": []},
        {"engine": "codex", "model": "strong", "provider_id": "provider-a", "provider_name": "Provider A",
         "label": "Strong", "description": "架构设计", "reasoning_efforts": ["high"]},
        {"engine": "antigravity", "model": "fast", "provider_id": "", "provider_name": "",
         "label": "Fast", "description": "日常开发", "reasoning_efforts": []},
        {"engine": "antigravity", "model": "strong", "provider_id": "provider-a", "provider_name": "Provider A",
         "label": "Strong", "description": "架构设计", "reasoning_efforts": ["high"]},
    ]


def test_roundtable_catalog_requires_tested_effective_default_provider(monkeypatch):
    from services import roundtable_model_options as catalog

    verified = {"value": False}
    monkeypatch.setattr(catalog, "get_available_engines", lambda: [{"id": "codex", "installed": True, "configured": True}])
    monkeypatch.setattr(catalog, "create_engine", lambda _engine: SimpleNamespace(
        permission_modes=lambda: ["read-only", "workspace-write"],
        resolve_provider_catalog=lambda provider_id: ("default-provider", "openai"),
    ))
    monkeypatch.setattr(catalog, "config_store", SimpleNamespace(
        is_engine_verified=lambda _engine: True,
        is_engine_enabled=lambda _engine: True,
        get_providers=lambda: [],
        get_provider=lambda _provider: {"name": "Default provider", "verified": verified["value"]},
        get_engine_models=lambda _engine: {"models": []},
        get_model_pricing=lambda: {"notes": [
            {"provider_id": "default-provider", "engine_id": None, "model": "provider-model", "selection_note": "Coding"},
        ]},
    ))
    catalog.config_store.get_provider_models = lambda _provider, _protocol="": {"models": [
        {"id": "provider-model", "label": "Provider model", "description": "Coding"},
    ]}

    assert catalog.list_options(SimpleNamespace(id="project")) == []
    verified["value"] = True
    assert catalog.list_options(SimpleNamespace(id="project")) == [
        {"engine": "codex", "model": "provider-model", "provider_id": "default-provider",
         "provider_name": "Default provider", "label": "Provider model", "description": "Coding",
         "reasoning_efforts": []},
    ]


@pytest.mark.anyio
async def test_tested_catalog_api_keeps_event_loop_responsive(monkeypatch):
    from api import engine as api
    from services import roundtable_model_options as catalog

    project = SimpleNamespace(id="project")
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(api.project_manager, "get_project_by_id", lambda _id: project)
    def slow_list(_project):
        entered.set()
        release.wait(2)
        return [{"engine": "codex", "model": "tested", "provider_id": ""}]
    monkeypatch.setattr(catalog, "list_options", slow_list)
    app = FastAPI()
    app.include_router(api.router)
    @app.get("/health")
    async def health():
        return {"ok": True}
    actor = ActorSnapshot("worker", "Worker", "device", "Device", "managed",
                          project_id="project", access_level="read")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        with actor_context(actor):
            denied = await client.get("/api/engine/tested-models?project_id=other")
            assert denied.status_code == 403
            pending = asyncio.create_task(client.get("/api/engine/tested-models?project_id=project"))
            try:
                assert await asyncio.to_thread(entered.wait, 1)
                assert (await asyncio.wait_for(client.get("/health"), timeout=0.1)).status_code == 200
                assert not pending.done()
            finally:
                release.set()
            response = await pending
            assert response.status_code == 200
            assert response.json()["items"][0]["model"] == "tested"
