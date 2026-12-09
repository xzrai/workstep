"""Read only native, current-turn model evidence; never infer a catalog default."""
import asyncio
from datetime import datetime
import json
import uuid

from engines.codex.compaction import _find_rollout_path
from engines.core.events import InternalEvent, compacted_event


def _read_model(thread_id: str, since: float, codex_home: str | None, turn_id: str | None = None) -> str | None:
    try:
        uuid.UUID(thread_id)
        path = _find_rollout_path(thread_id, None, codex_home=codex_home)
        if path is None:
            return None
        with path.open('rb') as stream:
            stream.seek(0, 2)
            stream.seek(max(0, stream.tell()-2*1024*1024))
            lines = stream.read(2*1024*1024).splitlines(keepends=True)
        model = None
        for line in lines:
            if not line.endswith(b'\n'):
                continue
            try:
                record = json.loads(line)
                if not isinstance(record, dict) or record.get('type') != 'turn_context':
                    continue
                stamp = datetime.fromisoformat(str(record.get('timestamp', '')).replace('Z', '+00:00')).timestamp()
                payload = record.get('payload')
                if turn_id is not None and (not isinstance(payload, dict) or payload.get('turn_id') != turn_id):
                    continue
                candidate = payload.get('model') if isinstance(payload, dict) else None
                if stamp >= since and isinstance(candidate, str) and 0 < len(candidate.strip()) <= 200 and '\n' not in candidate and '\r' not in candidate:
                    model = candidate.strip()
            except (ValueError, TypeError, OverflowError):
                continue
        return model
    except (OSError, ValueError):
        return None


def _rollout_size(thread_id: str, codex_home: str | None) -> int:
    try:
        uuid.UUID(thread_id)
        path = _find_rollout_path(thread_id, None, codex_home=codex_home)
        return path.stat().st_size if path is not None else 0
    except (OSError, ValueError):
        return 0


def _read_compaction(
    thread_id: str, codex_home: str | None, *, after_offset: int = 0,
) -> tuple[bool, str | None]:
    try:
        uuid.UUID(thread_id)
        path = _find_rollout_path(thread_id, None, codex_home=codex_home)
        if path is None:
            return False, None
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            stream.seek(after_offset if 0 <= after_offset <= size else 0)
            lines = stream.read().splitlines(keepends=True)
        found = False
        summary: str | None = None
        for line in lines:
            if not line.endswith(b"\n"):
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            rtype = record.get("type")
            payload = record.get("payload") if isinstance(record.get("payload"), dict) else {}
            if rtype == "compacted" or (
                rtype == "event_msg"
                and payload.get("type") in {"context_compacted", "thread/compacted", "compacted"}
            ):
                found = True
                candidate = (
                    record.get("summary")
                    or record.get("compact_summary")
                    or payload.get("summary")
                    or payload.get("compact_summary")
                )
                if isinstance(candidate, str) and candidate.strip():
                    summary = candidate.strip()
        return found, summary
    except (OSError, ValueError):
        return False, None


async def rollout_size(thread_id: str, codex_home: str | None = None) -> int:
    return await asyncio.to_thread(_rollout_size, thread_id, codex_home)


async def runtime_compaction_event(
    thread_id: str, codex_home: str | None = None, *, after_offset: int = 0,
) -> InternalEvent | None:
    found, summary = await asyncio.to_thread(
        _read_compaction, thread_id, codex_home, after_offset=after_offset,
    )
    return compacted_event(summary) if found else None


async def runtime_model_event(
    thread_id: str, since: float, codex_home: str | None = None, *, turn_id: str | None = None,
) -> InternalEvent | None:
    model = await asyncio.to_thread(_read_model, thread_id, since, codex_home, turn_id)
    return InternalEvent(type='session_info_update', data={'model':model}) if model else None
