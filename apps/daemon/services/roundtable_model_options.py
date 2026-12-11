"""Project-scoped, tested engine/model/provider choices for roundtable members."""

from engines.core.registry import create_engine, get_available_engines
from services.config import config_store
from services.model_settings_catalog import ModelSettingsCatalog


def list_options(project):
    """Offer eligible conversation models with a saved note for that exact source."""
    result = []
    pricing = config_store.get_model_pricing()
    if not pricing.get("notes"):
        return result
    providers = config_store.get_providers()
    settings = ModelSettingsCatalog(config_store, pricing)
    for engine in get_available_engines():
        engine_id = engine["id"]
        if not engine.get("installed") or not engine.get("configured") or not config_store.is_engine_enabled(engine_id):
            continue
        if engine.get("supports_coordinator") is False and engine_id not in {"tau", "pydantic_ai"}:
            continue
        try:
            adapter = create_engine(engine_id)
            if adapter is None or not config_store.is_engine_verified(engine_id):
                continue
            resolver = getattr(adapter, "resolve_provider_catalog", None)
        except (ValueError, OSError, TypeError, KeyError):
            continue
        seen = set()
        for requested in ["", *(provider["id"] for provider in providers if provider.get("enabled", True))]:
            try:
                catalog = resolver(provider_id=requested) if callable(resolver) else None
                if requested and (not catalog or catalog[0] != requested):
                    continue
                provider_id = catalog[0] if catalog else ""
                if provider_id in seen:
                    continue
                seen.add(provider_id)
                provider_name = ""
                if provider_id:
                    provider = config_store.get_provider(provider_id)
                    if not provider or not provider.get("enabled", True):
                        continue
                    tested = (config_store.managed_provider_test_success(provider) is True
                              if provider.get("managed") else bool(provider.get("verified")))
                    if not tested:
                        continue
                    models = settings.provider_models(provider_id, provider, protocol=catalog[1])
                    provider_name = str(provider.get("name") or "")[:80]
                else:
                    models = settings.engine_models(engine_id)
                for model in models:
                    if not settings.has_note(model["id"], provider_id=provider_id or None,
                                             engine_id=None if provider_id else engine_id):
                        continue
                    result.append({
                        "engine": engine_id, "model": model["id"], "provider_id": provider_id,
                        "provider_name": provider_name, "label": model["label"][:100],
                        "description": model["description"][:240],
                        "reasoning_efforts": (model.get("supported_reasoning_efforts") or [])[:8],
                    })
            except (ValueError, OSError, TypeError, KeyError):
                continue
    return result
