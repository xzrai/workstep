from pathlib import Path

import pytest

from engines.core import provider_accounts
from engines.codex import CodexEngine
from engines.codex.sdk import CodexSDKEngine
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


@pytest.mark.parametrize(('version', 'supported'), [
    ('1.5.21', False), ('1.5.22', True), ('1.5.25', True), ('1.5.26', False),
    ('1.5.27', True), ('1.5.28', False), ('1.5.27-beta.1', False),
])
def test_antigravity_offers_login_only_for_verified_file_storage(monkeypatch, tmp_path, version, supported):
    from engines.antigravity import account as antigravity_account
    from engines.antigravity import AntigravityEngine

    binary = tmp_path / 'agy'
    binary.touch()
    monkeypatch.setattr(antigravity_account, 'binary_version', lambda _: version)
    monkeypatch.setattr(AntigravityEngine, 'resolve_binary', staticmethod(lambda: str(binary)))
    assert bool(AntigravityEngine.available_provider_auth()) is supported


def test_antigravity_names_get_distinct_profiles_and_global_credentials_are_removed(tmp_path, monkeypatch):
    from engines.antigravity import account as antigravity_account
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
async def test_antigravity_quota_uses_the_named_provider_profile(tmp_path, monkeypatch):
    from engines.antigravity import account as antigravity_account
    from engines.antigravity import AntigravityEngine
    from engines.antigravity import quota as antigravity_quota
    from engines.core.quota import query_quota

    binary = tmp_path / 'agy'
    binary.touch()
    monkeypatch.setattr(AntigravityEngine, 'resolve_binary', staticmethod(lambda: str(binary)))
    monkeypatch.setattr(antigravity_account, 'binary_version', lambda _: '1.5.27')
    monkeypatch.setattr(provider_accounts, 'CONFIG_DIR', tmp_path)
    monkeypatch.setenv('GOOGLE_API_KEY', 'host-key')
    provider = {'id': 'prov_work', 'auth_kind': 'antigravity-login'}
    runtime = antigravity_account.account_runtime(str(binary), provider, require_login=False)
    gemini_home = Path(runtime.env['GEMINI_HOME'])
    token = gemini_home / 'antigravity-cli' / 'antigravity-oauth-token'
    token.parent.mkdir(parents=True)
    token.touch()
    calls = []

    async def run_usage(binary_path, args, cwd, env):
        calls.append((binary_path, args, cwd, env['GEMINI_HOME'], env.get('GOOGLE_API_KEY')))
        return 0, ('{"status":"SUCCESS","command":{"name":"usage","data":{"groups":['
                   '{"name":"Gemini","buckets":[{"window":"weekly","remaining_fraction":0.75}]}]}}}'), ''

    monkeypatch.setattr(antigravity_quota, '_run_usage', run_usage)
    result = await query_quota(AntigravityEngine(), '', provider=provider)
    assert result['status'] == 'ok'
    assert result['quota']['primary']['remaining_percent'] == 75
    assert calls == [(str(binary), ('usage', '--json'), str(gemini_home.parent), str(gemini_home), None)]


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


