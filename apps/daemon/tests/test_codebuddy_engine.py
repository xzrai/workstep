import asyncio
import json
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from engines.codebuddy import CodeBuddyEngine
from engines.core import codebuddy_quota
from engines.core.permissions import encode_permission_selection
from engines.core.quota import query_quota
from engines.core.session_pool import close_session_pools


@pytest.fixture(autouse=True)
def isolate_workbuddy_credentials(monkeypatch, tmp_path):
    monkeypatch.setattr(codebuddy_quota, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(codebuddy_quota.config_store, 'clear_engine_models', lambda key: None)


@pytest.mark.asyncio
async def test_codebuddy_transport_reuses_and_restores_without_history_replay(monkeypatch, tmp_path):
    peer = Path(__file__).parent / 'fixtures/acp_session_stub.py'
    monkeypatch.setattr(CodeBuddyEngine, 'get_command', lambda self: [sys.executable, str(peer), str(tmp_path)])

    async def run(prompt, session_id=None):
        events = [event async for event in CodeBuddyEngine().spawn(prompt, str(tmp_path), session_id=session_id)]
        assert ''.join(event.data['content']['text'] for event in events if event.type == 'agent_message_chunk') == prompt
        return next(event.data['session_id'] for event in events if event.type == 'session_started')

    try:
        session_id = await asyncio.wait_for(run('first'), 5)
        assert await asyncio.wait_for(run('second', session_id), 5) == session_id
        await close_session_pools()
        (tmp_path / 'replay-history').touch()
        assert await asyncio.wait_for(run('third', session_id), 5) == session_id
    finally:
        await close_session_pools()
    requests = [json.loads(line).get('method') for line in (tmp_path / 'wire.jsonl').read_text().splitlines()]
    assert requests.count('session/new') == 1
    assert requests.count('initialize') == 2


@pytest.mark.asyncio
async def test_codebuddy_permission_schema_and_settings(monkeypatch):
    from services.config import config_store

    settings_values = {}
    monkeypatch.setattr(config_store, 'get', settings_values.get)
    monkeypatch.setattr(config_store, 'set', settings_values.__setitem__)
    engine = CodeBuddyEngine()
    field, = engine.permission_config_options()
    assert field['id'] == 'permission_mode'
    assert field['currentValue'] == 'default'
    assert [option['value'] for option in field['options']] == [
        'default', 'acceptEdits', 'plan', 'auto', 'dontAsk', 'bypassPermissions',
    ]
    with pytest.raises(ValueError, match='confirmation'):
        await engine.save_config_values({'permission_mode': 'bypassPermissions'})
    await engine.save_config_values({'permission_mode': 'acceptEdits'})
    assert engine.permission_config_options()[0]['currentValue'] == 'acceptEdits'
    await engine.save_config_values({}, clear={'permission_mode': True})
    assert engine.permission_config_options()[0]['currentValue'] == 'default'


@pytest.mark.asyncio
async def test_codebuddy_sends_native_permission_before_prompt_and_blocks_on_rejection(monkeypatch, tmp_path):
    peer = Path(__file__).parent / 'fixtures/acp_session_stub.py'
    monkeypatch.setattr(CodeBuddyEngine, 'get_command', lambda self: [sys.executable, str(peer), str(tmp_path)])
    monkeypatch.setattr(CodeBuddyEngine, 'get_config_values', lambda self: {'permission_mode': 'acceptEdits'})
    engine = CodeBuddyEngine()

    async def run(session_id=None, **kwargs):
        return [event async for event in engine.spawn('test', str(tmp_path), session_id=session_id, **kwargs)]

    try:
        events = await run()
        session_id = next(event.data['session_id'] for event in events if event.type == 'session_started')
        selection = encode_permission_selection('codebuddy', {'permission_mode': 'dontAsk'})
        await engine.set_permission_mode(selection)
        await run(session_id)
        await run(session_id, config_overrides={'permission_mode': 'auto'}, plan_mode=True)
        await engine.set_permission_mode('')
        await run(session_id)
        (tmp_path / 'reject-mode').touch()
        events = await run(session_id, plan_mode=True)
        assert any(event.type == 'error' for event in events)
    finally:
        await close_session_pools()
    requests = [json.loads(line) for line in (tmp_path / 'wire.jsonl').read_text().splitlines()]
    assert [request['params']['value'] if request['method'] == 'session/set_config_option' else 'prompt'
            for request in requests if request.get('method') in {'session/set_config_option', 'session/prompt'}] == [
        'acceptEdits', 'prompt', 'dontAsk', 'prompt', 'plan', 'prompt', 'acceptEdits', 'prompt', 'plan',
    ]


@pytest.mark.asyncio
async def test_native_cli_credentials_are_left_alone_before_workbuddy_login():
    assert await codebuddy_quota.execution_env() == {}


@pytest.mark.asyncio
async def test_codebuddy_runs_three_workflow_steps(monkeypatch, tmp_path):
    from engines.core.registry import ENGINE_REGISTRY
    from models import Task, TaskStep, init_db
    from services.project_database import ProjectDatabaseExecutor
    from services.task_runner import TaskRunner
    from streaming.bus import EventBus

    peer = Path(__file__).parent / 'fixtures/acp_session_stub.py'
    monkeypatch.setattr(CodeBuddyEngine, 'get_command', lambda self: [sys.executable, str(peer), str(tmp_path)])
    monkeypatch.setitem(ENGINE_REGISTRY, 'codebuddy', CodeBuddyEngine)
    database = init_db(str(tmp_path / 'codebuddy.db'))
    now = int(time.time())
    task = Task.create(id='codebuddy-test', title='CodeBuddy', cwd=str(tmp_path), engine='codebuddy',
                       created_at=now, updated_at=now)
    executor = ProjectDatabaseExecutor(database, 'codebuddy-test-project')
    runner = TaskRunner(EventBus(), database_executor=executor)
    artifacts = tmp_path / 'artifacts'
    artifacts.mkdir()
    workflow = {'steps': [
        {'key': 'first', 'label': 'First', 'engine': 'codebuddy', 'prompt': 'one'},
        {'key': 'second', 'label': 'Second', 'engine': 'codebuddy', 'prompt': 'two', 'dependsOn': ['first']},
        {'key': 'third', 'label': 'Third', 'engine': 'codebuddy', 'prompt': 'three', 'dependsOn': ['second']},
    ]}
    try:
        await asyncio.wait_for(runner.run_pipeline(task, workflow, artifacts), 10)
        assert await executor.run(lambda: Task.get_by_id(task.id).status) == 'completed'
        statuses = await executor.run(lambda: {
            step.step_key: step.status for step in TaskStep.select().where(TaskStep.task == task)
        })
        assert statuses == {
            'first': 'passed', 'second': 'passed', 'third': 'passed',
        }
    finally:
        await runner.close()
        await close_session_pools()
        await asyncio.to_thread(executor.close)
        database.close()


@pytest.mark.parametrize(('packages', 'expected'), [
    ([{'CapacityUnit': 'credits', 'CycleRemainCapacity': '0'}], '0'),
    ([{'CapacityUnit': 'credits', 'CycleRemainCapacity': '0.1'},
      {'CapacityUnit': 'credits', 'CycleRemainCapacity': '0.2'},
      {'CapacityUnit': 'tokens', 'CycleRemainCapacity': 1000}], '0.3'),
    ([{'CapacityUnit': 'credits', 'CycleRemainCapacity': -1}], None),
    ([{'CycleTotalCapacity': 1000, 'CycleRemainCapacity': '640.1'},
      {'CycleRemainCapacity': '2.5'}], '642.6'),
    ([], None),
])
def test_quota_counts_only_valid_credit_packages(packages, expected):
    assert codebuddy_quota.parse_balance({'code': 0, 'data': {'Packages': packages}}) == expected


def test_quota_does_not_count_packages_already_in_credit_groups():
    assert codebuddy_quota.parse_balance({'code': 0, 'data': {
        'CreditGroups': [{'CycleTotalCapacity': '100', 'CycleUsedCapacity': '30.5'}],
        'Packages': [{'CycleTotalCapacity': '100', 'CycleRemainCapacity': '69.5'},
                     {'CycleRemainCapacity': '10'}],
    }}) == '79.5'


@pytest.fixture
def quota_transport(monkeypatch, tmp_path):
    monkeypatch.setattr(codebuddy_quota, 'CONFIG_DIR', tmp_path)

    def install(handler):
        transport = httpx.MockTransport(handler)
        monkeypatch.setattr(codebuddy_quota, '_client', lambda: httpx.AsyncClient(
            base_url='https://copilot.tencent.com', transport=transport,
        ))

    return install


@pytest.mark.asyncio
async def test_one_login_supplies_the_same_account_to_acp_and_quota(quota_transport, caplog, monkeypatch, tmp_path):
    calls = []
    caplog.set_level('INFO', logger='httpx')

    def handle(request):
        calls.append(request.url.path)
        if request.url.path == '/v2/plugin/auth/state':
            data = {'state': 'fixture-state', 'authUrl': 'https://copilot.tencent.com/login?state=fixture-state'}
        elif request.url.path == '/v2/plugin/auth/token':
            assert request.url.params['state'] == 'fixture-state'
            data = {'accessToken': 'private-access', 'refreshToken': 'private-refresh', 'expiresIn': 3600}
        elif request.url.path == '/v2/plugin/login/account':
            assert request.headers['authorization'] == 'Bearer private-access'
            data = {'uid': 'fixture-user'}
        else:
            assert request.url.path == '/billing/meter/get-user-resource-summary'
            assert request.headers['authorization'] == 'Bearer private-access'
            assert request.headers['x-user-id'] == 'fixture-user'
            assert request.headers['user-agent'] == 'WorkBuddy/5.9.3 WorkBuddy/5.9.3 CLI/2.165.0'
            data = {'Packages': [{'CapacityUnit': 'credits', 'CycleRemainCapacity': '123.4'}]}
        return httpx.Response(200, json={'code': 0, 'data': data})

    quota_transport(handle)
    assert (await query_quota(CodeBuddyEngine(), ''))['status'] == 'unauthenticated'
    session = CodeBuddyEngine().create_quota_login_session()
    await session.start()
    await asyncio.wait_for(session.task, 3)
    assert session.state.phase == 'succeeded'
    assert session.state.authorization_url is None
    assert '/billing/meter/get-user-resource-summary' not in calls
    assert not CodeBuddyEngine.SUPPORTS_LOGIN
    assert 'private-' not in str(session.snapshot())
    assert codebuddy_quota._credential_path().stat().st_mode & 0o777 == 0o600
    result = await query_quota(CodeBuddyEngine(), '')
    assert result['quota']['credits']['balance'] == '123.4'
    assert 'private-' not in str(result)
    assert 'fixture-state' not in caplog.text
    assert calls.count('/billing/meter/get-user-resource-summary') == 1

    peer = Path(__file__).parent / 'fixtures/acp_session_stub.py'
    wrapper = tmp_path / 'authenticated_peer.py'
    wrapper.write_text("""import os, runpy, sys
assert os.environ['CODEBUDDY_AUTH_TOKEN'] == 'private-access'
assert os.environ['CODEBUDDY_API_KEY'] == ''
assert os.environ['CODEBUDDY_INTERNET_ENVIRONMENT'] == 'internal'
assert 'X-User-Id: fixture-user' in os.environ['CODEBUDDY_CUSTOM_HEADERS'].splitlines()
sys.argv.pop(0)
runpy.run_path(sys.argv[0], run_name='__main__')
""")
    monkeypatch.setenv('CODEBUDDY_API_KEY', 'unrelated-key')
    monkeypatch.setattr(CodeBuddyEngine, 'get_command', lambda self: [
        sys.executable, str(wrapper), str(peer), str(tmp_path),
    ])
    try:
        events = [event async for event in CodeBuddyEngine().spawn('workbuddy reply', str(tmp_path))]
        assert any(event.type == 'agent_message_chunk' and event.data['content']['text'] == 'workbuddy reply'
                   for event in events)
    finally:
        await close_session_pools()


@pytest.mark.asyncio
async def test_quota_login_rejects_an_untrusted_authorization_link(quota_transport):
    def handle(request):
        assert request.url.path == '/v2/plugin/auth/state'
        return httpx.Response(200, json={'code': 0, 'data': {
            'state': 'fixture-state', 'authUrl': 'https://example.invalid/login?state=fixture-state',
        }})

    quota_transport(handle)
    session = CodeBuddyEngine().create_quota_login_session()
    await session.start()
    await asyncio.wait_for(session.task, 3)
    assert session.state.phase == 'failed'
    assert session.state.authorization_url is None
    assert not codebuddy_quota._credential_path().exists()


@pytest.mark.asyncio
async def test_quota_refreshes_once_concurrently_and_reports_invalid_login(quota_transport):
    codebuddy_quota._save_credentials({'access': 'old', 'refresh': 'refresh', 'uid': 'u'})
    refreshes = 0

    def handle(request):
        nonlocal refreshes
        if request.url.path.endswith('/refresh'):
            refreshes += 1
            if refreshes == 1:
                assert request.headers['x-refresh-token'] == 'refresh'
                return httpx.Response(200, json={'code': 0, 'data': {'accessToken': 'new', 'refreshToken': 'rotated'}})
            assert request.headers['x-refresh-token'] == 'rotated'
            return httpx.Response(401)
        if request.headers.get('authorization') == 'Bearer old' or refreshes > 1:
            return httpx.Response(401)
        return httpx.Response(200, json={'code': 0, 'data': {'Packages': [
            {'CapacityUnit': 'credits', 'CycleRemainCapacity': '2.7'},
        ]}})

    quota_transport(handle)
    results = await asyncio.gather(*(query_quota(CodeBuddyEngine(), '') for _ in range(2)))
    assert [result['status'] for result in results] == ['ok', 'ok']
    assert refreshes == 1
    assert codebuddy_quota._load_credentials()['refresh'] == 'rotated'
    def revoked(request):
        if request.url.path.endswith('/refresh'):
            assert request.headers['x-refresh-token'] == 'rotated'
        return httpx.Response(401)
    quota_transport(revoked)
    assert (await query_quota(CodeBuddyEngine(), ''))['status'] == 'unauthenticated'


@pytest.mark.asyncio
async def test_shared_workbuddy_login_uses_the_existing_local_quota_route(monkeypatch):
    import api.engine_login as api
    from services.engine_login import EngineLoginManager
    from services.remote_access import ActorSnapshot, actor_context

    manager = EngineLoginManager()
    monkeypatch.setattr(api, 'login_manager', manager)
    monkeypatch.setattr(api, 'create_engine', lambda _: CodeBuddyEngine())
    async def authenticate(self):
        self.state.phase = 'succeeded'

    monkeypatch.setattr(codebuddy_quota.WorkBuddyLogin, '_authenticate', authenticate)
    app = FastAPI()
    app.include_router(api.router, prefix='/api/engine')
    path = '/api/engine/codebuddy/quota/login'
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://127.0.0.1') as client:
            actor = ActorSnapshot(actor_id='project', user_name='Project', device_id='device',
                                  device_name='Device', source='remote', project_id='p', access_level='edit')
            with actor_context(actor):
                assert (await client.get(path)).status_code == 403
                assert (await client.post(path)).status_code == 403
                assert (await client.post(path + '/cancel', json={'id': 'old'})).status_code == 403
            response = await client.post(path)
            assert response.status_code == 200
            session_id = response.json()['id']
            await asyncio.wait_for(manager.sessions['quota:codebuddy'].task, 3)
            assert (await client.get(path)).json()['phase'] == 'succeeded'
            assert (await client.post('/api/engine/codebuddy/login')).status_code == 400
            response = await client.post(path + '/cancel', json={'id': session_id})
            assert response.json()['phase'] == 'succeeded'
    finally:
        await manager.shutdown()
