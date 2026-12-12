"""Chain-based model orchestration: global chain config and endpoint selection.

The default and named chains share one config (``model_orchestration`` in config.json):
ordered engine groups, each with ordered provider entries. Session and task
config only record the selected source; the endpoint is resolved
per turn from the current chain, never snapshotted into the session.

Selection rules (see plans/model-orchestration.md):
- Walk engine groups in order, then provider entries in order.
- Skip disabled, missing, or incompatible entries.
- Skip entries whose *known* quota is exhausted relative to the entry
  threshold (default 0 = only fully exhausted accounts are skipped).
- Unknown, unsupported, or failed quota queries never block selection
  (fail-open); runtime errors are the real backstop.
"""
from __future__ import annotations

import asyncio
import re
import math
import time
from datetime import datetime
from copy import deepcopy
from threading import Lock
from dataclasses import dataclass, field
from typing import Any

from engines.core.events import NON_REPLAYABLE_EVENT_TYPES
from services.config import config_store

ORCHESTRATION_KEY = "model_orchestration"
ORCHESTRATION_FORMAT_VERSION = 1
ORCHESTRATION_CHAIN_EXHAUSTED = "编排链暂无可用端点，请检查引擎启用状态或额度设置。"
DEFAULT_QUOTA_THRESHOLD = 0
_MAX_ENTRIES = 64
_MAX_PROVIDERS_PER_ENGINE = 64
_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.:@\-]{1,128}$")


class OrchestrationConfigError(ValueError):
    """Invalid orchestration config payload."""


class OrchestrationConflictError(ValueError):
    """Saved revision moved on; the caller must reload before saving."""


@dataclass
class ChainPick:
    engine_id: str
    provider_id: str  # "" means "follow the engine default"
    path: list[dict] = field(default_factory=list)  # skipped entries, in order
    model: str = ""
    plan_model: str = ""
    snapshot: dict | None = None
    reset_at: float = 0
    fast_model: str = ""

    def model_for(self, plan_mode=False):
        return ((self.plan_model if plan_mode else "") or self.model
                or config_store.get_engine_default_model(self.engine_id) or None)

    def metadata(self, previous=None, reason="chain", at=None, prior=None):
        path = list((prior or {}).get("path", []))
        if path and prior:
            path[-1] = {**path[-1], "reason": reason}
        path.extend(row for row in self.path if row["reason"] != "failed")
        path.append({"engine_id": self.engine_id, "provider_id": self.provider_id, "reason": "selected"})
        result = {"authorized": True, "path": path, "revision": (self.snapshot or {}).get("revision", 0)}
        if not prior:
            skipped = next((row for row in path if row["reason"] in {"exhausted", "auth", "rate_limit", "quota"}), None)
            if skipped and (not previous or previous == (skipped["engine_id"], skipped["provider_id"])):
                previous = skipped["engine_id"], skipped["provider_id"]
                reason = "quota" if skipped["reason"] == "exhausted" else skipped["reason"]
        if previous and previous != (self.engine_id, self.provider_id):
            result["switch"] = {
                "from_engine": previous[0], "from_provider": previous[1],
                "to_engine": self.engine_id, "to_provider": self.provider_id,
                "reason": reason, "at": at,
            }
        return result


_config_lock = Lock()
_cooldowns: dict[tuple[str, str], tuple[float, str]] = {}


def clear_account_cooldown(provider_id: str) -> None:
    for endpoint in list(_cooldowns):
        if endpoint[1] == provider_id:
            _cooldowns.pop(endpoint, None)


def new_chat_source() -> str:
    return "orchestration" if (_stored_config() or {}).get("enabled_default") else "fixed"


def record_failure(pick, error):
    text = str(error).lower()
    now = time.time()
    if any(token in text for token in ("401", "unauthorized", "credential", "authentication",
                                      "invalid_api_key", "invalid api key", "token expired")):
        reason, until = "auth", now + 900
    elif any(token in text for token in ("429", "rate limit", "rate_limit", "too many requests")):
        response = getattr(error, "response", None)
        retry = getattr(response, "headers", {}).get("retry-after", "")
        match = re.search(r"retry[-_ ]after[:= ]+([0-9.]+)", text)
        try:
            delay = min(86400, float(retry or (match[1] if match else 60)))
        except ValueError:
            delay = 60
        reason, until = "rate_limit", now + max(1, delay)
    else:
        reason = "quota"
        until = pick.reset_at if pick.reset_at > now else now + 300
    _cooldowns[pick.engine_id, pick.provider_id] = (until, reason)
    return reason


