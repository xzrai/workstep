import asyncio
import json
from pathlib import Path
import sys

import pytest

from engines.core.registry import _ALL_ENGINES
from engines.core.permissions import encode_permission_selection
from engines.core.session_pool import close_session_pools
from engines.grok_build import GrokBuildEngine
from services.config import config_store


@pytest.fixture
async def engine(monkeypatch, tmp_path):
    peer = Path(__file__).parent / 'fixtures/acp_session_stub.py'
    monkeypatch.setattr(GrokBuildEngine, 'get_command', lambda self: [sys.executable, str(peer), str(tmp_path), 'agent', 'stdio'])
    monkeypatch.setattr(GrokBuildEngine, 'get_config_values', lambda self: {field.key: '' for field in self.config_schema()})
    monkeypatch.setattr(GrokBuildEngine, 'project_skill_env', lambda *_: {})
    monkeypatch.delenv('XAI_API_KEY', raising=False)
    (tmp_path / 'require-login').touch()
    try:
        yield GrokBuildEngine()
    finally:
        await close_session_pools()


def test_registry_and_cli_command(monkeypatch):
    monkeypatch.setattr(GrokBuildEngine, 'resolve_binary', staticmethod(lambda: '/opt/bin/grok'))
    assert _ALL_ENGINES['grok_build'] is GrokBuildEngine
    assert GrokBuildEngine().get_command() == ['/opt/bin/grok', '--no-auto-update', 'agent', 'stdio']
    assert not GrokBuildEngine().capabilities.supports_coordinator


@pytest.mark.anyio
async def test_grok_build_permission_config_reaches_acp_argv(monkeypatch):
    store = {}
    monkeypatch.setattr(config_store, 'get', store.get)
    monkeypatch.setattr(config_store, 'set', store.__setitem__)
    monkeypatch.setattr(GrokBuildEngine, 'resolve_binary', staticmethod(lambda: '/opt/bin/grok'))
    engine = GrokBuildEngine()
    await engine.save_config_values({
        'permission_mode': 'acceptEdits', 'sandbox': 'read-only',
    })
    await engine.set_permission_mode(encode_permission_selection('grok_build', {'permission_mode': 'dontAsk'}))
    assert engine.get_turn_command(None, None) == [
        '/opt/bin/grok', '--no-auto-update', '--permission-mode=dontAsk', '--sandbox=read-only',
        'agent', 'stdio',
    ]
    assert engine.runtime_permission_decision() is False
    assert '--permission-mode=plan' in engine.get_turn_command({'permission_mode': 'auto'}, True)
    await engine.set_permission_mode('auto')
    assert '--permission-mode=auto' in engine.get_turn_command(None, None)
    assert engine.runtime_permission_decision() is None
    await engine.set_permission_mode('')
    assert '--permission-mode=acceptEdits' in engine.get_turn_command(None, None)
    with pytest.raises(ValueError, match='confirmation'):
        await engine.save_config_values({'permission_mode': 'bypassPermissions'})
    with pytest.raises(ValueError, match='settings'):
        engine.get_turn_command({'permission_mode': 'bypassPermissions'}, None)
    assert all(option['value'] != 'bypassPermissions' for option in engine.permission_config_options()[0]['options'])
    assert all(option.value != 'bypassPermissions' for option in engine.step_config_schema()[0].options)
    await engine.save_config_values({}, clear={'permission_mode': True})
    assert '--permission-mode=acceptEdits' not in engine.get_turn_command(None, None)


@pytest.mark.anyio
@pytest.mark.parametrize('field', ['allow_rules', 'deny_rules'])
async def test_grok_build_rejects_rules_that_native_acp_cannot_enforce(monkeypatch, field):
    config_key = 'grok_build_engine'
    store = {config_key: {}}
    monkeypatch.setattr(config_store, 'get', store.get)
    monkeypatch.setattr(config_store, 'set', store.__setitem__)
    monkeypatch.setattr(GrokBuildEngine, 'resolve_binary', staticmethod(lambda: '/opt/bin/grok'))
    engine = GrokBuildEngine()

    with pytest.raises(ValueError, match='工具规则'):
        await engine.save_config_values({field: 'Bash(touch *)'})
    assert store[config_key] == {}

    result = await engine.test_connection('/tmp', config_overrides={field: 'Bash(touch *)'})
    assert not result.success
    assert '工具规则' in result.message

    store[config_key][field] = 'Bash(touch *)'
    with pytest.raises(ValueError, match='工具规则'):
        engine.get_turn_command(None, None)

    await engine.save_config_values({}, clear={field: True})
    assert engine.get_turn_command(None, None)[-2:] == ['agent', 'stdio']


