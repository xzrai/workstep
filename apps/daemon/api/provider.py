"""Provider settings API — manage global LLM API providers."""

import asyncio
import time
import uuid
from dataclasses import asdict

from api.project_scope import require_catalog_project

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from engines.core.registry import list_all_engines, refresh_registry
from engines.core.provider_accounts import available_auth_methods
from services import providers as provider_service
from services.config import config_store, default_provider_protocol
from services.engine_login import login_manager
from services.engine_quota import unified_quota_service
from services.project import project_manager

router = APIRouter(prefix="/api/provider")


async def _reject_managed_mutation(request: Request, provider_id: str = "") -> None:
    """Require host access and keep Gateway-distributed providers read-only."""
    require_catalog_project("")
    if provider_id and getattr(config_store, 'managed_gateway_id', None):
        managed = await asyncio.to_thread(lambda: any(
            item.get("id") == provider_id and item.get("managed")
            for item in config_store.get_providers(include_unmanaged=True)))
        if managed:
            raise HTTPException(status_code=403, detail="This supplier is distributed by Gateway. Please modify it in the gateway:")


class ProviderSaveRequest(BaseModel):
    id: str = Field(default="", max_length=64)
    name: str = Field(default="", max_length=100)
    type: str = Field(default="custom", max_length=32)
    auth_kind: str = Field(default="", max_length=64)
    protocols: list[str] = Field(default_factory=list, max_length=8)
    protocol: str = Field(default="", max_length=64)
    base_url: str = Field(default="", max_length=2048)
    protocol_base_urls: dict[str, str] = Field(default_factory=dict)
    api_key: str = Field(default="", max_length=4096)
    enabled: bool = True
    clear: dict[str, bool] = Field(default_factory=dict)
    confirmed: dict[str, bool] = Field(default_factory=dict)


class ProviderEnabledRequest(BaseModel):
    enabled: bool


class ProviderTestRequest(BaseModel):
    timeout_seconds: float = Field(default=30, ge=3, le=120)
    protocol: str = Field(default="", max_length=64)


class ProviderImportRequest(BaseModel):
    provider_ids: list[str] = Field(default_factory=list, max_length=64)


class ProviderModelsSelectRequest(BaseModel):
    protocol: str = Field(default="", max_length=64)
    models: list[dict] = Field(default_factory=list, max_length=1000)


def _public_provider(provider: dict) -> dict:
    """Mask secrets before sending provider records to the frontend."""
    entry = config_store.get_provider_models(provider.get("id", ""))
    saved_models = entry.get("models") if isinstance(entry, dict) else None
    if provider.get("auth_kind"):
        return {
            "id": provider["id"], "name": provider["name"], "type": provider["type"],
            "auth_kind": provider["auth_kind"], "auth_credential": provider.get("auth_credential"),
            "protocols": [], "protocol": "",
            "base_url": "", "protocol_base_urls": {}, "api_key": "",
            "has_key": bool(provider.get("api_key")), "enabled": provider.get("enabled", True),
            "managed": False, "verified": False, "created_at": provider.get("created_at", ""),
            "model_count": 0, "models_fetched_at": None,
        }
    default_protocol = default_provider_protocol(
        str(provider.get("type") or "custom")
    )
    protocols = provider.get("protocols")
    if not isinstance(protocols, list) or not protocols:
        protocols = [
            provider.get("protocol") or default_protocol
        ]
    protocol_base_urls = {
        protocol: provider_service.provider_basic_url(provider, protocol)
        for protocol in protocols
    }
    managed = bool(provider.get("managed"))
    test_success = config_store.managed_provider_test_success(provider) if managed else None
    return {
        "id": provider.get("id", ""),
        "name": provider.get("name", ""),
        "type": provider.get("type", "custom"),
        "protocols": protocols,
        "protocol": protocols[0],
        "base_url": protocol_base_urls.get(protocols[0], ""),
        "protocol_base_urls": protocol_base_urls,
        "api_key": "",
        "has_key": bool(provider.get("api_key")),
        "enabled": bool(provider.get("enabled", True)),
        "managed": managed,
        "verified": test_success is True if managed else bool(provider.get("verified", False)),
        **({"test_success": test_success} if managed else {}),
        "created_at": provider.get("created_at", ""),
        "model_count": len(saved_models) if isinstance(saved_models, list) else 0,
        "models_fetched_at": (
            entry.get("fetched_at") if isinstance(entry, dict) else None
        ),
    }