def replay_safe(events):
    return not any(event.get("type") in NON_REPLAYABLE_EVENT_TYPES for event in events)


# ── normalization & persistence ──────────────────────────────────

def _clean_id(value: Any, *, field_name: str) -> str:
    text = str(value or "").strip()
    if not text or re.search(r"\s", text) or not _ID_PATTERN.fullmatch(text):
        raise OrchestrationConfigError(f"Invalid {field_name}: {value!r}")
    return text


CHAIN_PATTERN = r"orchestration(:[A-Za-z0-9_-]{1,64})?"
SOURCE_PATTERN = rf"^(fixed|{CHAIN_PATTERN})$"


def is_chain(source: str | None) -> bool:
    return bool(source and re.fullmatch(CHAIN_PATTERN, source))


def chain_snapshot(config: dict, source: str) -> dict | None:
    snapshot = {key: value for key, value in config.items() if key != "chains"}
    if source != "orchestration":
        selected = next((item for item in config.get("chains", []) if source == "orchestration:" + item["id"]), None)
        if selected is None:
            return None
        snapshot["entries"] = selected["entries"]
        snapshot["source"] = source
    return snapshot


def normalize_config(raw: Any) -> dict:
    """Validate and normalize a client payload; raise on invalid input."""
    if not isinstance(raw, dict):
        raise OrchestrationConfigError("Orchestration config must be an object")
    enabled_default = raw.get("enabled_default", True)
    if not isinstance(enabled_default, bool):
        raise OrchestrationConfigError("enabled_default must be a boolean")
    limits = raw.get("thresholds", {})
    if not isinstance(limits, dict):
        raise OrchestrationConfigError("Invalid thresholds")
    thresholds = {}
    for key in ("window", "credits", "balance"):
        value = limits.get(key, 0)
        if type(value) not in (float, int) or not 0 <= value <= 1e15 or not math.isfinite(value):
            raise OrchestrationConfigError(f"Invalid {key} threshold")
        if key == "window" and (value > 100 or type(value) is not int):
            raise OrchestrationConfigError("Invalid window threshold")
        thresholds[key] = value
    chains = raw.get("chains", [])
    if not isinstance(chains, list):
        raise OrchestrationConfigError("chains must be a list")
    additional = []
    seen_ids = set()
    for item in chains:
        if not isinstance(item, dict):
            raise OrchestrationConfigError("Invalid chain")
        ident, name = item.get("id"), item.get("name")
        if not isinstance(ident, str) or not is_chain("orchestration:" + ident) or ident in seen_ids:
            raise OrchestrationConfigError("Invalid or duplicate chain id")
        if not isinstance(name, str) or not name.strip() or len(name) > 64:
            raise OrchestrationConfigError("Invalid chain name")
        seen_ids.add(ident)
        additional.append({"id": ident, "name": name.strip(), "entries": _normalize_entries(item.get("entries"))})
    return {
        "version": ORCHESTRATION_FORMAT_VERSION,
        "enabled_default": enabled_default,
        "thresholds": thresholds,
        "entries": _normalize_entries(raw.get("entries")),
        "chains": additional,
    }


