"""Low-priority, bounded quota collection and unified 5-minute cache."""
import asyncio
from contextlib import suppress
from dataclasses import dataclass
import time
from weakref import WeakKeyDictionary, ref

from engines.core.process_cleanup import finish_cleanup

QUOTA_CACHE_TTL_SECONDS = 300.0
_MAX_PENDING_KEYS = 32
_MAX_CACHE_ENTRIES = 64


class QuotaBusyError(Exception):
    pass


class QuotaInvalidatedError(Exception):
    pass


@dataclass
class _Pending:
    task: asyncio.Task
    waiters: int = 0


class _State:
    def __init__(self):
        self.limit = asyncio.Semaphore(2)
        self.pending = {}


class QuotaRequests:
    """Merge identical requests; cap collectors and queued keys per event loop."""
    def __init__(self):
        self._loops = WeakKeyDictionary()

    def _state(self) -> _State:
        loop = asyncio.get_running_loop()
        state_ref = self._loops.get(loop)
        state = state_ref() if state_ref else None
        if state is None:
            state = _State()
            self._loops[loop] = ref(state)
        return state

    async def run(self, key, operation):
        state = self._state()
        limit, pending = state.limit, state.pending
        entry = pending.get(key)
        if entry is None:
            if len(pending) >= _MAX_PENDING_KEYS:
                raise QuotaBusyError()

            async def collect():
                async with asyncio.timeout(25):
                    async with limit:
                        return await operation()

            entry = pending[key] = _Pending(asyncio.create_task(collect()))
        entry.waiters += 1
        try:
            return await asyncio.shield(entry.task)
        finally:
            entry.waiters -= 1
            if entry.waiters == 0:
                if pending.get(key) is entry:
                    pending.pop(key)

                async def cleanup():
                    if not entry.task.done():
                        entry.task.cancel()
                    with suppress(asyncio.CancelledError, Exception):
                        await entry.task

                await finish_cleanup(cleanup())


def quota_scope_key(project_id: str) -> tuple[str, ...]:
    """Isolate cached quotas by current host/actor authorization scope and project."""
    from services.remote_access import get_current_actor

    actor = get_current_actor()
    normalized_project = project_id.strip()
    if actor is None:
        return ("host", "", "", normalized_project)
    if actor.project_id is not None:
        return ("project", actor.source, actor.actor_id, actor.device_id, actor.project_id)
    return ("host", actor.source, actor.actor_id, actor.device_id, normalized_project)


@dataclass
class _UnifiedCacheEntry:
    engines: list[dict]
    quota_or_barrier_seq: dict[str, int]
    collected_at: float
    expires_at_wall: float
    expires_at_mono: float
    seq: int

    def reconcile_late_results(self, engines: list[dict], seq: int) -> None:
        """Update fallback values without replacing the newer batch's status or TTL."""
        by_id = {item["engine_id"]: item for item in engines}
        for index, item in enumerate(self.engines):
            engine_id = item["engine_id"]
            result = by_id.get(engine_id)
            if item.get("status") != "unavailable" or not result or seq <= self.quota_or_barrier_seq[engine_id]:
                continue
            quota = result.get("quota")
            status = result.get("status")
            if (status == "ok" and quota is not None) or status in {"unauthenticated", "unsupported"}:
                self.engines[index] = {**item, "quota": quota if status == "ok" else None}
                if "collected_at" in result:
                    self.engines[index]["collected_at"] = result["collected_at"]
                self.quota_or_barrier_seq[engine_id] = seq


class _UnifiedLoopState:
    def __init__(self):
        self.cache: dict[tuple[str, ...], _UnifiedCacheEntry] = {}
        self.normal_inflight: dict[tuple[tuple[str, ...], int], _Pending] = {}
        self.refresh_inflight: dict[tuple[tuple[str, ...], int], _Pending] = {}
        self.collector_limit = asyncio.Semaphore(2)
        self.seq = 0
        self.invalidated_seq = 0
        self.scope_invalidated_seq: dict[tuple[str, ...], int] = {}

    def generation(self, scope_key: tuple[str, ...]) -> int:
        return max(self.invalidated_seq, self.scope_invalidated_seq.get(scope_key, 0))


def _snapshot(entry: _UnifiedCacheEntry, *, cached: bool) -> dict:
    return {
        "engines": [dict(item) for item in entry.engines],
        "cached": cached,
        "collected_at": entry.collected_at,
        "expires_at": entry.expires_at_wall,
    }