def _public_candidate(candidate: dict) -> dict:
    """Mask secrets when returning cc-switch import candidates."""
    public = dict(candidate)
    public.pop("api_key", None)
    return public


def _provider_name_exists(name: str) -> bool:
    return any(
        str(item.get("name")) == name
        for item in config_store.get_providers()
    )


def _prefill_claude_model_maps(candidate: dict) -> None:
    """用首个 Claude 导入候选预填空白的引擎级档位映射。"""
    if candidate.get("source_type") not in {"claude", "claude-desktop"}:
        return
    model_map = candidate.get("model_map")
    if not isinstance(model_map, dict) or not model_map:
        return
    if not config_store.get_claude_code_config().get("model_map"):
        config_store.set_claude_code_model_map(model_map)
    sdk = config_store.get_claude_agent_sdk_config()
    if not sdk.get("model_map"):
        config_store.set_claude_agent_sdk_config(
            max_turns=str(sdk.get("max_turns") or ""),
            permission_mode=sdk.get("permission_mode") or None,
            fallback_model=str(sdk.get("fallback_model") or ""),
            model_map=model_map,
        )


def _require_provider(provider_id: str) -> dict:
    provider = config_store.get_provider(provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="Provider not found")
    return provider


def _account_types():
    catalog = {}
    for engine_id, engine in list_all_engines().items():
        methods = available_auth_methods(engine)
        if not methods or not engine.is_installed():
            continue
        for method in methods:
            item = catalog.setdefault(method.kind, {
                "id": method.kind, "label": method.label, "auth_credential": method.credential,
                "default_protocols": [], "default_protocol": "", "default_base_url": "",
                "auth": method.credential, "help": "", "supports_balance": False,
                "engine_ids": [], "quota_engine_id": None,
            })
            item["engine_ids"].append(engine_id)
            if method.quota and not item["quota_engine_id"]:
                item["quota_engine_id"] = engine_id
    return catalog