def _normalize_entries(entries_raw) -> list[dict]:
    if not isinstance(entries_raw, list):
        raise OrchestrationConfigError("entries must be a list")
    if len(entries_raw) > _MAX_ENTRIES:
        raise OrchestrationConfigError("Too many chain entries")
    entries: list[dict] = []
    seen_engines: set[str] = set()
    for item in entries_raw:
        if not isinstance(item, dict):
            raise OrchestrationConfigError("Chain entry must be an object")
        engine_id = _clean_id(item.get("engine_id"), field_name="engine_id")
        if engine_id in seen_engines:
            raise OrchestrationConfigError(f"Duplicate engine in chain: {engine_id}")
        seen_engines.add(engine_id)
        enabled = item.get("enabled", True)
        if not isinstance(enabled, bool):
            raise OrchestrationConfigError("Entry enabled must be a boolean")
        providers_raw = item.get("providers")
        if not isinstance(providers_raw, list):
            raise OrchestrationConfigError("Entry providers must be a list")
        if len(providers_raw) > _MAX_PROVIDERS_PER_ENGINE:
            raise OrchestrationConfigError("Too many providers in one engine group")
        providers: list[dict] = []
        seen_providers: set[str] = set()
        for provider_item in providers_raw:
            if not isinstance(provider_item, dict):
                raise OrchestrationConfigError("Provider entry must be an object")
            # provider_id "" means the engine's own default account.
            provider_id = str(provider_item.get("provider_id") or "").strip()
            if not provider_id:
                if "" in seen_providers:
                    raise OrchestrationConfigError("Duplicate default account")
                seen_providers.add("")
            if provider_id:
                provider_id = _clean_id(provider_id, field_name="provider_id")
                if provider_id in seen_providers:
                    raise OrchestrationConfigError(
                        f"Duplicate provider in engine group: {provider_id}")
                seen_providers.add(provider_id)
            provider_enabled = provider_item.get("enabled", True)
            if not isinstance(provider_enabled, bool):
                raise OrchestrationConfigError("Provider enabled must be a boolean")
            threshold = provider_item.get("quota_threshold", DEFAULT_QUOTA_THRESHOLD)
            if isinstance(threshold, bool) or not isinstance(threshold, int):
                raise OrchestrationConfigError("quota_threshold must be an integer")
            if not 0 <= threshold <= 100:
                raise OrchestrationConfigError("quota_threshold must be within 0-100")
            models = {}
            if "models" in provider_item:
                checked = provider_item["models"]
                if not isinstance(checked, list) or len(checked) > 4096 or any(
                    not isinstance(m, str) or not m.strip() or len(m) > 256 or m != m.strip()
                    or any(ord(c) < 32 for c in m) for m in checked
                ):
                    raise OrchestrationConfigError("Invalid model list")
                models["models"] = list(dict.fromkeys(checked))
            for key in ("model", "plan_model", "fast_model"):
                value = provider_item.get(key, "")
                if not isinstance(value, str) or len(value) > 256 or any(ord(c) < 32 for c in value) or ("models" not in models and any(c.isspace() for c in value.strip())):
                    raise OrchestrationConfigError(f"Invalid {key}")
                if value.strip() and ("models" not in models or value.strip() in models["models"]):
                    models[key] = value.strip()
            providers.append({
                **models,
                "provider_id": provider_id,
                "enabled": provider_enabled,
                "quota_threshold": threshold,
            })
        entry = {"engine_id": engine_id, "enabled": enabled, "providers": providers}
        default = item.get("default_model", "")
        if not isinstance(default, str) or len(default) > 256 or any(ord(c) < 32 for c in default):
            raise OrchestrationConfigError("Invalid default model")
        if default and any(default in p.get("models", []) for p in providers):
            entry["default_model"] = default
        entries.append(entry)
    return entries


def _stored_config() -> dict | None:
    raw = config_store.get(ORCHESTRATION_KEY)
    if not isinstance(raw, dict):
        return None
    try:
        config = normalize_config(raw)
    except OrchestrationConfigError:
        return None
    revision = raw.get("revision")
    config["revision"] = revision if isinstance(revision, int) and not isinstance(revision, bool) else 0
    return config


def seed_config() -> dict:
    """Build a default chain from currently usable engines and providers."""
    from engines.core.provider_accounts import available_auth_methods
    from engines.core.registry import create_engine, list_all_engines

    default_engine = config_store.get_execution_default_engine()
    ordered = [default_engine] if default_engine else []
    ordered.extend(eid for eid in list_all_engines() if eid != default_engine)
    entries: list[dict] = []
    for engine_id in ordered:
        engine = create_engine(engine_id)
        if engine is None or not engine.is_installed():
            continue
        if not config_store.is_engine_enabled(engine_id):
            continue
        if engine_id != "pydantic_ai" and (
            not engine.capabilities.supports_coordinator or not config_store.is_engine_verified(engine_id)
        ):
            continue
        kinds = {method.kind for method in available_auth_methods(engine)}
        providers: list[dict] = []
        seen: set[str] = set()
        selected = (config_store.get_engine_provider(engine_id) or "").strip()
        if selected and selected not in seen:
            provider = config_store.get_provider(selected)
            if provider is not None and provider.get("enabled", True) and engine.supports_provider(provider):
                seen.add(selected)
                providers.append({
                    "provider_id": selected, "enabled": True,
                    "quota_threshold": DEFAULT_QUOTA_THRESHOLD,
                })
        for provider in config_store.get_providers():
            provider_id = str(provider.get("id") or "")
            if (provider.get("auth_kind") in kinds and provider_id
                    and provider_id not in seen and provider.get("enabled", True)):
                seen.add(provider_id)
                providers.append({
                    "provider_id": provider_id, "enabled": True,
                    "quota_threshold": DEFAULT_QUOTA_THRESHOLD,
                })
        if not providers:
            providers.append({"provider_id": "", "enabled": True, "quota_threshold": 0})
        entries.append({"engine_id": engine_id, "enabled": True, "providers": providers})
    config = normalize_config({"enabled_default": False, "entries": entries})
    config["revision"] = 0
    return config


