from pathlib import Path

import pytest

from engines import provider_accounts
from engines.codex import CodexEngine
from engines.codex_sdk import CodexSDKEngine
from engines.pydantic_ai.engine import PydanticAIEngine


@pytest.mark.parametrize('engine_type', [CodexEngine, CodexSDKEngine])
def test_codex_account_routing_isolates_child_directory(tmp_path, monkeypatch, engine_type):
    monkeypatch.setattr(provider_accounts, 'CONFIG_DIR', tmp_path)
    monkeypatch.setenv('CODEX_HOME', str(tmp_path / 'global'))
    monkeypatch.setenv('OPENAI_API_KEY', 'host-key')
    engine = engine_type()
    work = {'id': 'prov_work', 'auth_kind': 'codex-login'}
    personal = {'id': 'prov_personal', 'auth_kind': 'codex-login'}
    assert engine.supports_provider(work)
    assert not PydanticAIEngine.supports_provider(work)
    assert engine.pick_protocol(work) == ''
    first = engine.build_provider_runtime(work, 'gpt-test').child_env()
    second = engine.build_provider_runtime(personal, None).child_env()
    assert Path(first['CODEX_HOME']) == tmp_path / 'provider-homes' / 'codex' / 'prov_work'
    assert Path(second['CODEX_HOME']) != Path(first['CODEX_HOME'])
    assert 'OPENAI_API_KEY' not in first
    assert engine.build_native_runtime(None).child_env()['CODEX_HOME'] == str(tmp_path / 'global')


def test_account_directory_rejects_external_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(provider_accounts, 'CONFIG_DIR', tmp_path)
    with pytest.raises(ValueError):
        provider_accounts.account_directory('codex', '../other')
    external = tmp_path / 'external'
    external.mkdir()
    (tmp_path / 'provider-homes').symlink_to(external, target_is_directory=True)
    with pytest.raises(ValueError):
        provider_accounts.account_directory('codex', 'prov_work')


