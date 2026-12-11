"""Codex device login stays inside the engine runtime and never exposes tokens."""
import asyncio
import json
import time
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize('engine_id', ['codex', 'codex_sdk'])
@pytest.mark.parametrize('authenticated', [True, False])
async def test_native_auth_status_uses_runtime_without_exposing_credentials(monkeypatch, engine_id, authenticated):
    import subprocess
    import httpx
    from fastapi import FastAPI
    from engines.codex import CodexEngine
    from engines.codex.sdk import CodexSDKEngine
    import api.engine_login as api
    from services.engine_login import EngineLoginManager
    engine_type = CodexEngine if engine_id == 'codex' else CodexSDKEngine
    monkeypatch.setattr(engine_type, 'resolve_binary', staticmethod(lambda: '/sandbox/codex'))
    monkeypatch.setattr(api, 'create_engine', lambda _: engine_type())
    monkeypatch.setattr(api, 'login_manager', EngineLoginManager())
    calls = []
    def run(args, **kwargs):
        calls.append((args, kwargs))
        time.sleep(.15)
        return SimpleNamespace(returncode=0 if authenticated else 1)
    monkeypatch.setattr(subprocess, 'run', run)
    app = FastAPI(); app.include_router(api.router, prefix='/api/engine')
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        request = asyncio.create_task(client.get(f'/api/engine/{engine_id}/login'))
        await asyncio.sleep(.02)
        assert not request.done(), 'slow native checks must stay off the event loop'
        response = await request
    assert response.status_code == 200
    assert response.json()['authenticated'] is authenticated
    assert response.json()['login_method'] == 'device_code'
    assert calls[0][0] == ['/sandbox/codex', 'login', 'status']
    assert calls[0][1]['stdout'] == subprocess.DEVNULL
    assert calls[0][1]['stderr'] == subprocess.DEVNULL
    assert 'env' not in calls[0][1], 'read the selected runtime environment and keyring'


class Process:
    def __init__(self, fail=False):
        self.stdout = asyncio.StreamReader()
        self.stdin = self
        self.returncode = None
        self.messages = []
        self.fail = fail

    def write(self, data):
        message = json.loads(data)
        self.messages.append(message)
        if message['method'] == 'initialize':
            self.emit({'id': message['id'], 'result': {}})
        if message['method'] == 'account/login/start':
            assert message['params'] == {'type': 'chatgptDeviceCode'}
            if self.fail:
                self.emit({'id': message['id'], 'error': {'message': 'private-token'}})
            else:
                self.emit({'id': message['id'], 'result': {
                    'type': 'chatgptDeviceCode', 'loginId': 'official-id',
                    'verificationUrl': 'https://auth.openai.com/codex/device', 'userCode': 'ABCD-1234',
                }})

    async def drain(self):
        await asyncio.sleep(0)

    def emit(self, data):
        self.stdout.feed_data((json.dumps(data) + '\n').encode())

    async def wait(self):
        self.returncode = 0
        return 0


async def eventually(check):
    async with asyncio.timeout(2):
        while not check():
            await asyncio.sleep(.001)


@pytest.mark.asyncio
async def test_device_login_waits_for_matching_success_and_cleans_up(monkeypatch):
    from engines.codex.login import CodexLogin
    process = Process()
    commands = []
    async def launch(*args, **kwargs):
        commands.append((args, kwargs))
        await asyncio.sleep(.03)
        return process
    async def terminate(proc):
        proc.returncode = 0
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', launch)
    monkeypatch.setattr('engines.codex.login.terminate_owned_process', terminate)
    done = Mock()
    session = CodexLogin('/runtime/codex', on_success=done)
    await session.start()
    # A slow runtime launch must not block other async work.
    start = time.monotonic()
    await asyncio.sleep(.005)
    assert time.monotonic() - start < .025
    await eventually(lambda: session.state.phase == 'waiting_browser')
    assert commands[0][0] == ('/runtime/codex', 'app-server')
    assert 'env' not in commands[0][1], 'inherit the sandbox HOME and CODEX_HOME'
    assert session.snapshot()['verification_code'] == 'ABCD-1234'
    assert done.call_count == 0
    process.emit({'method': 'account/login/completed', 'params': {'loginId': 'unrelated', 'success': True}})
    await asyncio.sleep(.005)
    assert done.call_count == 0
    process.emit({'method': 'account/login/completed', 'params': {'loginId': 'official-id', 'success': True}})
    await eventually(lambda: session.state.phase == 'succeeded')
    assert done.call_count == 1
    assert session.snapshot()['verification_code'] is None
    assert session.state.authorization_url is None
    assert process.returncode == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['cancel', 'timeout', 'error'])