@pytest.mark.anyio
async def test_grok_build_changed_permissions_restart_transport(engine, tmp_path):
    async def collect(mode, session_id=None):
        return [event async for event in engine.spawn(
            'hello', str(tmp_path), session_id=session_id, config_overrides={'permission_mode': mode},
        )]

    first = await asyncio.wait_for(collect('default'), 5)
    session_id = next(event.data['session_id'] for event in first if event.type == 'session_started')
    resumed = await asyncio.wait_for(collect('dontAsk', session_id), 5)
    assert [event.data['content']['text'] for event in resumed if event.type == 'agent_message_chunk'] == ['hello']
    wire = [json.loads(line) for line in (tmp_path / 'wire.jsonl').read_text().splitlines()]
    started = [row for row in wire if row.get('method') == 'initialize']
    assert len({row['pid'] for row in started}) == 2
    assert [row['argv'] for row in started] == [
        ['--permission-mode=default', 'agent', 'stdio'],
        ['--permission-mode=dontAsk', 'agent', 'stdio'],
    ]
    assert any(row.get('method') == 'session/load' and row['params']['sessionId'] == session_id for row in wire)


@pytest.mark.anyio
async def test_grok_build_login_stream_and_restore(engine, tmp_path):
    async def collect(prompt, session_id=None):
        return [event async for event in engine.spawn(prompt, str(tmp_path), session_id=session_id)]

    first = await asyncio.wait_for(collect('first'), 5)
    session_id = next(event.data['session_id'] for event in first if event.type == 'session_started')
    await close_session_pools()
    (tmp_path / 'replay-history').touch()
    resumed = await asyncio.wait_for(collect('second', session_id), 5)
    assert [event.data['content']['text'] for event in resumed if event.type == 'agent_message_chunk'] == ['second']
    assert next(event.data['session_id'] for event in resumed if event.type == 'session_started') == session_id

    await asyncio.wait_for(engine.list_models(str(tmp_path)), 5)
    wire = [json.loads(line) for line in (tmp_path / 'wire.jsonl').read_text().splitlines()]
    assert [row['method'] for row in wire if 'method' in row] == [
        'initialize', 'authenticate', 'session/new', 'session/prompt',
        'initialize', 'authenticate', 'session/load', 'session/prompt',
        'initialize', 'authenticate', 'session/new',
    ]


@pytest.mark.anyio
@pytest.mark.parametrize('native_login', [False, True])
async def test_grok_build_login_failure_guides_user(engine, tmp_path, native_login):
    (tmp_path / 'reject-login').touch()
    if native_login:
        (tmp_path / 'native-login').touch()

    async def collect():
        return [event async for event in engine.spawn('first', str(tmp_path))]

    events = await asyncio.wait_for(collect(), 5)
    assert any(event.type == 'error' and 'grok login' in event.data['message'] for event in events)
    assert not any(event.type == 'session_started' for event in events)


@pytest.mark.anyio
async def test_grok_build_unified_cli_reuses_native_login(engine, tmp_path):
    (tmp_path / 'native-login').touch()
    session_id = await asyncio.wait_for(engine.create_session(str(tmp_path)), 5)
    assert session_id
    wire = [json.loads(line) for line in (tmp_path / 'wire.jsonl').read_text().splitlines()]
    assert [row['method'] for row in wire] == ['initialize', 'session/new']


@pytest.mark.anyio
async def test_grok_build_permission_and_stop(engine, tmp_path):
    async def approve():
        events = []
        async for event in engine.spawn('approve', str(tmp_path)):
            events.append(event)
            if event.type == 'interaction_request':
                await engine.approve_tool_option(event.data['tool_call']['tool_call_id'], 'allow')
        return events

    approved = await asyncio.wait_for(approve(), 5)
    assert any(event.type == 'interaction_request' for event in approved)
    assert [event.data['content']['text'] for event in approved if event.type == 'agent_message_chunk'] == ['accepted']

    running = asyncio.Event()

    async def wait_turn():
        async for event in engine.spawn('wait', str(tmp_path)):
            if event.type == 'status' and event.data['status'] == 'running':
                running.set()

    task = asyncio.create_task(wait_turn())
    try:
        await asyncio.wait_for(running.wait(), 5)
        await engine.stop()
        await asyncio.wait_for(task, 5)
        await engine.stop()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.anyio
async def test_grok_connection_uses_draft_sandbox_without_saving_it(engine, tmp_path):
    result = await engine.test_connection(str(tmp_path), config_overrides={
        "sandbox": "read-only",
    })
    assert result.success
    rows = [json.loads(line) for line in (tmp_path / "wire.jsonl").read_text().splitlines()]
    argv = next(row["argv"] for row in rows if row.get("method") == "initialize")
    assert "--sandbox=read-only" in argv
    assert "--sandbox=read-only" not in engine.get_turn_command(None, None)
