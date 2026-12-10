import asyncio
import json
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from engines.codebuddy import CodeBuddyEngine
from engines.codebuddy import quota as codebuddy_quota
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
async def test_native_login_lists_methods_selects_and_hides_tokens(monkeypatch):
    from types import SimpleNamespace
    from engines.codebuddy import login as codebuddy_login

    class FakeClient:
        def __init__(self):
            self.selected = None
        async def ext_method(self, method, params):
            assert method == 'codebuddy.ai/getUserInfo'
            # Includes a token; only the account name may reach the snapshot.
            return {'userInfo': {'userName': 'tester', 'token': 'secret-token'}}
        async def authenticate(self, method_id):
            self.selected = method_id
            return SimpleNamespace(field_meta={
                'codebuddy.ai/userinfo': {'userName': 'tester', 'token': 'secret-token'},
            })

    client = FakeClient()
    init = SimpleNamespace(auth_methods=[
        SimpleNamespace(id='external', name='Google / GitHub', description=None),
        SimpleNamespace(id='internal', name='WeChat', description=None),
    ])

    async def connect(self):
        return client, init

    async def close(self):
        return None

    monkeypatch.setattr(codebuddy_login.CodeBuddyLogin, '_connect', connect)
    monkeypatch.setattr(codebuddy_login.CodeBuddyLogin, '_close', close)

    session = codebuddy_login.CodeBuddyLogin(['codebuddy', '--acp'])
    await session.refresh_status()
    snapshot = session.snapshot()
    assert snapshot['authenticated'] is True
    assert snapshot['account_name'] == 'tester'
    assert [method['id'] for method in snapshot['methods']] == ['external', 'internal']
    assert 'secret-token' not in json.dumps(snapshot)

    session.select_method('internal')
    await session.start()
    await asyncio.wait_for(session.task, 3)
    assert session.state.phase == 'succeeded'
    assert client.selected == 'internal'
    assert 'secret-token' not in json.dumps(session.snapshot())


@pytest.mark.asyncio
async def test_quota_login_status_reports_persisted_authentication(monkeypatch):
    import api.engine_login as api
    from services.engine_login import EngineLoginManager

    manager = EngineLoginManager()
    monkeypatch.setattr(api, 'login_manager', manager)
    monkeypatch.setattr(api, 'create_engine', lambda _: CodeBuddyEngine())
    assert json.loads((await api.quota_login_status('codebuddy')).body)['authenticated'] is False
    codebuddy_quota._save_credentials({'access': 'private-access', 'uid': 'fixture-user'})
    state = json.loads((await api.quota_login_status('codebuddy')).body)
    assert state['authenticated'] is True
    assert state['phase'] == 'idle'
    await manager.shutdown()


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
    assert CodeBuddyEngine.SUPPORTS_LOGIN and CodeBuddyEngine.SUPPORTS_QUOTA_LOGIN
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
            class _NativeLogin:
                def __init__(self):
                    from engines.core.login import EngineLoginState
                    self.state = EngineLoginState()
                async def start(self):
                    self.state.phase = 'succeeded'
                def snapshot(self):
                    from dataclasses import asdict
                    return asdict(self.state)
                async def submit(self, code):
                    raise ValueError('unused')
                async def cancel(self):
                    self.state.phase = 'cancelled'
            monkeypatch.setattr(CodeBuddyEngine, 'create_login_session', lambda self, provider=None: _NativeLogin())
            assert (await client.post('/api/engine/codebuddy/login')).status_code == 200
            assert 'codebuddy' in manager.sessions and 'quota:codebuddy' in manager.sessions
            response = await client.post(path + '/cancel', json={'id': session_id})
            assert response.json()['phase'] == 'succeeded'
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_codebuddy_reports_current_model_on_session_started(monkeypatch, tmp_path):
    """ACP 会话自报的当前模型要随 session_started 上报，显式配置优先。"""
    from types import SimpleNamespace
    from engines.core.acp_base import AcpEngineBase

    peer = Path(__file__).parent / 'fixtures/acp_session_stub.py'
    monkeypatch.setattr(CodeBuddyEngine, 'get_command', lambda self: [sys.executable, str(peer), str(tmp_path)])

    real_open = AcpEngineBase._open_acp_turn_session

    async def fake_open(self, client, cwd, session_id, add_dirs, config_overrides):
        real_sid, _real_opened, response = await real_open(
            self, client, cwd, session_id, add_dirs, config_overrides,
        )
        option = SimpleNamespace(
            id='model', current_value='codebuddy/current-default',
            options=[SimpleNamespace(value='codebuddy/current-default', name='Current')],
        )
        opened = SimpleNamespace(session_id=real_sid, config_options=[option])
        return real_sid, opened, response

    monkeypatch.setattr(AcpEngineBase, '_open_acp_turn_session', fake_open)
    try:
        events = [event async for event in CodeBuddyEngine().spawn('hello', str(tmp_path))]
        started = next(event for event in events if event.type == 'session_started')
        assert started.data['model'] == 'codebuddy/current-default'

        events = [
            event async for event in CodeBuddyEngine().spawn(
                'hello', str(tmp_path), model='explicit/model',
            )
        ]
        started = next(event for event in events if event.type == 'session_started')
        assert started.data['model'] == 'explicit/model'
    finally:
        await close_session_pools()