async def test_device_login_failures_do_not_expose_private_errors(monkeypatch, outcome):
    from engines.codex.login import CodexLogin
    process = Process(fail=outcome == 'error')
    async def launch(*args, **kwargs): return process
    async def terminate(proc): proc.returncode = 0
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', launch)
    monkeypatch.setattr('engines.codex.login.terminate_owned_process', terminate)
    done = Mock()
    session = CodexLogin('/runtime/codex', on_success=done, timeout=.05 if outcome == 'timeout' else 10)
    await session.start()
    if outcome == 'cancel':
        await eventually(lambda: session.state.phase == 'waiting_browser')
        await session.cancel()
        assert session.state.phase == 'cancelled'
    else:
        await eventually(lambda: session.state.phase == 'failed')
        assert session.state.error == ('login_timeout' if outcome == 'timeout' else 'login_failed')
    assert 'private-token' not in json.dumps(session.snapshot())
    assert session.snapshot()['verification_code'] is None
    assert process.returncode == 0
    done.assert_not_called()


@pytest.mark.parametrize('module,name', [('codex.cli', 'CodexEngine'), ('codex.sdk', 'CodexSDKEngine')])
def test_engines_use_their_resolved_runtime_and_invalidate_both_catalogs(monkeypatch, module, name):
    from importlib import import_module
    from engines.codex.login import CodexLogin
    from engines.codex.sdk_clients import client_fingerprint
    from services.config import config_store
    engine_type = getattr(import_module(f'engines.{module}'), name)
    monkeypatch.setattr(engine_type, 'resolve_binary', staticmethod(lambda: '/runtime/pinned-codex'))
    cleared = Mock(); verified = Mock()
    monkeypatch.setattr(config_store, 'clear_engine_models', cleared)
    monkeypatch.setattr(config_store, 'set_engine_verified', verified)
    engine = engine_type()
    assert engine.SUPPORTS_LOGIN
    login = engine.create_login_session()
    assert isinstance(login, CodexLogin)
    assert login.binary == '/runtime/pinned-codex'
    config = SimpleNamespace(env={}, codex_bin=None, cwd=None, config_overrides=())
    fingerprint = client_fingerprint(config, {})
    login.on_success()
    assert client_fingerprint(config, {}) != fingerprint, 'keyring login must replace cached SDK workers too'
    assert [call.args for call in cleared.call_args_list] == [('codex',), ('codex_sdk',)]
    assert [call.args for call in verified.call_args_list] == [('codex', False), ('codex_sdk', False)]


