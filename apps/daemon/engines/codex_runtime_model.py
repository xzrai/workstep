"""Read only native, current-turn model evidence; never infer a catalog default."""
import asyncio
from datetime import datetime
import json
import uuid

from engines.codex_compaction import _find_rollout_path
from engines.core.events import InternalEvent


def _read_model(thread_id: str, since: float, codex_home: str | None) -> str | None:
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
                candidate = payload.get('model') if isinstance(payload, dict) else None
                if stamp >= since and isinstance(candidate, str) and 0 < len(candidate.strip()) <= 200 and '\n' not in candidate and '\r' not in candidate:
                    model = candidate.strip()
            except (ValueError, TypeError, OverflowError):
                continue
        return model
    except (OSError, ValueError):
        return None


async def runtime_model_event(thread_id: str, since: float, codex_home: str | None = None) -> InternalEvent | None:
    model = await asyncio.to_thread(_read_model, thread_id, since, codex_home)
    return InternalEvent(type='session_info_update', data={'model':model}) if model else None
