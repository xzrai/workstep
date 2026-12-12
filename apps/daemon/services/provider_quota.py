"""Build account quota views backed by the existing bounded quota cache."""

import asyncio
import time
from pathlib import Path

from engines.core.quota import query_quota
from engines.core.registry import create_engine, list_all_engines
from engines.core.provider_accounts import available_auth_methods
from services.config import config_store
from services.engine_quota import QUOTA_CACHE_TTL_SECONDS, QuotaBusyError, unified_quota_service
from services.project import project_manager


def _targets(project_id, engine_id, provider_id, include_accounts):
    project = project_manager.get_project_by_id(project_id) if project_id else None
    cwd = str(project.path) if project else str(Path.cwd())
    targets = {}
    engines = list_all_engines()
    providers = [
        provider for provider in config_store.get_providers()
        if provider.get('enabled', True) and provider.get('auth_kind')
    ]
    selected = [provider for provider in providers if provider['id'] == provider_id]
    if engine_id and provider_id and not include_accounts and not selected:
        return cwd, []
    for identifier in engines:
        if not include_accounts and engine_id and identifier != engine_id:
            continue
        if not config_store.is_engine_enabled(identifier):
            continue
        engine = create_engine(identifier)
        if engine is None:
            continue
        if (include_accounts or not provider_id) and engine.supports_quota:
            targets[('default', identifier)] = (engine, None)
        methods = {method.kind: method for method in available_auth_methods(type(engine))}
        for provider in providers if include_accounts else selected:
            method = methods.get(provider['auth_kind'])
            if method and method.quota:
                key = ('account', method.kind, provider['id'])
                if key not in targets or identifier == engine_id:
                    targets[key] = (engine, provider)
    return cwd, list(targets.items())


# Public alias: the background collector resolves the same target set without
# going through the request-scoped view.
resolve_targets = _targets


def resolve_engine_targets(project_id, available, create, refresh_catalog, manager):
    """Resolve the enabled, installed engines that report their own quota.

    The catalog hooks are injected so callers keep controlling the engine
    directory — the HTTP route passes its own module-level names, which is where
    dynamic discovery, constructor-failure isolation and the slow-scan canary are
    exercised.
    """
    refresh_catalog(invalidate_scan=False)
    project = manager.get_project_by_id(project_id) if project_id else None
    cwd = str(project.path) if project else str(Path.cwd())
    targets = []
    for item in available():
        if not item.get("enabled", True) or item.get("disabled") or not item.get("installed"):
            continue
        if not item.get("supports_quota"):
            continue
        try:
            engine = create(item["id"])
            if engine is not None and not engine.supports_quota:
                continue
        except Exception:
            engine = None
        name = str(item.get("name") or "").strip() or None
        targets.append((item["id"], name, engine))
    return cwd, targets


async def collect_engine_quota(service, scope_key, project_id, *, available=None, create=None,
                               refresh_catalog=None, manager=None, refresh=False):
    """Collect every engine-owned quota into ``service`` under ``scope_key``.

    Returns the view ``GET /api/engine/quota`` serves. Both the endpoint and the
    background collector call this, so a warmed entry is one the next request
    actually reads.
    """
    from contextlib import suppress

    from engines.core.process_cleanup import finish_cleanup
    from engines.core.registry import create_engine, get_available_engines, refresh_registry

    available = available or get_available_engines
    create = create or create_engine
    refresh_catalog = refresh_catalog or refresh_registry
    manager = manager or project_manager

    def resolve():
        return resolve_engine_targets(project_id, available, create, refresh_catalog, manager)

    async def collect():
        preparing = asyncio.create_task(asyncio.to_thread(resolve))
        try:
            cwd, targets = await asyncio.shield(preparing)
        except asyncio.CancelledError:
            with suppress(Exception):
                await finish_cleanup(preparing)
            raise
        if not targets:
            return []

        semaphore = service.collector_semaphore()

        async def collect_one(engine_id, name, engine):
            result = {"engine_id": engine_id, "supported": True, "status": "unavailable", "quota": None}
            if engine is not None:
                try:
                    async with asyncio.timeout(25):
                        async with semaphore:
                            result = await query_quota(engine, cwd)
                except Exception:
                    pass
            if name and "name" not in result:
                result["name"] = name
            return result

        return list(await asyncio.gather(*(
            collect_one(engine_id, name, engine) for engine_id, name, engine in targets
        )))

    # ``refresh`` must reach the service: a forced re-query that fails has to
    # report the failure, never fall back to the previous good snapshot.
    return await service.get(scope_key, collect, refresh=refresh)


async def account_quota_view(scope, project_id, engine_id, provider_id, *, include_accounts, refresh):
    cwd, targets = await asyncio.to_thread(_targets, project_id, engine_id, provider_id, include_accounts)
    service = unified_quota_service

    async def read(identity, engine, provider):
        async def collect():
            async with service.collector_semaphore():
                result = await query_quota(engine, cwd, provider=provider)
            quota = result.get('quota') or {}
            return [{**result, 'collected_at': quota.get('collected_at') or time.time()}]

        try:
            # Keep refresh requests bounded even when multiple quota views are open.
            # A host account is shared by its settings page and host project views.
            prefix = scope[:-1] if provider is not None and scope[0] == 'host' else scope
            snapshot = await service.get((*prefix, *identity), collect, refresh=refresh, minimum_refresh_age=5)
        except (TimeoutError, QuotaBusyError):
            return {'engine_id': engine.ENGINE_ID, 'provider_id': provider['id'] if provider else '',
                    'name': provider['name'] if provider else None, 'supported': True,
                    'status': 'unavailable', 'quota': None}, False
        result = snapshot['engines'][0]
        return {
            **result, 'engine_id': engine.ENGINE_ID,
            'provider_id': provider['id'] if provider else '',
            'name': provider['name'] if provider else result.get('name'),
            'collected_at': result.get('collected_at', snapshot['collected_at']),
        }, snapshot['cached']

    rows = []
    for offset in range(0, len(targets), 8):
        rows.extend(await asyncio.gather(*(
            read(identity, *target) for identity, target in targets[offset:offset + 8]
        )))
    now = time.time()
    entries = [entry for entry, _ in rows]
    collected = max((entry.get('collected_at') or 0 for entry in entries), default=0)
    return {'engines': entries, 'cached': bool(rows) and all(cached for _, cached in rows),
            'collected_at': collected or now, 'expires_at': (collected or now) + QUOTA_CACHE_TTL_SECONDS}