@pytest.mark.asyncio
@pytest.mark.parametrize('engine_id', ['codex', 'codex_sdk'])
@pytest.mark.parametrize('existing', [True, False])
async def test_login_api_uses_sandbox_runtime_and_persists_native_auth(tmp_path, monkeypatch, engine_id, existing):
    import httpx
    from fastapi import FastAPI
    import api.engine_login as api
    from engines.codex import CodexEngine
    from engines.codex.sdk import CodexSDKEngine
    from services.config import config_store
    from services.engine_login import EngineLoginManager

    home = tmp_path / 'sandbox'
    codex_home = home / '.codex'
    codex_home.mkdir(parents=True)
    if existing:
        (codex_home / 'auth.json').write_text('{"fixture":"old-test-credential"}')
    binary = tmp_path / 'codex'
    binary.write_text(f'#!{sys.executable}\n' + '''
import json, os, sys, time
from pathlib import Path
if sys.argv[1:] == ['login', 'status']:
    sys.exit(0 if (Path(os.environ['CODEX_HOME']) / 'auth.json').exists() else 1)
assert sys.argv[1:] == ['app-server']
def send(message): print(json.dumps(message), flush=True)
for line in sys.stdin:
    message = json.loads(line)
    if message['method'] == 'initialize':
        send({'id': message['id'], 'result': {}})
    elif message['method'] == 'account/login/start':
        assert message['params'] == {'type': 'chatgptDeviceCode'}
        send({'id': message['id'], 'result': {'loginId': 'sandbox-login', 'verificationUrl': 'https://auth.openai.com/codex/device', 'userCode': 'ABCD-1234'}})
        home = Path(os.environ['CODEX_HOME'])
        while not (home / 'approved').exists(): time.sleep(.01)
        (home / 'auth.json').write_text(json.dumps({'fixture': 'native-test-credential'}))
        send({'method': 'account/login/completed', 'params': {'loginId': 'sandbox-login', 'success': True}})
''')
    binary.chmod(0o700)
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('CODEX_HOME', str(codex_home))
    engine_type = CodexEngine if engine_id == 'codex' else CodexSDKEngine
    monkeypatch.setattr(engine_type, 'resolve_binary', staticmethod(lambda: str(binary)))
    monkeypatch.setattr(api, 'create_engine', lambda _: engine_type())
    monkeypatch.setattr(config_store, 'clear_engine_models', lambda _: None)
    monkeypatch.setattr(config_store, 'set_engine_verified', lambda *_: None)
    manager = EngineLoginManager()
    monkeypatch.setattr(api, 'login_manager', manager)
    app = FastAPI()
    app.include_router(api.router, prefix='/api/engine')
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            url = f'/api/engine/{engine_id}/login'
            assert (codex_home / 'auth.json').exists() is existing
            first = await client.post(url)
            assert first.status_code == 200
            await eventually(lambda: manager.status(engine_id)['phase'] == 'waiting_browser')
            state = (await client.get(url)).json()
            if existing:
                assert json.loads((codex_home / 'auth.json').read_text()) == {'fixture': 'old-test-credential'}
            assert state['verification_code'] == 'ABCD-1234'
            assert (await client.post(url)).json()['id'] == state['id']
            await asyncio.to_thread((codex_home / 'approved').touch)
            await eventually(lambda: manager.status(engine_id)['phase'] == 'succeeded')
            final = await client.get(url)
            assert 'no-store' in final.headers['cache-control']
            assert 'native-test-credential' not in final.text
            assert json.loads((codex_home / 'auth.json').read_text()) == {'fixture': 'native-test-credential'}
            assert manager.sessions[engine_id].process.returncode is not None
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_named_codex_login_sessions_share_adapters_but_keep_accounts_separate(tmp_path, monkeypatch):
    import httpx
    from fastapi import FastAPI

    import api.engine_login as api
    from engines.core import provider_accounts
    from engines.codex import CodexEngine
    from engines.codex.sdk import CodexSDKEngine
    from services.engine_login import EngineLoginManager

    monkeypatch.setattr(provider_accounts, 'CONFIG_DIR', tmp_path)
    monkeypatch.setenv('CODEX_HOME', str(tmp_path / 'global'))
    for cls in (CodexEngine, CodexSDKEngine):
        monkeypatch.setattr(cls, 'resolve_binary', staticmethod(lambda: '/fixture/codex'))
    monkeypatch.setattr(api, 'create_engine', lambda name: {'codex': CodexEngine, 'codex_sdk': CodexSDKEngine}[name]())
    monkeypatch.setattr(api.config_store, 'get_provider', lambda name: {'id': name, 'auth_kind': 'codex-login'})
    manager = EngineLoginManager()
    monkeypatch.setattr(api, 'login_manager', manager)
    processes = {}

    async def launch(*args, **kwargs):
        path = kwargs['env']['CODEX_HOME']
        assert args[-1] == 'app-server'
        processes[path] = Process()
        return processes[path]

    async def terminate(proc):
        proc.returncode = 0

    monkeypatch.setattr(asyncio, 'create_subprocess_exec', launch)
    monkeypatch.setattr('engines.codex.login.terminate_owned_process', terminate)
    app = FastAPI()
    app.include_router(api.router, prefix='/api/engine')
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            work = await client.post('/api/engine/codex/login?provider_id=prov_work')
            duplicate = await client.post('/api/engine/codex_sdk/login?provider_id=prov_work')
            personal = await client.post('/api/engine/codex/login?provider_id=prov_personal')
            assert work.json()['id'] == duplicate.json()['id'] != personal.json()['id']
            await eventually(lambda: len(processes) == 2)
            assert set(processes) == {str(tmp_path / 'provider-homes' / 'codex' / provider)
                                      for provider in ('prov_work', 'prov_personal')}
            wrong = await client.post('/api/engine/codex/login/cancel?provider_id=prov_personal',
                                      json={'id': work.json()['id']})
            assert wrong.status_code == 409
            assert (await client.post('/api/engine/codex_sdk/login/cancel?provider_id=prov_work',
                                      json={'id': work.json()['id']})).json()['phase'] == 'cancelled'
            assert manager.status(('codex-login', 'prov_personal'))['phase'] != 'cancelled'
    finally:
        await manager.shutdown()