class UnifiedQuotaService:
    """5-minute TTL cache + in-flight deduplication for unified multi-engine quota queries."""

    def __init__(self, *, ttl_seconds: float = QUOTA_CACHE_TTL_SECONDS,
                 clock=time.monotonic, wall_clock=time.time):
        self.ttl_seconds = ttl_seconds
        self._clock = clock
        self._wall_clock = wall_clock
        self._loops: WeakKeyDictionary = WeakKeyDictionary()

    def _state(self) -> _UnifiedLoopState:
        loop = asyncio.get_running_loop()
        state = self._loops.get(loop)
        if state is None:
            state = _UnifiedLoopState()
            self._loops[loop] = state
        return state

    def collector_semaphore(self) -> asyncio.Semaphore:
        return self._state().collector_limit

    def invalidate(self, scope_key: tuple[str, ...] | None = None) -> None:
        """Drop cached quotas across active loops so engine/config changes take effect immediately."""
        for state in list(self._loops.values()):
            state.seq += 1
            if scope_key is None:
                state.invalidated_seq = state.seq
                state.scope_invalidated_seq.clear()
                state.cache.clear()
            else:
                state.scope_invalidated_seq[scope_key] = state.seq
                state.cache.pop(scope_key, None)

    def invalidate_account(self, provider_id: str) -> None:
        for state in list(self._loops.values()):
            keys = set(state.cache)
            keys.update(key for bucket in (state.normal_inflight, state.refresh_inflight) for key, _ in bucket)
            state.seq += 1
            for key in keys:
                if key[-3:-2] == ('account',) and key[-1] == provider_id:
                    state.scope_invalidated_seq[key] = state.seq
                    state.cache.pop(key, None)

    async def get(self, scope_key: tuple[str, ...], collect, *, refresh: bool = False, minimum_refresh_age: float = 0) -> dict:
        state = self._state()
        now_mono = self._clock()
        generation = state.generation(scope_key)
        pending_key = (scope_key, generation)

        async def await_current(bucket: dict, pending: _Pending) -> dict:
            entry = await self._await_pending(bucket, pending_key, pending)
            if generation != state.generation(scope_key):
                raise QuotaInvalidatedError()
            current = state.cache.get(scope_key)
            return _snapshot(current if current is not None and current.seq >= entry.seq else entry, cached=False)

        cached = state.cache.get(scope_key)
        if minimum_refresh_age and cached and any(item.get("reason") == "rate_limited" for item in cached.engines):
            minimum_refresh_age = max(minimum_refresh_age, 60)
        if cached is not None and (
            (not refresh and now_mono < cached.expires_at_mono)
            or (refresh and now_mono < cached.expires_at_mono - self.ttl_seconds + minimum_refresh_age)
        ):
            return _snapshot(cached, cached=True)
        bucket = state.refresh_inflight if refresh else state.normal_inflight
        if existing := state.refresh_inflight.get(pending_key):
            return await await_current(state.refresh_inflight, existing)
        if (not refresh or minimum_refresh_age) and (existing := state.normal_inflight.get(pending_key)):
            return await await_current(state.normal_inflight, existing)

        if len(state.normal_inflight) + len(state.refresh_inflight) >= _MAX_PENDING_KEYS:
            raise QuotaBusyError()

        state.seq += 1
        started_seq = state.seq

        async def run_collect() -> _UnifiedCacheEntry:
            engines = list(await collect())
            if generation != state.generation(scope_key):
                raise QuotaInvalidatedError()
            current = state.cache.get(scope_key)
            if current is not None and started_seq < current.seq:
                current.reconcile_late_results(engines, started_seq)
                return current
            previous = {item["engine_id"]: item for item in current.engines} if current else {}
            quota_or_barrier_seq = {}
            resolved_engines = []
            for item in engines:
                engine_id = item["engine_id"]
                quota_or_barrier_seq[engine_id] = started_seq
                if item.get("status") == "unavailable" and item.get("quota") is None:
                    quota_or_barrier_seq[engine_id] = current.quota_or_barrier_seq.get(engine_id, current.seq) if current else 0
                    prior = previous.get(engine_id, {})
                    if prior.get("quota") is not None:
                        item = {**item, "quota": prior["quota"]}
                        if "collected_at" in prior:
                            item["collected_at"] = prior["collected_at"]
                resolved_engines.append(item)
            collected_mono = self._clock()
            collected_wall = self._wall_clock()
            entry = _UnifiedCacheEntry(
                engines=resolved_engines,
                quota_or_barrier_seq=quota_or_barrier_seq,
                collected_at=collected_wall,
                expires_at_wall=collected_wall + self.ttl_seconds,
                expires_at_mono=collected_mono + self.ttl_seconds,
                seq=started_seq,
            )
            state.cache.pop(scope_key, None)
            state.cache[scope_key] = entry
            if len(state.cache) > _MAX_CACHE_ENTRIES:
                active_scopes = {key[0] for bucket in (state.normal_inflight, state.refresh_inflight) for key in bucket}
                oldest_key = next(key for key in state.cache if key not in active_scopes)
                state.cache.pop(oldest_key, None)
            return entry

        pending = _Pending(asyncio.create_task(run_collect()))
        bucket[pending_key] = pending
        return await await_current(bucket, pending)

    @staticmethod
    async def _await_pending(bucket: dict, pending_key: tuple[tuple[str, ...], int], entry: _Pending) -> _UnifiedCacheEntry:
        entry.waiters += 1
        try:
            return await asyncio.shield(entry.task)
        finally:
            entry.waiters -= 1
            if entry.waiters == 0:
                if bucket.get(pending_key) is entry:
                    bucket.pop(pending_key, None)

                async def cleanup():
                    if not entry.task.done():
                        entry.task.cancel()
                    with suppress(asyncio.CancelledError, Exception):
                        await entry.task

                await finish_cleanup(cleanup())


quota_requests = QuotaRequests()
unified_quota_service = UnifiedQuotaService()
