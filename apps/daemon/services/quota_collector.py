"""Keep the in-memory quota cache warm so message finishing never has to collect.

Samples live in memory only. Persistence is someone else's job: when a message
ends, ``services.quota_stamp`` reads whatever this loop last collected and stamps
it onto the message row. Nothing here writes to a database, so there is no
retention policy and no growth curve to manage.
"""
from __future__ import annotations

import asyncio
import logging
import time

from engines.core.quota import query_quota
from services.engine_quota import (
    QuotaBusyError,
    QuotaInvalidatedError,
    account_cache_key,
    quota_scope_key,
    unified_quota_service,
)

logger = logging.getLogger(__name__)

COLLECT_INTERVAL_SECONDS = 300.0  # matches QUOTA_CACHE_TTL_SECONDS
TARGET_BATCH = 8
STARTUP_DELAY_SECONDS = 5.0


class QuotaCollector:
    """Periodically refresh every quota-bearing account into the unified cache."""

    def __init__(self, *, interval=COLLECT_INTERVAL_SECONDS,
                 startup_delay=STARTUP_DELAY_SECONDS):
        self.interval = interval
        self.startup_delay = startup_delay
        self.stop = asyncio.Event()
        self.task: asyncio.Task | None = None

    async def _wait(self, delay: float) -> None:
        try:
            await asyncio.wait_for(self.stop.wait(), delay)
        except TimeoutError:
            pass

    async def run(self) -> None:
        await self._wait(self.startup_delay)
        while not self.stop.is_set():
            try:
                await self.sweep()
            except Exception:
                logger.warning("Quota collection sweep failed", exc_info=True)
            await self._wait(self.interval)

    async def sweep(self) -> int:
        """Warm every cache key ``GET /api/engine/quota`` can serve.

        Both views the popover reads are refreshed through the same functions the
        endpoint calls, so a warmed entry is one the next open actually hits.
        Deriving keys here instead would silently warm entries nothing reads.
        """
        from services.provider_quota import (
            account_quota_view,
            collect_engine_quota,
            resolve_targets,
        )
        from services.quota_stamp import forget_targets, known_targets, remember_target

        scope = quota_scope_key("")
        cwd, targets = await asyncio.to_thread(resolve_targets, "", "", "", True)
        # A provider deleted or disabled since the last sweep must leave the
        # stamping table rather than linger there forever.
        current = {
            (engine.ENGINE_ID, provider["id"])
            for _identity, (engine, provider) in targets if provider
        }
        forget_targets(set(known_targets()) - current)

        collected = 0
        for offset in range(0, len(targets), TARGET_BATCH):
            batch = targets[offset:offset + TARGET_BATCH]
            results = await asyncio.gather(
                *(self._collect(cwd, identity, engine, provider) for identity, (engine, provider) in batch),
                return_exceptions=True,
            )
            for (identity, (_, provider)), result in zip(batch, results):
                if isinstance(result, BaseException):
                    logger.debug("Quota collection skipped: %s", type(result).__name__)
                    continue
                if result is None:
                    continue
                engine_id, provider_id = result
                # resolve_targets already matched this pair against a quota-bearing
                # account; remember it so stamping stays a dictionary lookup.
                remember_target(engine_id, provider_id, identity)
                collected += 1

        collected += await self._warm_views(scope)
        return collected

    async def _warm_views(self, scope) -> int:
        """Refresh the two cache keys the quota popover actually reads.

        Its focused tab reads the engine-scope key and its 全部 tab reads the
        account view. Warming anything else would leave opening the panel slow.
        """
        from services.provider_quota import account_quota_view, collect_engine_quota

        collected = 0
        for label, warm in (
            ("engines", lambda: collect_engine_quota(unified_quota_service, scope, "")),
            ("accounts", lambda: account_quota_view(
                scope, "", "", "", include_accounts=True, refresh=False,
            )),
        ):
            try:
                view = await warm()
            except Exception:
                logger.debug("Quota warm-up skipped for %s", label, exc_info=True)
                continue
            collected += sum(
                1 for entry in (view or {}).get("engines") or []
                if entry.get("status") == "ok" and entry.get("quota")
            )
        return collected

    async def _collect(self, cwd, identity, engine, provider) -> tuple[str, str] | None:
        """Refresh one account's cache entry. Returns (engine_id, provider_id) on success."""
        engine_id = engine.ENGINE_ID
        provider_id = provider["id"] if provider else ""

        async def collect():
            async with unified_quota_service.collector_semaphore():
                result = await query_quota(engine, cwd, timeout=20, provider=provider)
            quota = result.get("quota") or {}
            return [{**result, "collected_at": quota.get("collected_at") or time.time()}]

        try:
            snapshot = await unified_quota_service.get(
                account_cache_key(identity), collect, refresh=False,
            )
        except (TimeoutError, QuotaBusyError, QuotaInvalidatedError):
            return None
        entry = (snapshot.get("engines") or [{}])[0]
        if entry.get("status") == "ok" and entry.get("quota"):
            return engine_id, provider_id
        return None

    def start(self) -> None:
        if self.task is None:
            self.task = asyncio.create_task(self.run(), name="quota-collector")

    async def close(self) -> None:
        self.stop.set()
        if self.task is not None:
            await self.task
            self.task = None