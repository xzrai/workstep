"""Per-day, per-provider quota consumption derived from stamped message rows.

Reuses the statistics module's period and bucket helpers so day boundaries and
timezone semantics match every other table on the dashboard. Account quota is a
host-level property, so this is not project-scoped: the same account spent the
same credit no matter which project asked for it.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any

from models import ChatMessage, ChatSession, Message
from services.quota_stamp import CREDIT_PREFIX, LIMIT_PREFIX, WINDOW_PREFIX, decode
from services.statistics import StatisticsModule, _bucket_key, _bucket_keys

# Bounded so the "last sample before the period" lookup stays cheap on an
# unindexed column. Sparse in practice: quota_json is only stamped on a warm cache.
_ANCHOR_LIMIT = 2000

# A sample is (created_at, provider_id, engine_id, {channel: remaining}).
Sample = tuple


class QuotaUsageModule:
    """Aggregate stamped quota samples across every project database."""

    def __init__(self, project_manager):
        self._project_manager = project_manager

    def report(self, *, range_key: str = "30d", timezone: str = "UTC",
               now: datetime | None = None,
               start: datetime | None = None, end: datetime | None = None) -> dict[str, Any]:
        period = StatisticsModule._resolve_period(
            _Query(range_key, timezone, now, start, end),
        )
        day_keys = _bucket_keys(period)
        buckets: dict[str, dict[tuple, dict[str, Any]]] = {key: defaultdict(_new_row) for key in day_keys}
        names = _provider_names()
        samples = 0

        for project in self._project_manager.iter_projects():
            with self._project_manager.activate_project_by_id(project.id):
                samples += _fold(*_task_series(period), period, buckets)
                samples += _fold(*_chat_series(period), period, buckets)

        return {
            "range": period.range_key,
            "timezone": period.timezone.key,
            "granularity": period.granularity,
            "start": period.start.isoformat(),
            "end": period.end.isoformat(),
            "sample_count": samples,
            "days": [
                {"day": key, "providers": _rows(buckets[key], names)}
                for key in day_keys if buckets[key]
            ],
        }


# ── task messages ───────────────────────────────────────────────────────

def _task_series(period) -> tuple[dict, list]:
    stamped = Message.select().where(
        Message.quota_json.is_null(False) & Message.provider_id.is_null(False)
    )
    return _split(stamped, Message.created_at, period, lambda row: row.provider_id)


# ── chat messages ───────────────────────────────────────────────────────

def _chat_series(period) -> tuple[dict, list]:
    # provider_id falls back to the session: rows stamped before the column
    # existed still know which account the conversation ran against.
    sessions = {
        session.id: (session.provider_id or "")
        for session in ChatSession.select(ChatSession.id, ChatSession.provider_id)
    }
    stamped = ChatMessage.select().where(ChatMessage.quota_json.is_null(False))
    return _split(stamped, ChatMessage.created_at, period,
                  lambda row: row.provider_id or sessions.get(row.session_id, ""))


def _split(query, created_at, period, provider_of) -> tuple[dict, list]:
    """Split stamped rows into {identity: pre-period channels} and in-period samples."""
    anchors: dict[tuple, dict[str, float]] = {}
    for row in (query.where(created_at < period.start)
                .order_by(created_at.desc()).limit(_ANCHOR_LIMIT)):
        sample = _sample(row, provider_of(row))
        if sample is not None:
            anchors.setdefault((sample[1], sample[2]), sample[3])

    in_period = []
    for row in query.where(created_at.between(period.start, period.end)).order_by(created_at):
        sample = _sample(row, provider_of(row))
        if sample is not None:
            in_period.append(sample)
    return anchors, in_period


def _sample(row, provider_id: str) -> Sample | None:
    channels = decode(row.quota_json)
    if not channels or not provider_id:
        return None
    return (row.created_at, provider_id, row.engine or "unknown", channels)


# ── folding ─────────────────────────────────────────────────────────────

def _fold(anchors: dict, in_period: list, period, buckets) -> int:
    series: dict[tuple, list[Sample]] = defaultdict(list)
    for sample in in_period:
        series[(sample[1], sample[2])].append(sample)

    for key, collected in series.items():
        previous = anchors.get(key)
        for created_at, _provider_id, _engine, channels in collected:
            bucket = buckets.get(_bucket_key(created_at, period))
            if bucket is None:
                continue
            target = bucket[key]
            target["sample_count"] += 1
            for channel, remaining in channels.items():
                consumed = _consumed(previous, channel, remaining)
                if consumed:
                    _accumulate(target, channel, consumed)
            previous = channels
    return len(in_period)


def _consumed(previous: dict[str, float] | None, channel: str, remaining: float) -> float:
    """Consumption since the previous sample. A rise re-anchors, it never subtracts."""
    if previous is None or channel not in previous:
        return 0.0
    delta = previous[channel] - remaining
    return delta if delta > 0 else 0.0


def _accumulate(row: dict[str, Any], channel: str, amount: float) -> None:
    """Percent points, credits and absolute limits are three units — never summed."""
    if channel.startswith(WINDOW_PREFIX):
        row["percent_points_used"] += amount
    elif channel.startswith(CREDIT_PREFIX):
        row["credits_used"] += amount
        row["credit_unit"] = channel[len(CREDIT_PREFIX):] or row["credit_unit"]
    elif channel.startswith(LIMIT_PREFIX):
        row["amount_used"] += amount
        row["amount_unit"] = channel[len(LIMIT_PREFIX):] or row["amount_unit"]


def _new_row() -> dict[str, Any]:
    return {
        "sample_count": 0,
        "percent_points_used": 0.0,
        "credits_used": 0.0,
        "credit_unit": None,
        "amount_used": 0.0,
        "amount_unit": None,
    }


def _rows(bucket, names) -> list[dict[str, Any]]:
    rows = []
    for (provider_id, engine_id), row in bucket.items():
        if not row["sample_count"]:
            continue
        rows.append({
            "provider_id": provider_id,
            "engine": engine_id,
            "name": names.get(provider_id) or provider_id,
            "sample_count": row["sample_count"],
            "percent_points_used": round(row["percent_points_used"], 4) or None,
            "credits_used": round(row["credits_used"], 4) or None,
            "credit_unit": row["credit_unit"],
            "amount_used": round(row["amount_used"], 4) or None,
            "amount_unit": row["amount_unit"],
        })
    return sorted(rows, key=lambda item: (-(item["credits_used"] or 0),
                                          -(item["percent_points_used"] or 0),
                                          item["name"]))


def _provider_names() -> dict[str, str]:
    from services.config import config_store

    names: dict[str, str] = {}
    for provider in config_store.get_providers():
        identifier = str(provider.get("id") or "")
        if identifier:
            names[identifier] = str(provider.get("name") or identifier)
    return names


class _Query:
    """Minimal stand-in so ``StatisticsModule._resolve_period`` sees what it reads."""

    def __init__(self, range_key: str, timezone: str, now: datetime | None = None,
                 start: datetime | None = None, end: datetime | None = None):
        self.range_key = range_key
        self.timezone = timezone
        self.now = now
        self.start = start
        self.end = end