@pytest.mark.asyncio
async def test_codebuddy_provider_accounts_isolate_login_quota_models_and_execution(tmp_path, monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    import httpx

    from engines.codebuddy import quota as codebuddy_quota
    from engines.codebuddy import CodeBuddyEngine
    from engines.core.quota import query_quota

    monkeypatch.setattr(provider_accounts, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(codebuddy_quota, 'CONFIG_DIR', tmp_path)
    monkeypatch.setenv('CODEBUDDY_AUTH_TOKEN', 'host-token')
    monkeypatch.setenv('CODEBUDDY_API_KEY', 'host-key')

    methods = provider_accounts.available_auth_methods(CodeBuddyEngine)
    assert len(methods) == 1
    assert methods[0].kind == 'codebuddy-workbuddy'
    assert methods[0].credential == 'login'
    assert methods[0].quota is True

    work = {'id': 'prov_work', 'auth_kind': 'codebuddy-workbuddy', 'name': 'Work'}
    personal = {'id': 'prov_personal', 'auth_kind': 'codebuddy-workbuddy', 'name': 'Personal'}
    assert CodeBuddyEngine.supports_provider(work)
    assert not PydanticAIEngine.supports_provider(work)

    # 默认单账号存在凭据时，未登录的具名供应商绝不能静默回退到默认凭据。
    codebuddy_quota._save_credentials({'access': 'default-token', 'uid': 'default-uid'})
    engine = CodeBuddyEngine()
    assert engine.create_quota_login_session().is_authenticated() is True
    assert engine.create_login_session(work).is_authenticated() is False
    assert engine.create_login_session(personal).is_authenticated() is False

    unauth_quota = await query_quota(engine, str(tmp_path), provider=work)
    assert unauth_quota['status'] == 'unauthenticated'

    # 分别为两个具名账号写入隔离凭据，互不覆盖且与默认账号隔离。
    codebuddy_quota._save_credentials({'access': 'work-token', 'uid': 'work-uid'}, provider_id='prov_work')
    codebuddy_quota._save_credentials({'access': 'personal-token', 'uid': 'personal-uid'}, provider_id='prov_personal')
    assert (tmp_path / 'provider-homes' / 'codebuddy' / 'prov_work' / 'credentials.json').is_file()
    assert (tmp_path / 'provider-homes' / 'codebuddy' / 'prov_personal' / 'credentials.json').is_file()
    assert engine.create_login_session(work).is_authenticated() is True
    assert engine.create_login_session(personal).is_authenticated() is True

    # 并发查询两个具名账号额度，确认各自携带独立 token 和 uid。
    seen_quota_headers = []

    def handler(request):
        seen_quota_headers.append((request.headers.get('Authorization'), request.headers.get('X-User-Id')))
        balance = '12.50' if request.headers.get('X-User-Id') == 'work-uid' else '99.00'
        return httpx.Response(200, json={
            'code': 0,
            'data': {'Packages': [{'CycleRemainCapacity': balance}]},
        })

    monkeypatch.setattr(codebuddy_quota, '_client', lambda: httpx.AsyncClient(
        base_url=codebuddy_quota._ORIGIN, transport=httpx.MockTransport(handler),
    ))
    q_work, q_personal = await asyncio.gather(
        query_quota(CodeBuddyEngine(), str(tmp_path), provider=work),
        query_quota(CodeBuddyEngine(), str(tmp_path), provider=personal),
    )
    assert q_work['status'] == 'ok' and q_work['quota']['credits']['balance'] == '12.50'
    assert q_personal['status'] == 'ok' and q_personal['quota']['credits']['balance'] == '99.00'
    assert set(seen_quota_headers) == {('Bearer work-token', 'work-uid'), ('Bearer personal-token', 'personal-uid')}

    # 执行路径：不同具名账号注入独立子进程环境；未登录具名账号直接报错不回退。
    providers = {
        'prov_work': work,
        'prov_personal': personal,
        'prov_empty': {'id': 'prov_empty', 'auth_kind': 'codebuddy-workbuddy', 'name': 'Empty'},
    }
    monkeypatch.setattr(CodeBuddyEngine, 'provider_config_store', classmethod(lambda cls: SimpleNamespace(
        get_provider=providers.get, get_engine_provider=lambda _: '', get_engine_default_model=lambda _: '',
    )))
    monkeypatch.setattr(CodeBuddyEngine, 'get_command', lambda self: ['codebuddy', '--acp'])

    captured_envs = []

    @asynccontextmanager
    async def fake_pool(eng, handler_obj, cmd, *, cwd, env, session_id, settings):
        captured_envs.append((dict(env), settings))

        class FakeClient:
            async def initialize(self, **kwargs):
                return SimpleNamespace(protocol_version=1)

            async def new_session(self, **kwargs):
                return SimpleNamespace(
                    session_id='sess-1',
                    config_options=[SimpleNamespace(
                        id='model', current_value='hy4std',
                        options=[SimpleNamespace(value='hy4std', name='Hy4', description='x0.29')],
                    )],
                )

            async def set_config_option(self, **kwargs):
                return SimpleNamespace()

            async def prompt(self, **kwargs):
                return SimpleNamespace(stop_reason='end_turn')

        yield FakeClient(), SimpleNamespace()

    monkeypatch.setattr('engines.core.acp_reuse.pooled_acp_process', fake_pool)
    monkeypatch.setattr('engines.codebuddy.engine.pooled_acp_process', fake_pool)

    # 未登录具名账号执行必须报错
    empty_events = [event async for event in CodeBuddyEngine().spawn(
        'hi', str(tmp_path), config_overrides={'provider_id': 'prov_empty'},
    )]
    assert any(event.type == 'error' for event in empty_events)
    assert captured_envs == []

    # 两个已登录具名账号各自携带独立 token / X-User-Id，且不泄漏宿主机 CODEBUDDY_API_KEY
    for provider_id, expected_token, expected_uid in [
        ('prov_work', 'work-token', 'work-uid'),
        ('prov_personal', 'personal-token', 'personal-uid'),
    ]:
        events = [event async for event in CodeBuddyEngine().spawn(
            'hi', str(tmp_path), config_overrides={'provider_id': provider_id},
        )]
        assert events[-1].type == 'status' and events[-1].data['status'] == 'done'
        env, _ = captured_envs[-1]
        assert env['CODEBUDDY_AUTH_TOKEN'] == expected_token
        assert env['CODEBUDDY_API_KEY'] == ''
        assert f'X-User-Id: {expected_uid}' in env['CODEBUDDY_CUSTOM_HEADERS']

    # 模型探测也按具名账号隔离环境
    models = await CodeBuddyEngine().list_models(str(tmp_path), provider=work)
    assert [m.id for m in models] == ['hy4std']
    probe_env, probe_settings = captured_envs[-1]
    assert probe_env['CODEBUDDY_AUTH_TOKEN'] == 'work-token'
    assert 'prov_work' in probe_settings
