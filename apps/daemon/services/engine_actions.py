"""Engine actions shared by local API and managed device commands."""

import asyncio
from dataclasses import asdict
from hashlib import sha256
import json
from tempfile import TemporaryDirectory
from threading import Lock
from weakref import WeakKeyDictionary

from engines.core.registry import create_engine, refresh_registry
from services.config import config_store


_draft_verifications: WeakKeyDictionary = WeakKeyDictionary()
_verification_lock = Lock()


def _connection_fingerprint(engine_id, engine, store, fields, *, values=None, clear_keys=(), model=None):
    connection_fields = [field for field in fields if field.affects_connection]
    connection_keys = {field.key for field in connection_fields}
    effective = {
        key: value
        for key, value in engine.get_full_config_values().items()
        if key in connection_keys
    }
    for field in connection_fields:
        if field.sensitive or field.type == "password":
            effective[field.key] = engine.reveal_config_value(field.key) or ""
    effective.update({
        key: value for key, value in (values or {}).items()
        if key in connection_keys and value is not None and value != ""
    })
    effective.update(dict.fromkeys(
        (key for key in clear_keys if key in connection_keys),
        "",
    ))
    for field in connection_fields:
        value = effective.get(field.key)
        if field.type == "number" and value is not None and value != "":
            try:
                effective[field.key] = float(value)
            except (TypeError, ValueError):
                pass
        elif field.type == "checkbox":
            effective[field.key] = str(value).lower() in {"true", "1", "on"}
    provider_id = effective.get("provider_id")
    snapshot = [
        effective,
        store.get_provider(provider_id) if provider_id else None,
        store.get_engine_default_model(engine_id) if model is None else model.strip(),
        store.get_engine_binary_path(engine_id),
    ]
    return sha256(json.dumps(snapshot, sort_keys=True, default=str).encode()).digest()


def apply_draft_verification(engine_id, engine, store) -> bool:
    """Verify a saved configuration only if it matches a successful draft probe."""
    with _verification_lock:
        expected = _draft_verifications.get(store, {}).get(engine_id)
    if expected is None:
        return False
    actual = _connection_fingerprint(engine_id, engine, store, engine.full_config_schema())
    if actual != expected:
        return False
    with _verification_lock:
        drafts = _draft_verifications.get(store, {})
        if drafts.get(engine_id) != expected:
            return False
        drafts.pop(engine_id)
    store.set_engine_verified(engine_id, True)
    return True


async def probe_engine(engine_id: str, *, timeout_seconds: float = 300,
                       model: str | None = None, values: dict | None = None,
                       clear: dict[str, bool] | None = None,
                       store=None) -> dict:
    store = store or config_store
    engine = await asyncio.to_thread(lambda: (refresh_registry(), create_engine(engine_id))[1])
    if engine is None:
        await asyncio.to_thread(store.set_engine_verified, engine_id, False)
        return {"engine_id": engine_id, "success": False,
                "message": "Engine not installed or currently unavailable", "duration_ms": 0,
                "_unavailable": True}
    kwargs = {"timeout_seconds": timeout_seconds}
    if model is not None:
        kwargs["model"] = model.strip()
        engine.use_native_test_model = not kwargs["model"]
    overrides = dict(values or {})
    if "provider_id" in overrides:
        overrides["provider_id"] = str(overrides["provider_id"] or "").strip()
    clear_keys = {key for key, enabled in (clear or {}).items() if enabled}
    fields = await asyncio.to_thread(engine.full_config_schema)
    for field in fields:
        if (overrides.get(field.key) == ""
                and not field.sensitive and field.type != "password"):
            clear_keys.add(field.key)
    pinned_provider = "" if "provider_id" in clear_keys else overrides.get("provider_id")

    tested = await asyncio.to_thread(
        _connection_fingerprint, engine_id, engine, store, fields,
        values=overrides, clear_keys=clear_keys, model=model,
    )
    if clear_keys:
        overrides["__workstep_clear_keys__"] = sorted(clear_keys)
    if overrides:
        kwargs["config_overrides"] = overrides
    workspace = await asyncio.to_thread(TemporaryDirectory, prefix="workstep-engine-test-")
    try:
        if pinned_provider is not None:
            engine.pin_provider_id(pinned_provider)
        result = await engine.test_connection(cwd=workspace.name, **kwargs)
    finally:
        if pinned_provider is not None:
            engine.pin_provider_id(None)
        await asyncio.to_thread(workspace.cleanup)

    def mark_verified():
        saved = _connection_fingerprint(engine_id, engine, store, fields)
        with _verification_lock:
            drafts = _draft_verifications.setdefault(store, {})
            if result.success and tested != saved:
                drafts[engine_id] = tested
            elif drafts.get(engine_id) == tested:
                drafts.pop(engine_id, None)
        if tested == saved:
            store.set_engine_verified(engine_id, result.success)

    await asyncio.to_thread(mark_verified)
    return {"engine_id": engine_id, **asdict(result)}
