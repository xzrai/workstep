"""Global system settings stored in ~/.workstep/config.json."""

import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from typing import Literal

from pydantic import BaseModel, Field

from services.config import config_store
from services.model_settings_catalog import ModelSettingsCatalog
from services.project_scope import assert_within_projects_root

router = APIRouter(prefix="/api/system-settings")


def _configured_gateway_mode() -> bool:
    configured = config_store.get('gateway_platform', {})
    return bool(isinstance(configured, dict) and configured.get('enabled', configured.get('authorized', False)))


class SystemSettingsRequest(BaseModel):
    user_name: str | None = Field(default=None, max_length=80)
    open_mode: bool | None = None
    default_project_directory: str | None = Field(default=None, max_length=4096)
    restrict_file_access_root: bool | None = Field(default=None, strict=True)
    message_history_page_size: int | None = Field(default=None, strict=True, ge=1, le=300)
    git_scan_depth: int | None = Field(default=None, strict=True, ge=0, le=9007199254740991)


class ModelSourceRequest(BaseModel):
    provider_id: str | None = Field(default=None, max_length=200)
    engine_id: str | None = Field(default=None, max_length=200)
    model: str = Field(min_length=1, max_length=300)

    def source_key(self) -> tuple[str | None, str | None, str]:
        provider_id = (self.provider_id or "").strip() or None
        engine_id = (self.engine_id or "").strip() or None
        if provider_id and engine_id:
            raise HTTPException(status_code=400, detail="The model cannot belong to both the supplier and the execution engine")
        model = self.model.strip()
        if not model:
            raise HTTPException(status_code=400, detail="Model name cannot be empty")
        return provider_id, engine_id, model


class ModelPriceRequest(ModelSourceRequest):
    model_type: Literal["chat", "reasoning", "embedding", "rerank", "image", "audio"] = "chat"
    supports_multimodal: bool = False
    input_price: float = Field(ge=0)
    output_price: float = Field(ge=0)
    cache_price: float = Field(ge=0)


class ModelNoteRequest(ModelSourceRequest):
    selection_note: str = Field(max_length=240)


class ModelPricingRequest(BaseModel):
    currency: Literal["USD", "CNY"] = "USD"
    usd_to_cny_rate: float = Field(default=7.2, gt=0)
    prices: list[ModelPriceRequest] = Field(default_factory=list)
    notes: list[ModelNoteRequest] | None = None


def _model_pricing_response(pricing: dict) -> dict:
    catalog = ModelSettingsCatalog(config_store, pricing)

    def project_models(models):
        return [{key: model[key] for key in ("id", "label", "description")} for model in models]

    providers = []
    for provider in config_store.get_providers():
        if not provider.get("enabled", True):
            continue
        provider_id = str(provider.get("id") or "")
        providers.append({
            "id": provider_id,
            "name": str(provider.get("name") or provider_id),
            "models": project_models(catalog.provider_models(provider_id, provider)),
        })
    engine_defaults = config_store.get("engine_default_models", {})
    if not isinstance(engine_defaults, dict):
        engine_defaults = {}
    engine_caches = config_store.get_engine_model_caches()
    engines = [
        {"id": engine_id, "models": project_models(
            catalog.engine_models(engine_id, default_model=engine_defaults.get(engine_id)),
        )}
        for engine_id in sorted(set(engine_caches) | set(engine_defaults))
    ]
    standalone_models = sorted({
        value.strip()
        for value in engine_defaults.values()
        if isinstance(value, str) and value.strip()
    }) if isinstance(engine_defaults, dict) else []
    return {
        **pricing,
        "prices": [
            {
                **item,
                "engine_id": item.get("engine_id"),
                "model_type": item.get("model_type", "chat"),
                "supports_multimodal": item.get("supports_multimodal", False) is True,
            }
            for item in pricing.get("prices", [])
            if isinstance(item, dict)
        ],
        "providers": providers,
        "engines": engines,
        "standalone_models": standalone_models,
    }