def _codebuddy_chunk(text, message_id=None, phase=None):
    from acp import schema
    extra = {}
    if message_id:
        extra['message_id'] = message_id
    if phase:
        extra['field_meta'] = {'codebuddy.ai/phase': phase}
    return schema.AgentMessageChunk(
        session_update='agent_message_chunk',
        content=schema.TextContentBlock(type='text', text=text),
        **extra,
    )


async def _classify(engine, events):
    async def stream():
        for event in events:
            yield event
    return [event async for event in engine._classify_codebuddy_messages(stream())]


def _chunk_text(events, phase=None):
    return ''.join(
        str((event.data.get('content') or {}).get('text', ''))
        for event in events
        if event.type == 'agent_message_chunk'
        and (phase is None or event.data.get('phase') == phase)
    )


@pytest.mark.asyncio
async def test_codebuddy_maps_acp_message_id_to_source_item_id():
    engine = CodeBuddyEngine()
    mapped = engine._map_notification(_codebuddy_chunk('我先查一下', 'm1'))
    assert mapped.data['source_item_id'] == 'm1'
    assert 'phase' not in mapped.data
    # 没有 messageId 的流式块保持原样，兼容不含 id 的 ACP 流。
    assert 'source_item_id' not in engine._map_notification(
        _codebuddy_chunk('旧流')
    ).data


@pytest.mark.asyncio
async def test_codebuddy_demotes_progress_narration_to_commentary():
    """一轮里除最后一条 message 外都是小正文，参考 Codex 的分类语义。"""
    from engines.core.events import InternalEvent
    engine = CodeBuddyEngine()
    events = await _classify(engine, [
        engine._map_notification(_codebuddy_chunk('我先读取', 'm1')),
        engine._map_notification(_codebuddy_chunk('相关文件', 'm1')),
        InternalEvent('tool_call', {'tool_call_id': 't1', 'title': 'read'}),
        engine._map_notification(_codebuddy_chunk('再确认', 'm2')),
        engine._map_notification(_codebuddy_chunk('一下', 'm2')),
        engine._map_notification(_codebuddy_chunk('结论是 OK', 'm3')),
        InternalEvent('status', {'status': 'done'}),
    ])
    assert _chunk_text(events, 'commentary') == '我先读取相关文件再确认一下'
    assert _chunk_text(events, 'final_answer') == '结论是 OK'
    assert _chunk_text(events) == '我先读取相关文件再确认一下结论是 OK'
    # 同一条 message 的所有 chunk 共用稳定的 source_item_id。
    groups = {}
    for event in events:
        if event.type == 'agent_message_chunk':
            groups.setdefault(event.data.get('phase'), set()).add(event.data.get('source_item_id'))
    assert groups['commentary'] == {'m1', 'm2'}
    assert groups['final_answer'] == {'m3'}
    # 每条 message 合并成一个事件，事件数不随流式 chunk 数增长。
    assert len([e for e in events if e.type == 'agent_message_chunk']) == 3
    # 每条叙述在其后的工具调用／答案之前收口，答案在终态事件之前。
    assert [
        (e.type, e.data.get('phase'), e.data.get('source_item_id'))
        for e in events
    ] == [
        ('agent_message_chunk', 'commentary', 'm1'),
        ('tool_call', None, None),
        ('agent_message_chunk', 'commentary', 'm2'),
        ('agent_message_chunk', 'final_answer', 'm3'),
        ('status', None, None),
    ]


