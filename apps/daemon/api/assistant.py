"""Assistant registry settings API — per-assistant default engine/model."""

import asyncio

from fastapi import APIRouter, HTTPException
from services.model_orchestration import is_chain
from pydantic import BaseModel, Field

from agent_assistants.base import assistant_registry
from engines.core.registry import create_engine, get_available_engines
from api.project_scope import require_catalog_project
from services.project_scope import workspace_engine_catalog
from services import providers as provider_service
from services.engine_efforts import is_supported_effort
from services.config import DEFAULT_EXECUTION_ENGINE, config_store

router = APIRouter(prefix="/api/assistant")

# All assistants expose the same settings fields. Each assistant follows the
# global execution engine by default and can be overridden per assistant
# (see ``config_store.get_assistant_defaults`` / ``set_assistant_defaults``).
ASSISTANT_FIELDS: tuple[str, ...] = (
    "engine",
    "model",
    "fast_model",
    "vision_model",
    "thinking_effort",
    "provider_id",
    "model_source",
)


class EnhanceConfigRequest(BaseModel):
    provider_id: str = Field(default="", max_length=200)
    model: str = Field(default="", max_length=200)
    protocol: str = Field(default="", max_length=64)


class ConcurrencyConfigRequest(BaseModel):
    auto_resume_interrupted_chats: bool | None = Field(default=None, strict=True)
    max_tasks: int = Field(default=0, ge=0)
    max_chats: int = Field(default=0, ge=0)
    schedule_exempt: bool = False
    task_retry_interval_minutes: int | None = Field(default=None, ge=0, le=10080, strict=True)


class AssistantConfigRequest(BaseModel):
    engine: str = Field(default="", max_length=100)
    model: str = Field(default="", max_length=200)
    fast_model: str = Field(default="", max_length=200)
    vision_model: str = Field(default="", max_length=200)
    thinking_effort: str = Field(default="", max_length=20)
    provider_id: str = Field(default="", max_length=200)
    model_source: str = Field(default="", max_length=78)


def _available_engines() -> list[dict]:
    return [
        item
        for item in get_available_engines()
        if item.get("installed")
        and (
            item.get("supports_coordinator")
            or item.get("id") == "pydantic_ai"
        )
    ]


def _resolved_with_engine_effort(
    name: str,
    configured: dict,
    resolved: dict,
) -> dict:
    """Resolve the thinking effort shown for an assistant default.

    Every assistant inherits the selected engine's own config when it has no
    explicit effort. An explicit coordinator default still wins because it is
    returned in ``configured``.
    """
    resolved = dict(resolved)
    resolved["thinking_effort"] = (
        configured.get("thinking_effort")
        or config_store.get_engine_thinking_effort(resolved.get("engine", ""))
        or ""
    )
    return resolved


@router.get("/list")
async def list_assistants(project_id: str = ""):
    scoped = require_catalog_project(project_id)
    def load() -> dict:
        available = _available_engines()
        if scoped:
            available = workspace_engine_catalog(available)
        assistants = []
        for config in assistant_registry.all():
            fields = list(ASSISTANT_FIELDS)
            configured = config_store.get_assistant_config(config.name)
            resolved = _resolved_with_engine_effort(
                config.name,
                configured,
                config_store.get_assistant_defaults(config.name),
            )
            assistants.append(
                {
                    "name": config.name,
                    "channel": config.channel,
                    "scope": config.scope,
                    "engine_label": config.engine_label,
                    "fields": list(fields),
                    "configured": {key: configured.get(key, "") for key in fields},
                    "resolved": {key: resolved.get(key, "") for key in fields},
                    "available_engines": available,
                }
            )
        return {"assistants": assistants}

    return await asyncio.to_thread(load)


@router.get("/enhance-config")
async def get_enhance_config():
    """Return the prompt enhancement provider, protocol and model."""
    def load() -> dict:
        config = config_store.get_prompt_enhance_config()
        providers = [
            {
                "id": item["id"],
                "name": item.get("name") or item["id"],
                "type": item.get("type") or "custom",
                "base_url": item.get("base_url") or "",
                "protocols": provider_service.normalize_provider_protocols(
                    item.get("protocols") or item.get("protocol"),
                    str(item.get("type") or "custom"),
                ),
                "enabled": bool(item.get("enabled", True)),
            }
            for item in config_store.get_providers()
            if not item.get("auth_kind")
        ]
        return {
            "provider_id": config["provider_id"],
            "model": config["model"],
            "protocol": config["protocol"],
            "providers": providers,
        }

    return await asyncio.to_thread(load)


@router.put("/enhance-config")
async def set_enhance_config(req: EnhanceConfigRequest):
    """Save the prompt enhancement provider, protocol and model."""
    provider_id = req.provider_id.strip()
    model = req.model.strip()
    protocol = req.protocol.strip()
    if provider_id or model:
        if not provider_id or not model:
            raise HTTPException(status_code=400, detail="Specify both a provider and a model")
        provider = await asyncio.to_thread(config_store.get_provider, provider_id)
        if provider is None:
            raise HTTPException(status_code=404, detail=f"Provider not found: {provider_id}")
        try:
            protocol = provider_service.select_provider_protocol(provider, protocol or None)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    else:
        protocol = ""

    def save() -> dict:
        config_store.set_prompt_enhance_config(
            provider_id=provider_id, model=model, protocol=protocol
        )
        return {"saved": True, **config_store.get_prompt_enhance_config()}

    return await asyncio.to_thread(save)