def get_config() -> dict:
    """Return the saved chain, or a seeded default that is not persisted yet."""
    return _stored_config() or seed_config()


def save_config(raw: Any, *, expected_revision: int | None = None) -> dict:
    """Validate and persist the chain; reject stale-revision writes."""
    config = normalize_config(raw)
    with _config_lock:
        return _save_config(config, expected_revision)


def _save_config(config, expected_revision):
    current = _stored_config()
    current_revision = current["revision"] if current else 0
    if expected_revision is not None and expected_revision != current_revision:
        raise OrchestrationConflictError(
            "Orchestration config changed elsewhere; reload and save again")
    config["revision"] = current_revision + 1
    config_store.set(ORCHESTRATION_KEY, config)
    return dict(config)


def provider_options(engine_id: str) -> list[dict]:
    """Providers the chain editor may add to one engine group."""
    from engines.core.provider_accounts import available_auth_methods
    from engines.core.registry import create_engine

    engine = create_engine(engine_id)
    if engine is None:
        return []
    kinds = {method.kind for method in available_auth_methods(engine)}
    options: list[dict] = []
    for provider in config_store.get_providers():
        provider_id = str(provider.get("id") or "")
        if not provider_id:
            continue
        is_account = provider.get("auth_kind") in kinds
        if not is_account and not engine.supports_provider(provider):
            continue
        if not provider.get("enabled", True):
            continue
        options.append({
            "provider_id": provider_id,
            "name": str(provider.get("name") or provider_id),
            "kind": "account" if provider.get("auth_kind") else "api",
        })
    return options


# ── quota evaluation ─────────────────────────────────────────────

def quota_entry_available(quota: Any, threshold: int, limits=None) -> bool:
    """Judge one EngineQuota snapshot (dict) against an entry threshold.

    Returns True when the entry may be used. Missing, unsupported, or
    unparseable data is treated as unknown and never blocks (fail-open).
    """
    if not isinstance(quota, dict):
        return True
    # Window quotas are rate limits: remaining 0 means fully exhausted and
    # is always skipped, even at threshold 0; otherwise skip below threshold.
    windows = [quota.get(key) for key in ("primary", "secondary", "individual_limit")]
    remaining = [w["remaining_percent"] for w in windows if isinstance(w, dict)
                 and type(w.get("remaining_percent")) in (int, float)]
    if remaining:
        return min(remaining) > 0 and min(remaining) >= threshold
    credits = quota.get("credits")
    if isinstance(credits, dict):
        if credits.get("unlimited") is True:
            return True
        if credits.get("has_credits") is False:
            return False
        balance = credits.get("balance")
        if isinstance(balance, (int, float, str)) and not isinstance(balance, bool):
            try:
                amount = float(balance)
            except ValueError:
                return True
            unit = str(credits.get("unit") or "").strip().upper()
            key = "balance" if unit in {"¥", "￥", "$", "€", "£", "CNY", "RMB", "USD", "EUR", "GBP", "元"} else "credits"
            return amount > 0 and amount >= (limits or {}).get(key, 0)
    return True


def _quota_row_available(row: Any, threshold: int, limits=None) -> bool:
    if not isinstance(row, dict):
        return True  # unknown
    if row.get("status") == "unauthenticated":
        return False
    if row.get("status") not in (None, "ok"):
        return True  # unsupported / unavailable: fail-open
    return quota_entry_available(row.get("quota"), threshold, limits)


# ── chain selection ──────────────────────────────────────────────

@dataclass(frozen=True)
class ChainAvailability:
    """Live validity of engines and providers, resolved by the caller."""
    engines: frozenset[str]
    providers: frozenset[str]
    compatible: frozenset[tuple[str, str]] | None = None
    defaults: dict[str, str] = field(default_factory=dict)

    def engine_ok(self, engine_id: str) -> bool:
        return engine_id in self.engines

    def provider_ok(self, provider_id: str) -> bool:
        return not provider_id or provider_id in self.providers