@pytest.mark.asyncio
async def test_codebuddy_keeps_single_message_as_answer():
    from engines.core.events import InternalEvent
    engine = CodeBuddyEngine()
    events = await _classify(engine, [
        engine._map_notification(_codebuddy_chunk('答', 'only')),
        engine._map_notification(_codebuddy_chunk('案', 'only')),
        InternalEvent('status', {'status': 'done'}),
    ])
    assert _chunk_text(events, 'final_answer') == '答案'
    assert _chunk_text(events, 'commentary') == ''


@pytest.mark.asyncio
async def test_codebuddy_honours_explicit_phase_meta():
    from engines.core.events import InternalEvent
    engine = CodeBuddyEngine()
    events = await _classify(engine, [
        engine._map_notification(_codebuddy_chunk('过程', 'm1', phase='commentary')),
        engine._map_notification(_codebuddy_chunk('结论', 'm2', phase='final_answer')),
        InternalEvent('status', {'status': 'done'}),
    ])
    assert _chunk_text(events, 'commentary') == '过程'
    assert _chunk_text(events, 'final_answer') == '结论'


@pytest.mark.asyncio
async def test_codebuddy_closes_reply_before_live_message_reprompt():
    from engines.core.events import InternalEvent
    engine = CodeBuddyEngine()
    events = await _classify(engine, [
        engine._map_notification(_codebuddy_chunk('旧回复', 'm1')),
        InternalEvent('live_message', {'message_id': 'l1', 'status': 'delivered'}),
        engine._map_notification(_codebuddy_chunk('先查', 'm2')),
        InternalEvent('tool_call', {'tool_call_id': 't1', 'title': 'read'}),
        engine._map_notification(_codebuddy_chunk('新回复', 'm3')),
        InternalEvent('status', {'status': 'done'}),
    ])
    assert _chunk_text(events, 'final_answer') == '旧回复新回复'
    assert _chunk_text(events, 'commentary') == '先查'
    assert [
        (e.type, e.data.get('phase')) for e in events
    ] == [
        ('agent_message_chunk', 'final_answer'),
        ('live_message', None),
        ('agent_message_chunk', 'commentary'),
        ('tool_call', None),
        ('agent_message_chunk', 'final_answer'),
        ('status', None),
    ]


@pytest.mark.asyncio
async def test_codebuddy_keeps_answer_when_turn_errors():
    from engines.core.events import InternalEvent
    engine = CodeBuddyEngine()
    events = await _classify(engine, [
        engine._map_notification(_codebuddy_chunk('部分', 'm1')),
        engine._map_notification(_codebuddy_chunk('结果', 'm1')),
        InternalEvent('error', {'message': 'boom'}),
    ])
    assert _chunk_text(events, 'final_answer') == '部分结果'
    assert events[-1].type == 'error'


@pytest.mark.asyncio
async def test_codebuddy_merges_large_message_into_one_event():
    """逐字流式不能按 chunk 数放大内存与事件量。"""
    from engines.core.events import InternalEvent
    engine = CodeBuddyEngine()
    chunks = [
        engine._map_notification(_codebuddy_chunk('字', 'big'))
        for _ in range(20000)
    ]
    events = await _classify(engine, [
        *chunks,
        InternalEvent('status', {'status': 'done'}),
    ])
    body = [e for e in events if e.type == 'agent_message_chunk']
    assert len(body) == 1
    assert body[0].data['phase'] == 'final_answer'
    assert body[0].data['source_item_id'] == 'big'
    assert body[0].data['content']['text'] == '字' * 20000
    assert events[-1].type == 'status'


