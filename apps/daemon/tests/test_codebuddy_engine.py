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
from engines.core.quota import query_quota
from engines.core.session_pool import close_session_pools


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
async def test_model_probe_and_native_login_use_official_acp_commands(monkeypatch, tmp_path):
    from services.config import config_store

    verified = []
    monkeypatch.setattr(config_store, 'clear_engine_models', lambda engine: verified.append(engine))
    monkeypatch.setattr(config_store, 'set_engine_verified', lambda engine, value: verified.append((engine, value)))
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    peer = tmp_path / 'probe.py'
    peer.write_text('''import json, sys
assert sys.argv[1:] == ['--no-session-persistence']
for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get('method')
    if method == 'initialize':
        assert msg['params']['clientInfo']['name'] == 'WorkStep'
        result = {'protocolVersion': 1}
    elif method == 'session/new':
        result = {'sessionId': 'probe', 'configOptions': [{
            'id': 'model', 'name': 'Model', 'type': 'select', 'currentValue': 'native',
            'options': [{'value': 'native', 'name': 'Native Model'}],
        }]}
    elif method == 'authenticate':
        assert msg['params']['methodId'] == 'internal'
        result = {'_meta': {'codebuddy.ai/userinfo': {'userId': 'private-fixture'}}}
    else:
        raise AssertionError(method)
    print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': result}), flush=True)
''')
    monkeypatch.setattr(CodeBuddyEngine, 'get_command', lambda self: [sys.executable, str(peer)])
    try:
        model, = await CodeBuddyEngine().list_models(str(tmp_path))
        assert (model.id, model.label, model.is_default) == ('native', 'Native Model', True)
        session = CodeBuddyEngine().create_login_session()
        await session.start()
        assert session.state.phase == 'waiting_browser'
        await asyncio.wait_for(session.task, 5)
        assert session.state.phase == 'succeeded'
        assert 'private-fixture' not in str(session.snapshot())
        assert verified == ['codebuddy', ('codebuddy', False)]
    finally:
        await close_session_pools()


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
    ([], None),
])
def test_quota_counts_only_valid_credit_packages(packages, expected):
    assert codebuddy_quota.parse_balance({'code': 0, 'data': {'Packages': packages}}) == expected


@pytest.mark.asyncio
async def test_quota_discovers_browser_off_loop_and_publishes_only_the_balance(monkeypatch):
    scanning = asyncio.Event()
    loop = asyncio.get_running_loop()

    def slow_browser_scan():
        loop.call_soon_threadsafe(scanning.set)
        time.sleep(.2)
        return [sys.executable, '-c', 'print(\'{"code":0,"data":{"Packages":[{"CapacityUnit":"credits",'
                '"CycleRemainCapacity":"123.4"}]},"private":"secret"}\')']

    monkeypatch.setattr(codebuddy_quota, 'browser_command', slow_browser_scan)
    monkeypatch.setattr(codebuddy_quota, 'has_profile', lambda: True)
    task = asyncio.create_task(query_quota(CodeBuddyEngine(), ''))
    await asyncio.wait_for(scanning.wait(), 1)
    assert not task.done()
    result = await task
    assert result['status'] == 'ok'
    assert result['quota']['credits']['balance'] == '123.4'
    assert 'secret' not in str(result)


@pytest.mark.asyncio
async def test_missing_or_expired_web_login_uses_the_quota_auth_status(monkeypatch):
    monkeypatch.setattr(codebuddy_quota, 'has_profile', lambda: False)
    assert (await query_quota(CodeBuddyEngine(), ''))['status'] == 'unauthenticated'
    monkeypatch.setattr(codebuddy_quota, 'has_profile', lambda: True)
    monkeypatch.setattr(codebuddy_quota, 'browser_command', lambda: [
        sys.executable, '-c', 'print(\'{"status":"unauthenticated"}\')',
    ])
    assert (await query_quota(CodeBuddyEngine(), ''))['status'] == 'unauthenticated'


@pytest.mark.asyncio
async def test_quota_login_routes_keep_local_scope_and_do_not_share_cli_state(monkeypatch):
    import api.engine_login as api
    from services.engine_login import EngineLoginManager
    from services.remote_access import ActorSnapshot, actor_context

    manager = EngineLoginManager()
    monkeypatch.setattr(api, 'login_manager', manager)
    monkeypatch.setattr(api, 'create_engine', lambda _: CodeBuddyEngine())
    monkeypatch.setattr(codebuddy_quota, 'browser_command', lambda: [
        sys.executable, '-c', 'print(\'{"status":"authenticated"}\')',
    ])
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
            assert (await client.get('/api/engine/codebuddy/login')).json() is None
            response = await client.post(path + '/cancel', json={'id': session_id})
            assert response.json()['phase'] == 'succeeded'
    finally:
        await manager.shutdown()