def build_availability(config: dict) -> ChainAvailability:
    """Validate only configured endpoints and pin implicit accounts for this turn."""
    from engines.core.registry import create_engine

    engines, compatible = set(), set()
    providers = {p["id"]: p for p in config_store.get_providers() if p.get("enabled", True)}
    for group in config["entries"]:
        engine_id = group["engine_id"]
        if not group["enabled"] or not config_store.is_engine_enabled(engine_id):
            continue
        engine = create_engine(engine_id)
        if not engine or not engine.is_installed():
            continue
        if engine_id != "pydantic_ai" and (
            not engine.capabilities.supports_coordinator or not config_store.is_engine_verified(engine_id)
        ):
            continue
        engines.add(engine_id)
        seen = set()
        for item in group["providers"]:
            if not item["enabled"]:
                continue
            provider = item["provider_id"]
            if not provider:
                provider = engine.resolve_provider_id("") or ""
                item["provider_id"] = provider
            if provider in seen:
                item["enabled"] = False
                continue
            seen.add(provider)
            if provider in providers and engine.supports_provider(providers[provider]):
                compatible.add((engine_id, provider))
    defaults = {key: config_store.get_engine_default_model(key) for key in engines}
    return ChainAvailability(frozenset(engines), frozenset(providers), frozenset(compatible), defaults)


def _quota_reset(row):
    quota = (row or {}).get("quota") or {}
    windows = [quota.get(key) for key in ("primary", "secondary", "individual_limit")]
    limits = [w for w in windows if isinstance(w, dict) and type(w.get("remaining_percent")) in (int, float)]
    if not limits:
        return 0
    return min(limits, key=lambda w: w["remaining_percent"]).get("resets_at") or 0


def exhausted_message(path):
    labels = {"quota": "额度不足", "exhausted": "额度不足", "auth": "鉴权失败",
              "rate_limit": "限流", "missing": "账号不可用", "unavailable": "引擎不可用"}
    reasons = list(dict.fromkeys(labels[item["reason"]] for item in path if item["reason"] in labels))
    times = [item["retry_at"] for item in path if item.get("retry_at", 0) > time.time()]
    details = "、".join(reasons)
    if times:
        details += datetime.fromtimestamp(min(times)).astimezone().strftime("，最早重试时间 %m-%d %H:%M:%S %Z")
    return f"编排链暂无可用端点（{details}）。" if reasons else ORCHESTRATION_CHAIN_EXHAUSTED


async def resolve_chain_endpoint(
    project_id: str,
    *,
    snapshot: dict | None = None,
    source: str = "orchestration",
    preferred: str = "",
    after: tuple[str, str] | None = None,
) -> ChainPick | None:
    """Use cached quotas where possible, with all synchronous probes off the event loop."""
    from services.provider_quota import account_quota_view
    from services.engine_quota import quota_scope_key

    config = deepcopy(snapshot) if snapshot else chain_snapshot(await asyncio.to_thread(get_config), source)
    if config is None:
        return None
    if not snapshot and preferred:
        config["preferred"] = preferred
    availability = await asyncio.to_thread(build_availability, config)
    rows = []
    # Fetch only the next viable endpoint. Re-evaluate after each cached read.
    seen = set()
    while True:
        path = []
        pick = select_chain(config, rows, availability, after=after, skipped=path)
        if not pick:
            raise ValueError(exhausted_message(path))
        key = (pick.engine_id, pick.provider_id)
        if key in seen:
            return pick
        seen.add(key)
        try:
            view = await account_quota_view(
                quota_scope_key(project_id), project_id, *key, include_accounts=False, refresh=False,
            )
        except (OSError, TimeoutError, ValueError):
            return pick
        rows.extend(view.get("engines") or [])


