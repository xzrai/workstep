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