@pytest.mark.asyncio
async def test_named_quota_shared_between_engine_and_all_views(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from services import provider_quota
    from services.engine_quota import UnifiedQuotaService

    class Clock:
        elapsed = 0

        def __call__(self):
            return self.elapsed

    clock = Clock()
    monkeypatch.setattr(provider_quota, 'unified_quota_service', UnifiedQuotaService(clock=clock))
    monkeypatch.setattr(provider_quota, 'list_all_engines', lambda: {'codex': CodexEngine, 'codex_sdk': CodexSDKEngine})
    monkeypatch.setattr(provider_quota, 'create_engine', lambda engine_id: {'codex': CodexEngine, 'codex_sdk': CodexSDKEngine}[engine_id]())
    accounts = [
        {'id': 'prov_work', 'auth_kind': 'codex-login', 'name': 'Work'},
        {'id': 'prov_personal', 'auth_kind': 'codex-login', 'name': 'Personal'},
    ]
    monkeypatch.setattr(provider_quota, 'config_store', SimpleNamespace(
        get_providers=lambda: accounts, is_engine_enabled=lambda _: True,
    ))
    queried = []

    async def read(engine, cwd, *, provider):
        if provider:
            queried.append(provider['id'])
        await asyncio.sleep(0)
        return {'engine_id': engine.ENGINE_ID, 'supported': True, 'status': 'ok', 'quota': {}}

    monkeypatch.setattr(provider_quota, 'query_quota', read)
    args = (('host',), '', 'codex', 'prov_work')
    focused, all_accounts = await asyncio.gather(
        provider_quota.account_quota_view(*args, include_accounts=False, refresh=False),
        provider_quota.account_quota_view(*args, include_accounts=True, refresh=False),
    )
    assert [(entry['engine_id'], entry['provider_id']) for entry in focused['engines']] == [('codex', 'prov_work')]
    assert {entry['provider_id'] for entry in all_accounts['engines']} == {'', 'prov_work', 'prov_personal'}
    assert sorted(queried) == ['prov_personal', 'prov_work']
    await provider_quota.account_quota_view(*args, include_accounts=False, refresh=True)
    assert len(queried) == 2
    clock.elapsed = 6
    await provider_quota.account_quota_view(*args, include_accounts=False, refresh=True)
    assert queried.count('prov_work') == 2
    clock.elapsed = 307
    await provider_quota.account_quota_view(*args, include_accounts=False, refresh=False)
    assert queried.count('prov_work') == 3


def test_antigravity_names_get_distinct_profiles_and_global_credentials_are_removed(tmp_path, monkeypatch):
    from engines import antigravity_account
    from engines.core.quota import QuotaAuthenticationRequired

    monkeypatch.setattr(provider_accounts, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(antigravity_account, 'supports_isolated_account', lambda _: True)
    monkeypatch.setenv('AGY_ADC_AUTH', 'true')
    work = {'id': 'prov_work', 'auth_kind': 'antigravity-login'}
    personal = {'id': 'prov_personal', 'auth_kind': 'antigravity-login'}
    with pytest.raises(QuotaAuthenticationRequired):
        antigravity_account.account_runtime('agy', work)
    login = antigravity_account.account_runtime('agy', work, require_login=False)
    token = Path(login.env['GEMINI_HOME']) / 'antigravity-cli' / 'antigravity-oauth-token'
    token.parent.mkdir(parents=True)
    token.touch()
    runtime = antigravity_account.account_runtime('agy', work)
    assert runtime.engine_config == login.engine_config
    assert 'AGY_ADC_AUTH' not in runtime.child_env()
    assert runtime.env['AGY_CLI_FORCE_FILE_TOKEN_STORAGE'] == '1'
    with pytest.raises(QuotaAuthenticationRequired):
        antigravity_account.account_runtime('agy', personal)


@pytest.mark.asyncio
async def test_provider_create_masks_keys_and_requires_host_permission(monkeypatch):
    from fastapi import HTTPException

    from api import provider
    from engines.cursor_sdk import CursorSdkEngine

    records = {}
    monkeypatch.setattr(provider, 'list_all_engines', lambda: {'cursor': CursorSdkEngine})
    monkeypatch.setattr(CursorSdkEngine, 'is_installed', staticmethod(lambda: True))
    monkeypatch.setattr(provider, 'refresh_registry', lambda: None)
    monkeypatch.setattr(provider.config_store, 'save_provider', lambda row: records.update({row['id']: row}))
    monkeypatch.setattr(provider.config_store, 'get_provider', records.get)
    monkeypatch.setattr(provider.config_store, 'get_provider_models', lambda _: {})
    monkeypatch.setattr(provider, 'require_catalog_project', lambda _: False)
    payload = provider.ProviderSaveRequest(name='Work', type='cursor-key', auth_kind='cursor-key', api_key='sample-key')
    result = await provider.save_provider(payload, None)
    assert result['saved']
    public = result['provider']
    assert public['api_key'] == '' and public['has_key']
    assert public['protocols'] == []
    assert records[public['id']]['api_key'] == 'sample-key'
    rejected = await provider.save_provider(provider.ProviderSaveRequest(name='Fake', auth_kind='unknown-login'), None)
    assert not rejected['saved']

    def only_host(_):
        raise HTTPException(403)

    monkeypatch.setattr(provider, 'require_catalog_project', only_host)
    with pytest.raises(HTTPException) as error:
        await provider.save_provider(payload, None)
    assert error.value.status_code == 403


@pytest.mark.asyncio
async def test_codex_cli_reads_both_accounts_without_sdk(tmp_path, monkeypatch):
    import asyncio
    import sys

    from engines.core.quota import query_quota

    monkeypatch.setattr(provider_accounts, 'CONFIG_DIR', tmp_path)
    binary = tmp_path / 'codex'
    binary.write_text(f'#!{sys.executable}\n' + '''
import json
import os
import sys
from pathlib import Path

assert "OPENAI_API_KEY" not in os.environ
assert "app-server" in sys.argv
provider = Path(os.environ["CODEX_HOME"]).name
for line in sys.stdin:
    message = json.loads(line)
    if message.get("id") == 1:
        print(json.dumps({"id": 1, "result": {}}), flush=True)
    elif message.get("id") == 2:
        assert message["method"] == "account/rateLimits/read"
        print(json.dumps({"id": 2, "result": {"rateLimits": {"primary": {
            "usedPercent": 25 if provider == "prov_work" else 75,
        }}}}), flush=True)
''')
    binary.chmod(0o700)
    monkeypatch.setattr(CodexEngine, 'resolve_binary', staticmethod(lambda: str(binary)))
    monkeypatch.setenv('OPENAI_API_KEY', 'global')
    work, personal = await asyncio.gather(*(
        query_quota(CodexEngine(), str(tmp_path), provider={'id': provider_id, 'auth_kind': 'codex-login'})
        for provider_id in ('prov_work', 'prov_personal')
    ))
    assert work['quota']['primary']['remaining_percent'] == 75
    assert personal['quota']['primary']['remaining_percent'] == 25


def test_hermes_routes_named_openai_keys_without_persisting_them(tmp_path, monkeypatch):
    from engines.hermes import HermesEngine

    monkeypatch.setattr(provider_accounts, 'CONFIG_DIR', tmp_path)
    monkeypatch.setenv('CUSTOM_BASE_URL', 'https://unrelated.invalid')
    engine = HermesEngine()
    runtimes = [
        engine.build_provider_runtime({
            'auth_kind': 'hermes-openai-key', 'id': f'prov_{index}', 'api_key': f'fixture-{index}',
        }, 'gpt-test')
        for index in (1, 2)
    ]
    assert len({runtime.env['HERMES_HOME'] for runtime in runtimes}) == 2
    for index, runtime in enumerate(runtimes, start=1):
        env = runtime.child_env()
        assert env['OPENAI_API_KEY'] == f'fixture-{index}'
        assert 'CUSTOM_BASE_URL' not in env
        config = Path(env['HERMES_CONFIG']).read_text()
        assert 'https://api.openai.com/v1' in config
        assert 'fixture-' not in config


@pytest.mark.asyncio
async def test_openclaw_named_keys_reach_distinct_actual_child_processes(tmp_path, monkeypatch):
    import asyncio
    import sys
    from types import SimpleNamespace

    from engines.openclaw import OpenClawEngine
    from services import skill_runtime

    binary = tmp_path / 'openclaw'
    binary.write_text(f'#!{sys.executable}\n' + '''
import os, sys, json
from pathlib import Path
if '--help' in sys.argv:
    print('agent exec --auth-env-only')
    sys.exit(0)
assert '--auth-env-only' in sys.argv
assert sys.argv[sys.argv.index('--model') + 1] == 'openai/gpt-test'
assert 'OPENAI_BASE_URL' not in os.environ
account = Path(os.environ['OPENCLAW_STATE_DIR'])
assert os.environ['OPENAI_API_KEY'] == 'fixture-' + account.name
(account / 'ran').touch()
print(json.dumps({'ok': True, 'status': 'success'}))
''')
    binary.chmod(0o700)
    monkeypatch.setattr(provider_accounts, 'CONFIG_DIR', tmp_path)
    monkeypatch.setenv('OPENAI_BASE_URL', 'https://unrelated.invalid')
    monkeypatch.setattr(OpenClawEngine, 'resolve_binary', staticmethod(lambda: str(binary)))
    providers = {name: {'auth_kind': 'openclaw-openai-key', 'id': name, 'api_key': f'fixture-{name}'}
                 for name in ('prov_a', 'prov_b')}
    monkeypatch.setattr(OpenClawEngine, 'provider_config_store', classmethod(lambda cls: SimpleNamespace(
        get_provider=providers.get, get_engine_provider=lambda _: '',
    )))
    monkeypatch.setattr(OpenClawEngine, 'project_skills', lambda *_: None)
    monkeypatch.setattr(skill_runtime, 'write_openclaw_config', lambda _: tmp_path / 'fixture.json')
    assert OpenClawEngine.available_provider_auth()
    async def run(name):
        return [event async for event in OpenClawEngine().spawn(
            'fixture', str(tmp_path), model='gpt-test', config_overrides={'provider_id': name},
        )]
    for result in await asyncio.gather(*(run(name) for name in providers)):
        assert result[-1].data['status'] == 'done'
    for name in providers:
        assert (tmp_path / 'provider-homes' / 'openclaw' / name / 'ran').is_file()