def select_chain(
    config: dict,
    quota_rows: list[dict],
    availability: ChainAvailability,
    *,
    skipped: list[dict] | None = None,
    preferred: str = "",
    after: tuple[str, str] | None = None,
) -> ChainPick | None:
    """Pick the first usable (engine, provider) endpoint from the chain.

    ``quota_rows`` uses the ``account_quota_view`` shape: entries with
    ``engine_id`` / ``provider_id`` / ``status`` / ``quota``.
    ``after`` is the runtime-failed entry (engine_id, provider_id): when set,
    only entries after it are considered, so a retried turn never walks the
    chain twice and each entry is tried at most once.
    """
    rows_by_endpoint = {
        (str(row.get("engine_id") or ""), str(row.get("provider_id") or "")): row
        for row in quota_rows or [] if isinstance(row, dict)
    }
    spent_path = []
    path = []
    preferred = preferred or config.get("preferred", "")
    limits = config.get("thresholds", {})
    passed_failure = after is None
    for entry in config.get("entries") or []:
        engine_id = str(entry.get("engine_id") or "")
        engine_usable = bool(entry.get("enabled", True)) and availability.engine_ok(engine_id)
        providers = entry.get("providers") or []
        if preferred:
            providers = sorted(providers, key=lambda p: preferred not in p.get("models", []))
        for provider in providers:
            provider_id = str(provider.get("provider_id") or "")
            # Include earlier cooldowns in exhaustion diagnostics, but never
            # reselect an earlier endpoint or duplicate its public history.
            if not passed_failure:
                if (engine_id, provider_id) == after:
                    passed_failure = True
                    path.append({"engine_id": engine_id, "provider_id": provider_id, "reason": "failed"})
                if engine_usable and provider.get("enabled", True) and provider.get("models") != []:
                    until, reason = _cooldowns.get((engine_id, provider_id), (0, ""))
                    if until > time.time():
                        spent_path.append({"reason": reason, "retry_at": until})
                continue
            if not engine_usable:
                path.append({"engine_id": engine_id, "provider_id": provider_id,
                             "reason": "unavailable" if entry.get("enabled", True) else "disabled"})
                continue
            if not provider.get("enabled", True) or provider.get("models") == []:
                path.append({"engine_id": engine_id, "provider_id": provider_id, "reason": "disabled"})
                continue
            if not availability.provider_ok(provider_id) or (provider_id and availability.compatible is not None
                    and (engine_id, provider_id) not in availability.compatible):
                path.append({"engine_id": engine_id, "provider_id": provider_id, "reason": "missing"})
                continue
            until, reason = _cooldowns.get((engine_id, provider_id), (0, ""))
            if until > time.time():
                path.append({"engine_id": engine_id, "provider_id": provider_id, "reason": reason, "retry_at": until})
                continue
            row = rows_by_endpoint.get((engine_id, provider_id))
            threshold = max(limits.get("window", 0), int(provider.get("quota_threshold") or 0))
            if not _quota_row_available(row, threshold, limits):
                path.append({"engine_id": engine_id, "provider_id": provider_id,
                             "reason": "auth" if row.get("status") == "unauthenticated" else "exhausted",
                             "retry_at": _quota_reset(row)})
                continue
            reset = _quota_reset(row)
            checked = provider.get("models")
            model = provider.get("model", "")
            if checked:
                default = availability.defaults.get(engine_id)
                model = next((m for m in (preferred, model, entry.get("default_model"), default) if m in checked), checked[0])
            return ChainPick(
                engine_id, provider_id, path, model=model,
                plan_model="" if preferred else provider.get("plan_model", ""), fast_model=provider.get("fast_model", ""),
                snapshot=config, reset_at=reset if isinstance(reset, (float, int)) else 0,
            )
    if skipped is not None:
        skipped.extend(spent_path)
        skipped.extend(path)
    return None


# ── runtime error classification ─────────────────────────────────

# Errors that mean "this endpoint is spent or unusable right now": degrade
# to the next chain entry. Everything else (context overflow, network,
# cancellation) is not an endpoint problem and must not trigger a switch.
_NON_DEGRADE_PATTERNS = (
    "context_length", "context window", "maximum context", "too many tokens",
    "prompt is too long", "timeout", "timed out", "connection", "network",
    "econnrefused", "econnreset", "dns", "socket", "aborted", "cancelled",
)
_DEGRADE_PATTERNS = (
    "insufficient_quota", "quota_exceeded", "insufficient quota", "quota exceeded", "quota exhausted",
    "rate_limit", "rate limit", "too many requests",
    "insufficient credit", "credit balance", "insufficient balance", "额度不足", "额度耗尽", "积分不足", "余额不足",
    "unauthorized", "invalid_api_key", "invalid api key",
    "authentication", "token expired", "credential",
)


def classify_engine_error(message: Any) -> str:
    """Return ``"degrade"`` when the error justifies the next chain entry."""
    text = str(message or "").lower()
    if not text:
        return "fail"
    if any(pattern in text for pattern in _NON_DEGRADE_PATTERNS):
        return "fail"
    if re.search(r"\b(?:401|429)\b", text) or any(pattern in text for pattern in _DEGRADE_PATTERNS):
        return "degrade"
    return "fail"