@pytest.mark.asyncio
async def test_codebuddy_classification_yields_to_event_loop():
    """大批量 chunk 分批到达时事件循环仍可被调度，且输出事件数不放大。"""
    from engines.core.events import InternalEvent
    engine = CodeBuddyEngine()

    async def stream():
        for i in range(20000):
            if i % 1000 == 0:
                await asyncio.sleep(0)  # 模拟 ACP 分批 I/O 到达
            yield engine._map_notification(_codebuddy_chunk('字', 'big'))
        yield InternalEvent('status', {'status': 'done'})

    ticks = 0
    done = asyncio.Event()

    async def ticker():
        nonlocal ticks
        while not done.is_set():
            await asyncio.sleep(0)
            ticks += 1

    task = asyncio.create_task(ticker())
    await asyncio.sleep(0)
    try:
        events = [e async for e in engine._classify_codebuddy_messages(stream())]
    finally:
        done.set()
        await task
    assert ticks > 1
    assert len(events) == 2


@pytest.mark.asyncio
async def test_codebuddy_passes_through_unidentified_chunks():
    from engines.core.events import InternalEvent
    engine = CodeBuddyEngine()
    events = await _classify(engine, [
        engine._map_notification(_codebuddy_chunk('A')),
        engine._map_notification(_codebuddy_chunk('B')),
        InternalEvent('status', {'status': 'done'}),
    ])
    assert _chunk_text(events) == 'AB'
    assert all(
        'phase' not in event.data for event in events
        if event.type == 'agent_message_chunk'
    )


def test_codebuddy_drain_sentences_splits_on_terminators():
    sentences, rest = CodeBuddyEngine._drain_sentences('第一句。第二句！还没完')
    assert sentences == ['第一句。', '第二句！']
    assert rest == '还没完'
    sentences, rest = CodeBuddyEngine._drain_sentences('无标点长文本', final=True)
    assert sentences == ['无标点长文本']
    assert rest == ''


@pytest.mark.asyncio
async def test_codebuddy_streams_answer_sentences_before_terminal():
    """每个完整句子在终态事件之前就要发出，客户端才能边生成边播。"""
    from engines.core.events import InternalEvent
    engine = CodeBuddyEngine()
    events = await _classify(engine, [
        engine._map_notification(_codebuddy_chunk('第一句。', 'answer')),
        engine._map_notification(_codebuddy_chunk('第二句！', 'answer')),
        engine._map_notification(_codebuddy_chunk('正在收尾', 'answer')),
        InternalEvent('status', {'status': 'done'}),
    ])
    bodies = [
        e for e in events
        if e.type == 'agent_message_chunk' and e.data.get('phase') == 'final_answer'
    ]
    # 前两句在 status(done) 之前就作为独立正文事件发出。
    assert [e.data['content']['text'] for e in bodies] == ['第一句。', '第二句！', '正在收尾']
    assert all(e.data['source_item_id'] == 'answer' for e in bodies)
    assert events[-1].type == 'status'
    # 前两句在终态之前到达。
    assert events.index(bodies[0]) < events.index(events[-1])
    assert events.index(bodies[1]) < events.index(events[-1])


@pytest.mark.asyncio
async def test_codebuddy_streams_sentences_incrementally():
    """一句话到位就发一句，不必等整条消息或整轮结束。"""
    from engines.core.events import InternalEvent
    engine = CodeBuddyEngine()

    async def stream():
        yield engine._map_notification(_codebuddy_chunk('甲。乙。', 'm'))
        yield engine._map_notification(_codebuddy_chunk('丙。丁', 'm'))
        yield InternalEvent('status', {'status': 'done'})

    seen = []
    async for event in engine._classify_codebuddy_messages(stream()):
        if event.type == 'agent_message_chunk':
            seen.append(event.data['content']['text'])
    assert seen == ['甲。', '乙。', '丙。', '丁']
