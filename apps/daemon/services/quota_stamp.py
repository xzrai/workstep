"""Stamp the account quota that was current when a message finished.

Collection is owned by ``services.quota_collector``; this module only *reads* the
warm in-memory cache. A cold cache yields None and the caller writes nothing —
finishing a message must never trigger an upstream quota query, and must never
block on one.

Engine and provider config are never touched here: the collector publishes the
resolved account identities as it walks them, so :func:`capture_snapshot` stays a
pair of dictionary lookups.
"""
from decimal import Decimal, InvalidOperation
import json
import logging

from services.engine_quota import account_cache_key, unified_quota_service

logger = logging.getLogger(__name__)

# Percent windows, credit balances and individual limits are three different
# units. They are kept apart so nothing downstream ever adds them together.
WINDOW_PREFIX = "w:"
CREDIT_PREFIX = "c:"
LIMIT_PREFIX = "i:"

# (engine_id, provider_id) -> ('account', auth_kind, provider_id), published by
# the collector. Absent means "no quota source for this account".
_targets: dict[tuple[str, str], tuple] = {}


def remember_target(engine_id: str, provider_id: str, identity: tuple) -> None:
    """Record one resolved account target. Collector-owned."""
    if engine_id and provider_id and identity:
        _targets[(engine_id, provider_id)] = identity


def forget_targets(missing: set[tuple[str, str]] | None = None) -> None:
    """Drop accounts that disappeared from config, or all of them when None."""
    if missing is None:
        _targets.clear()
    else:
        for key in missing:
            _targets.pop(key, None)


def known_targets() -> dict[tuple[str, str], tuple]:
    return dict(_targets)


def _number(value) -> float | None:
    """Parse the string-valued money/limit fields engines report."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(Decimal(str(value).strip()))
    except (InvalidOperation, ValueError, ArithmeticError):
        return None


def usage_channels(quota: dict) -> dict[str, float]:
    """Project one EngineQuota onto ``{channel_key: remaining}``.

    Each window key carries ``resets_at``, so a window reset simply opens a new
    channel and the previous one keeps its accumulated total — consumption never
    needs an explicit reset detector.
    """
    channels: dict[str, float] = {}
    groups = quota.get("groups") or [
        {"name": "", "windows": [w for w in (quota.get("primary"), quota.get("secondary")) if w]},
    ]
    for group in groups:
        for window in group.get("windows") or []:
            remaining = _number(window.get("remaining_percent"))
            if remaining is None:
                continue
            identity = (window.get("kind") or window.get("label")
                        or window.get("window_duration_mins") or "")
            key = f"{WINDOW_PREFIX}{group.get('name') or ''}:{identity}:{window.get('resets_at') or ''}"
            channels[key] = remaining
    credits = quota.get("credits") or {}
    if not credits.get("unlimited"):
        balance = _number(credits.get("balance"))
        if balance is not None:
            channels[f"{CREDIT_PREFIX}{credits.get('unit') or ''}"] = balance
    limit = quota.get("individual_limit") or {}
    used, cap = _number(limit.get("used")), _number(limit.get("limit"))
    if used is not None and cap is not None:
        channels[f"{LIMIT_PREFIX}{limit.get('limit')}"] = cap - used
    return channels


def compact_payload(quota: dict) -> dict | None:
    """Shrink an EngineQuota to the scalars aggregation needs (~120 B, not ~500 B)."""
    channels = usage_channels(quota)
    return {"channels": channels} if channels else None


def capture_snapshot(engine_id: str, provider_id: str) -> dict | None:
    """Return the cached quota payload for one account, or None.

    Pure in-memory dictionary lookups. Never awaits, never collects, never queries
    a database, never constructs an engine — safe to call inline while finishing a
    message. None means "write nothing".
    """
    identity = _targets.get((engine_id, provider_id))
    if identity is None:
        return None
    # The key already pins one account, so the provider is not repeated on the
    # cached entry — ``query_quota`` never emits it and only the view layer adds
    # it to its response. Matching on it here would never fire.
    try:
        snapshot = unified_quota_service.peek(account_cache_key(identity))
    except RuntimeError:
        # The cache is bound to an event loop. Callers outside one get "nothing to
        # stamp" rather than an exception on the message-completion path.
        return None
    if snapshot is None:
        return None
    for entry in snapshot.get("engines") or []:
        if (entry.get("engine_id") == engine_id
                and entry.get("status") == "ok" and entry.get("quota")):
            return compact_payload(entry["quota"])
    return None


def encode(payload: dict | None) -> str | None:
    """Serialize for the quota_json column; None means "write nothing"."""
    if not payload:
        return None
    try:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        logger.debug("Quota payload is not serializable", exc_info=True)
        return None


def decode(raw: str | None) -> dict[str, float] | None:
    """Inverse of :func:`encode`, tolerant of rows written by older builds."""
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return None
    channels = payload.get("channels") if isinstance(payload, dict) else None
    if not isinstance(channels, dict):
        return None
    numbers = {key: value for key, value in channels.items() if isinstance(value, (int, float))}
    return numbers or None