@router.get("")
async def get_system_settings(request: Request):
    actor = getattr(request.state, 'managed_actor', None)
    gateway = getattr(request.app.state, 'gateway_client', None)
    gateway_mode = bool(gateway and gateway.managed_config)
    from api.workspace_access import host_identity_request
    host_workspace = host_identity_request(request)
    def load() -> dict:
        # Gateway configuration belongs to the host. Native LAN visitors
        # still supply their own browser profile unless they actually log in.
        platform_identity = host_workspace and (gateway_mode or _configured_gateway_mode())
        user = config_store.get('user', {})
        saved_account = user.get('gateway', {}) if isinstance(user, dict) else {}
        if not isinstance(saved_account, dict):
            saved_account = {}
        origin = (getattr(gateway.managed_config, 'gateway_origin', None) if gateway_mode
                  else config_store.get('gateway_platform', {}).get('url'))
        saved_name = saved_account.get('name', '') if saved_account.get('origin') == origin else ''
        return {
            "user_name": (actor.display_name or actor.username) if actor else (saved_name if platform_identity else config_store.get_user_name()),
            "identity_source": 'gateway' if actor or platform_identity else 'local',
            "gateway_username": actor.username if actor else (saved_account.get('username', '') if platform_identity else ''),
            "open_mode": config_store.get_open_mode(),
            "message_history_page_size": config_store.get_message_history_page_size(),
            "git_scan_depth": config_store.get_git_scan_depth(),
            "default_project_directory": config_store.get("default_project_directory", ""),
            "restrict_file_access_root": config_store.get("restrict_file_access_root", True),
            **config_store.get_device_identity(),
        }

    return await asyncio.to_thread(load)


@router.put("")
async def set_system_settings(req: SystemSettingsRequest, request: Request):
    gateway = getattr(request.app.state, 'gateway_client', None)
    if req.user_name is not None and (getattr(request.state, 'managed_actor', None) or (gateway and gateway.managed_config)
                                    or await asyncio.to_thread(_configured_gateway_mode)):
        raise HTTPException(status_code=403, detail='Gateway accounts are managed by the platform and cannot be modified locally')
    directory = req.default_project_directory
    if directory is not None:
        def validate_directory() -> str:
            if not directory.strip():
                return ""
            try:
                path = Path(directory.strip()).expanduser()
                if not path.is_absolute() or not path.is_dir():
                    raise ValueError()
                return str(assert_within_projects_root(path))
            except (ValueError, OSError, RuntimeError):
                raise HTTPException(status_code=400, detail="Please select an existing directory or enter an absolute path (supports ~)")

        directory = await asyncio.to_thread(validate_directory)
    if req.user_name is not None:
        user_name = req.user_name.strip()
        if not user_name:
            raise HTTPException(status_code=400, detail="User name cannot be empty")
        await asyncio.to_thread(config_store.set_user_name, user_name)
    if req.open_mode is not None:
        await asyncio.to_thread(config_store.set_open_mode, req.open_mode)
    if directory is not None:
        await asyncio.to_thread(config_store.set, "default_project_directory", directory)
    if req.restrict_file_access_root is not None:
        await asyncio.to_thread(config_store.set, "restrict_file_access_root", req.restrict_file_access_root)
    if req.message_history_page_size is not None:
        await asyncio.to_thread(config_store.set, "message_history_page_size", req.message_history_page_size)
    if req.git_scan_depth is not None:
        await asyncio.to_thread(config_store.set, "git_scan_depth", req.git_scan_depth)
    return await get_system_settings(request)


@router.get("/model-pricing")
async def get_model_pricing():
    return await get_model_settings()


@router.put("/model-pricing")
async def set_model_pricing(req: ModelPricingRequest):
    return await set_model_settings(req)


@router.get("/model-settings")
async def get_model_settings():
    return await asyncio.to_thread(
        lambda: _model_pricing_response(config_store.get_model_pricing())
    )


@router.put("/model-settings")
async def set_model_settings(req: ModelPricingRequest):
    prices = []
    seen: set[tuple[str | None, str | None, str]] = set()
    for item in req.prices:
        provider_id, engine_id, model = key = item.source_key()
        if key in seen:
            raise HTTPException(status_code=400, detail="The supplier and model combination cannot be duplicated")
        seen.add(key)
        prices.append({
            "provider_id": provider_id,
            "engine_id": engine_id,
            "model": model,
            "model_type": item.model_type,
            "supports_multimodal": item.supports_multimodal,
            "input_price": float(item.input_price),
            "output_price": float(item.output_price),
            "cache_price": float(item.cache_price),
        })
    pricing = {
        "currency": req.currency,
        "usd_to_cny_rate": float(req.usd_to_cny_rate),
        "prices": prices,
    }
    if req.notes is not None:
        notes = []
        seen.clear()
        for item in req.notes:
            provider_id, engine_id, model = key = item.source_key()
            if key in seen:
                raise HTTPException(status_code=400, detail="The model note source cannot be duplicated")
            seen.add(key)
            if note := item.selection_note.strip():
                notes.append({"provider_id": provider_id, "engine_id": engine_id,
                              "model": model, "selection_note": note})
        pricing["notes"] = notes

    def save() -> dict:
        return _model_pricing_response(config_store.set_model_pricing(pricing))

    return await asyncio.to_thread(save)