@router.get("/concurrency")
async def get_concurrency_config():
    """Return the global task/chat concurrency defaults (0 = unlimited)."""
    config = await asyncio.to_thread(config_store.get_concurrency_config)
    minutes = await asyncio.to_thread(config_store.get_task_retry_interval_minutes)
    resume = await asyncio.to_thread(config_store.get, "auto_resume_interrupted_chats", False)
    return {"saved": True, **config, "task_retry_interval_minutes": minutes, "auto_resume_interrupted_chats": resume}


@router.put("/concurrency")
async def set_concurrency_config(req: ConcurrencyConfigRequest):
    """Save global concurrency defaults and refresh the in-memory gate."""
    def save() -> dict:
        config_store.set_concurrency_config(
            max_tasks=req.max_tasks,
            max_chats=req.max_chats,
            schedule_exempt=req.schedule_exempt,
        )
        if req.auto_resume_interrupted_chats is not None:
            config_store.set("auto_resume_interrupted_chats", req.auto_resume_interrupted_chats)
        if req.task_retry_interval_minutes is not None:
            config_store.set("task_retry_interval_minutes", req.task_retry_interval_minutes)
        return config_store.get_concurrency_config()

    saved = await asyncio.to_thread(save)
    from services.concurrency import concurrency_gate

    concurrency_gate.configure(**saved)
    minutes = await asyncio.to_thread(config_store.get_task_retry_interval_minutes)
    resume = await asyncio.to_thread(config_store.get, "auto_resume_interrupted_chats", False)
    return {"saved": True, **saved, "task_retry_interval_minutes": minutes, "auto_resume_interrupted_chats": resume}


@router.put("/{name}/config")
async def set_assistant_config(name: str, req: AssistantConfigRequest):
    if name in {"digital_person", "digital_person_reflection"}:
        require_catalog_project("")
    config = assistant_registry.get(name)
    if config is None:
        raise HTTPException(status_code=404, detail=f"Assistant not found: {name}")
    engine = req.engine.strip()
    model = req.model.strip()
    fast_model = req.fast_model.strip()
    vision_model = req.vision_model.strip()
    thinking_effort = req.thinking_effort.strip()
    provider_id = req.provider_id.strip()
    # An empty override follows the global engine; do not reuse this assistant's
    # previous explicit override when the user switches back to inheritance.
    effective_engine = (
        engine
        or await asyncio.to_thread(config_store.get_execution_default_engine)
        or DEFAULT_EXECUTION_ENGINE
    )
    if not await asyncio.to_thread(is_supported_effort, thinking_effort, effective_engine, model, name):
        raise HTTPException(status_code=400, detail="Unsupported thinking intensity")
    if engine or model or fast_model or vision_model or provider_id:
        candidate = await asyncio.to_thread(create_engine, effective_engine)
        if candidate is None or not (
            candidate.capabilities.supports_coordinator
            or effective_engine == "pydantic_ai"
        ):
            raise HTTPException(status_code=400, detail=f"Assistant engine unavailable: {effective_engine}")
    if provider_id:
        provider = await asyncio.to_thread(config_store.get_provider, provider_id)
        if provider is None:
            raise HTTPException(status_code=404, detail=f"Provider not found: {provider_id}")
        if not provider.get("enabled", True):
            raise HTTPException(status_code=400, detail="Selected provider is disabled")
        candidate = await asyncio.to_thread(create_engine, effective_engine)
        if candidate is None or not candidate.supports_provider(provider):
            raise HTTPException(status_code=400, detail="Provider protocol is incompatible with the assistant engine")
    model_source = req.model_source.strip()
    if model_source and model_source != "fixed" and not is_chain(model_source):
        raise HTTPException(status_code=400, detail="Invalid model source")
    def save() -> dict:
        config_store.set_assistant_defaults(
            name,
            engine,
            model,
            fast_model,
            vision_model,
            thinking_effort,
            provider_id,
            model_source,
        )
        configured = config_store.get_assistant_config(name)
        return {
            "configured": configured,
            "resolved": _resolved_with_engine_effort(
                name, configured, config_store.get_assistant_defaults(name),
            ),
        }

    if name in {'digital_person', 'digital_person_reflection'}:
        from api.digital_person import runtime
        from services.digital_person_execution import save_execution_config
        default_model = model or await asyncio.to_thread(config_store.get_engine_default_model, effective_engine)
        try:
            saved = await save_execution_config(runtime(), name, {
                'engine': effective_engine, 'provider_id': provider_id,
                'model': default_model, 'fast_model': fast_model or default_model,
                'vision_model': vision_model, 'thinking_effort': thinking_effort,
            }, save)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(status_code=503, detail='Unable to save model configuration. Please retry.') from exc
    else:
        saved = await asyncio.to_thread(save)
    return {
        "saved": True,
        "configured": {
            key: saved["configured"].get(key, "") for key in ASSISTANT_FIELDS
        },
        "resolved": {
            key: saved["resolved"].get(key, "") for key in ASSISTANT_FIELDS
        },
    }