def _save_account(req, current, kind):
    name = req.name.strip()
    if not name:
        raise ValueError("Provider name is required")
    if current and current.get("auth_kind") != kind:
        raise ValueError("Provider authentication type cannot be changed")
    auth = _account_types().get(kind)
    if not current and auth is None:
        raise ValueError("No installed engine supports this authentication type")
    key = req.api_key.strip() or (current or {}).get("api_key", "")
    if req.clear.get("api_key") or (auth and auth["auth_credential"] == "login"):
        key = ""
    provider = {
        "id": req.id or f"prov_{uuid.uuid4().hex[:12]}",
        "name": name, "type": kind, "auth_kind": kind, "api_key": key,
        "auth_credential": auth["auth_credential"] if auth else current.get("auth_credential"),
        "enabled": req.enabled,
        "created_at": (current or {}).get("created_at") or time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    config_store.save_provider(provider)
    if current and current.get("api_key") != key:
        for engine_id in list_all_engines():
            config_store.clear_engine_models(f"{engine_id}:{provider['id']}")
    refresh_registry()
    return _public_provider(provider)


@router.get("/list")
async def list_providers(project_id: str = ""):
    """Return all providers (masked) plus built-in type presets."""
    scoped = require_catalog_project(project_id)
    def load() -> dict:
        providers = [_public_provider(item) for item in config_store.get_providers()]
        if scoped:
            providers = [{**item, "base_url": "", "protocol_base_urls": {},
                          "api_key": "", "has_key": False} for item in providers]
        return {
            "providers": providers,
            "types": provider_service.list_provider_types() + (list(_account_types().values()) if not scoped else []),
        }

    return await asyncio.to_thread(load)


@router.post("/{provider_id}/enabled")
def set_managed_provider_enabled(provider_id: str, req: ProviderEnabledRequest):
    require_catalog_project("")
    if not config_store.set_managed_provider_enabled(provider_id, req.enabled):
        raise HTTPException(status_code=404, detail="Managed provider not found")
    refresh_registry()
    return {"enabled": req.enabled}


@router.post("")
async def save_provider(req: ProviderSaveRequest, request: Request):
    """Create or update a provider; API keys keep engine-style masking."""
    await _reject_managed_mutation(request, req.id)
    current = await asyncio.to_thread(config_store.get_provider, req.id) if req.id else None
    kind = req.auth_kind or (current or {}).get("auth_kind")
    if kind:
        try:
            if req.id and current is None:
                raise ValueError("Provider not found")
            provider = await asyncio.to_thread(_save_account, req, current, kind)
            if not provider["enabled"]:
                await login_manager.remove_provider(provider["id"])
            unified_quota_service.invalidate_account(provider["id"])
            return {"saved": True, "message": "供应商已保存", "provider": provider}
        except ValueError as exc:
            return {"saved": False, "message": str(exc), "provider": None}
    name = str(req.name or "").strip()
    type_id = str(req.type or "").strip().lower()
    base_url = provider_service.normalize_provider_base_url(req.base_url)
    fields_set = req.model_fields_set
    if "protocols" in fields_set:
        raw_protocols = list(req.protocols)
    elif str(req.protocol or "").strip():
        raw_protocols = [req.protocol]
    else:
        raw_protocols = provider_service.default_provider_protocols(type_id)
    protocols: list[str] = []
    for value in raw_protocols:
        normalized = provider_service.canonical_provider_protocol(value)
        if normalized not in protocols:
            protocols.append(normalized)

    raw_url_map = {
        provider_service.canonical_provider_protocol(key): value
        for key, value in req.protocol_base_urls.items()
    }
    if "protocol_base_urls" in fields_set:
        protocol_base_urls = {
            protocol: provider_service.normalize_provider_base_url(
                raw_url_map.get(protocol, "")
            )
            for protocol in protocols
        }
    else:
        protocol_base_urls = {
            protocol: base_url
            for protocol in protocols
        }

    error = provider_service.validate_provider_values(
        name=name,
        type_id=type_id,
        base_url=base_url,
        protocols=protocols,
        protocol_base_urls=protocol_base_urls,
    )
    if error:
        return {"saved": False, "message": error, "provider": None}

    provider_id = str(req.id or "").strip()
    current = (
        await asyncio.to_thread(config_store.get_provider, provider_id)
        if provider_id
        else None
    )
    if provider_id and current is not None:
        pass
    elif provider_id:
        return {"saved": False, "message": "Provider not found", "provider": None}
    else:
        current = {}
        provider_id = f"prov_{uuid.uuid4().hex[:12]}"

    clear = req.clear or {}
    api_key: str | None = None
    if clear.get("api_key"):
        api_key = ""
    elif str(req.api_key or "").strip():
        api_key = str(req.api_key).strip()
    elif current.get("api_key"):
        api_key = current["api_key"]

    current_protocols = provider_service.normalize_provider_protocols(
        current.get("protocols") or current.get("protocol"),
        str(current.get("type") or type_id),
    ) if current else []
    current_base_urls = {
        protocol: provider_service.provider_basic_url(current, protocol)
        for protocol in current_protocols
    } if current else {}
    connection_unchanged = bool(current) and (
        current_protocols == protocols
        and current_base_urls == protocol_base_urls
        and str(current.get("api_key") or "") == str(api_key or "")
    )

    provider = {
        "id": provider_id,
        "name": name,
        "type": type_id,
        "protocols": protocols,
        "protocol": protocols[0],
        "base_url": protocol_base_urls[protocols[0]],
        "protocol_base_urls": protocol_base_urls,
        "api_key": api_key or "",
        "enabled": bool(req.enabled),
        "verified": (
            bool(current.get("verified", False)) if connection_unchanged else False
        ),
        "verified_protocols": (
            list(current.get("verified_protocols") or [])
            if connection_unchanged
            else []
        ),
        "created_at": current.get("created_at") or time.strftime(
            "%Y-%m-%dT%H:%M:%S"
        ),
    }
    def save() -> dict:
        config_store.save_provider(provider)
        config_store.set_engine_verified(f"provider:{provider_id}", False)
        refresh_registry()
        return _public_provider(provider)

    public_provider = await asyncio.to_thread(save)
    return {
        "saved": True,
        "message": "供应商已保存",
        "provider": public_provider,
    }


@router.get("/import/sources")
async def import_sources(request: Request):
    """Discover third-party sources that can feed providers into WorkStep."""
    await _reject_managed_mutation(request)
    candidates = await asyncio.to_thread(lambda: [
        candidate
        for candidate in provider_service.scan_cc_switch_providers()
        if candidate.get("base_url")
    ])
    existing_names = await asyncio.to_thread(
        lambda: {str(item.get("name")) for item in config_store.get_providers()}
    )
    sources = []
    if candidates:
        sources.append({
            "id": "cc-switch",
            "name": "cc-switch",
            "provider_count": len(candidates),
            "description": f"发现 {len(candidates)} 个 CC Switch 供应商配置",
            "providers": [
                {
                    **_public_candidate(candidate),
                    "already_exists": candidate["name"] in existing_names,
                }
                for candidate in candidates
            ],
        })
    return {"sources": sources}


@router.post("/import/cc-switch")
async def import_cc_switch(req: ProviderImportRequest, request: Request):
    """Import selected CC Switch provider configurations into WorkStep."""
    await _reject_managed_mutation(request)
    candidates, existing_names = await asyncio.to_thread(
        lambda: (
            {
                item["id"]: item
                for item in provider_service.scan_cc_switch_providers()
            },
            {str(item.get("name")) for item in config_store.get_providers()},
        )
    )
    imported: list[dict] = []
    skipped: list[dict] = []
    errors: list[dict] = []
    for provider_id in req.provider_ids:
        candidate = candidates.get(provider_id)
        if candidate is None:
            errors.append({
                "id": provider_id,
                "name": "",
                "message": "Provider not found",
            })
            continue
        name = candidate["name"]
        if candidate.get("error"):
            errors.append({
                "id": provider_id,
                "name": name,
                "message": candidate["error"],
            })
            continue
        if name in existing_names:
            skipped.append({
                "id": provider_id,
                "name": name,
                "message": "已存在同名供应商",
            })
            continue
        candidate_protocols = candidate.get("protocols") or [candidate["protocol"]]
        provider = {
            "id": f"prov_{uuid.uuid4().hex[:12]}",
            "name": name,
            "type": candidate["type"],
            "protocols": candidate_protocols,
            "protocol": candidate["protocol"],
            "base_url": provider_service.normalize_provider_base_url(
                candidate["base_url"]
            ),
            "protocol_base_urls": {
                protocol: provider_service.normalize_provider_base_url(
                    candidate["base_url"]
                )
                for protocol in candidate_protocols
            },
            "api_key": candidate["api_key"] or "",
            "enabled": True,
            "verified": False,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        public_provider = await asyncio.to_thread(
            lambda: (
                config_store.save_provider(provider),
                _prefill_claude_model_maps(candidate),
                _public_provider(provider),
            )[2]
        )
        existing_names.add(name)
        imported.append(public_provider)
    if imported:
        await asyncio.to_thread(refresh_registry)
    return {
        "source": "cc-switch",
        "imported": imported,
        "skipped": skipped,
        "errors": errors,
    }


@router.delete("/{provider_id}")
async def delete_provider(provider_id: str, request: Request):
    """Delete local providers; enabled entries must first be free of references."""
    await _reject_managed_mutation(request, provider_id)
    provider = await asyncio.to_thread(config_store.get_provider, provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="Provider not found")
    if provider.get("enabled", True):
        if await asyncio.to_thread(config_store.is_provider_in_use, provider_id):
            raise HTTPException(
                status_code=400,
                detail="This supplier is currently in use by the engine or assistant. Please switch to another supplier first.",
            )
        references = await asyncio.to_thread(
            project_manager.provider_references, provider_id
        )
        if references:
            preview = ", ".join(
                f"{item['project_name']}: {item['location']}" for item in references[:3]
            )
            if len(references) > 3:
                preview += ", and more"
            raise HTTPException(
                status_code=400,
                detail=(
                    f"This provider is still used by {len(references)} workflows or tasks. Switch providers first: {preview}"
                ),
            )
    def delete() -> None:
        config_store.delete_provider(provider_id)
        config_store.clear_provider_models(provider_id)
        config_store.set_engine_verified(f"provider:{provider_id}", False)
        refresh_registry()

    await asyncio.to_thread(delete)
    if provider.get("auth_kind"):
        await login_manager.remove_provider(provider_id)
        unified_quota_service.invalidate_account(provider_id)
    return {"deleted": True}


@router.post("/{provider_id}/test")
async def test_provider(provider_id: str, req: ProviderTestRequest, request: Request):
    """Probe connectivity by fetching the provider's model list."""
    require_catalog_project("")
    provider = await asyncio.to_thread(_require_provider, provider_id)
    if provider.get("auth_kind"):
        raise HTTPException(400, "Use the engine account to check this provider")
    try:
        selected_protocol = provider_service.select_provider_protocol(
            provider, req.protocol or None
        )
    except ValueError as exc:
        return {
            "provider_id": provider_id,
            "success": False,
            "message": str(exc),
            "duration_ms": 0,
        }
    result = await provider_service.test_connection(
        provider,
        timeout_seconds=req.timeout_seconds,
        protocol=selected_protocol,
    )
    def save_result() -> None:
        verified_protocols = {
            str(value)
            for value in provider.get("verified_protocols", [])
        }
        if result.success:
            verified_protocols.add(selected_protocol)
        else:
            verified_protocols.discard(selected_protocol)
        declared = set(provider_service.normalize_provider_protocols(
            provider.get("protocols") or provider.get("protocol"),
            str(provider.get("type") or "custom"),
        ))
        config_store.save_provider({
            **provider,
            "verified_protocols": sorted(verified_protocols),
            "verified": declared.issubset(verified_protocols),
        })
        refresh_registry()

    response = {"provider_id": provider_id, **asdict(result)}
    if provider.get("managed"):
        response["test_success"] = await asyncio.to_thread(
            config_store.save_managed_provider_test, provider, selected_protocol, result.success
        )
    else:
        await asyncio.to_thread(save_result)
    return response


@router.get("/{provider_id}/models/preview")
async def provider_models_preview(provider_id: str, request: Request, protocol: str = ""):
    """Fetch the remote model list without persisting (selection dialog preview)."""
    await _reject_managed_mutation(request, provider_id)
    provider = await asyncio.to_thread(_require_provider, provider_id)
    try:
        selected_protocol = provider_service.select_provider_protocol(
            provider, protocol or None
        )
    except ValueError as exc:
        return {"provider_id": provider_id, "models": [], "error": str(exc)}
    try:
        models = await asyncio.wait_for(
            provider_service.fetch_models(provider, protocol=selected_protocol),
            timeout=15,
        )
        error = None
    except asyncio.TimeoutError:
        models = []
        error = "Model list request timed out"
    except Exception as exc:
        models = []
        error = str(exc) or "Failed to load the model list"
    return {
        "provider_id": provider_id,
        "models": [model.to_dict() for model in models],
        "error": error,
    }


@router.post("/{provider_id}/models/selection")
async def provider_models_selection(
    provider_id: str, body: ProviderModelsSelectRequest, request: Request
):
    """Persist the user-selected subset of models (checked in the dialog)."""
    await _reject_managed_mutation(request, provider_id)
    provider = await asyncio.to_thread(_require_provider, provider_id)
    try:
        selected_protocol = provider_service.select_provider_protocol(
            provider, body.protocol or None
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    cleaned: list[dict] = []
    seen: set[str] = set()
    for item in body.models:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or "").strip()
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        cleaned.append({
            "id": model_id,
            "label": str(item.get("label") or model_id),
            "description": item.get("description"),
        })
    if len(cleaned) > 1000:
        raise HTTPException(status_code=400, detail="The number of models exceeds the limit")
    from datetime import datetime, timezone

    await asyncio.to_thread(
        config_store.set_provider_models,
        provider_id,
        cleaned,
        datetime.now(timezone.utc).isoformat(timespec="seconds"),
        selected_protocol,
    )
    return {"provider_id": provider_id, "count": len(cleaned)}


@router.get("/{provider_id}/models")
async def provider_models(
    provider_id: str, request: Request, refresh: bool = False, protocol: str = ""
):
    """Return the provider's selectable models.

    Defaults to the locally saved copy; ``refresh=1`` re-fetches from the
    provider address and saves the result. ``protocol`` 指定按哪种线协议
    解析地址（缺省取供应商默认协议）。
    """
    provider = await asyncio.to_thread(_require_provider, provider_id)
    if refresh:
        await _reject_managed_mutation(request, provider_id)
    try:
        selected_protocol = provider_service.select_provider_protocol(
            provider, protocol or None
        )
    except ValueError as exc:
        return {
            "provider_id": provider_id,
            "models": [],
            "fetched_at": None,
            "error": str(exc),
        }
    entry = await asyncio.to_thread(
        config_store.get_provider_models, provider_id, selected_protocol
    )
    if not refresh:
        return {
            "provider_id": provider_id,
            "models": (
                [
                    model.to_dict()
                    for model in await asyncio.to_thread(
                        provider_service.saved_models,
                        provider_id,
                        selected_protocol,
                    )
                ]
                if entry
                else []
            ),
            "fetched_at": entry.get("fetched_at") if entry else None,
            "error": None,
        }
    try:
        models = await asyncio.wait_for(
            provider_service.fetch_and_save_models(
                provider, protocol=selected_protocol
            ),
            timeout=15,
        )
        error = None
    except asyncio.TimeoutError:
        models = []
        error = "Model list request timed out"
    except Exception as exc:
        models = []
        error = str(exc) or "Failed to load the model list"
    return {
        "provider_id": provider_id,
        "models": [model.to_dict() for model in models],
        "fetched_at": (
            await asyncio.to_thread(
                config_store.get_provider_models,
                provider_id,
                selected_protocol,
            )
        ).get("fetched_at"),
        "error": error,
    }


@router.get("/{provider_id}/balance")
async def provider_balance(provider_id: str):
    """Query provider quota/balance (placeholder — phase 2)."""
    await asyncio.to_thread(_require_provider, provider_id)
    return {
        "provider_id": provider_id,
        "supported": False,
        "balance": None,
        "message": "额度查询将在后续版本支持",
    }


@router.post("/{provider_id}/reveal")
async def reveal_provider_key(provider_id: str, request: Request):
    """Return the stored API key after an explicit reveal action."""
    await _reject_managed_mutation(request, provider_id)
    provider = await asyncio.to_thread(_require_provider, provider_id)
    return JSONResponse(
        {"key": "api_key", "value": provider.get("api_key") or None},
        headers={"Cache-Control": "no-store"},
    )
