"""Official Claude login with transient code-paste input in the runtime HOME."""
import asyncio
import json
import sys

import httpx
import pytest
from fastapi import FastAPI


@pytest.fixture
def native(tmp_path, monkeypatch):
    from engines.claude import login as _claude_login
    monkeypatch.setattr(_claude_login, '_revision', 0)
    home = tmp_path / 'sandbox'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(home / '.claude'))
    binary = tmp_path / 'claude'
    binary.write_text(f'#!{sys.executable}\n' + '''
import os, sys, pathlib, time
home = pathlib.Path(os.environ['CLAUDE_CONFIG_DIR'])
if sys.argv[1:] == ['auth', 'status']:
    sys.exit(0 if (home / '.credentials.json').exists() else 1)
assert sys.argv[1:] == ['auth', 'login']
if os.environ.get('LOGIN_FIXTURE') == 'hang': time.sleep(30)
url = 'https://claude.ai/oauth/authorize?state=fixture'
if os.environ.get('LOGIN_FIXTURE') == 'evil': url = 'https://claude.ai.evil.invalid/oauth/authorize'
sys.stdout.write("If the browser didn't open, visit: " + url + '\\nPaste code here if prompted > ')
sys.stdout.flush()
code = sys.stdin.readline().strip()
if code != 'test-code#fixture':
    print('private failure: ' + code, flush=True)
    sys.exit(1)
home.mkdir(exist_ok=True)
(home / '.credentials.json').write_text('native fixture credential')
print('Login successful.', flush=True)
''')
    binary.chmod(0o700)
    return binary, home / '.claude'


async def phase(manager, engine_id, expected):
    async with asyncio.timeout(3):
        while True:
            state = manager.status(engine_id)
            if state and state['phase'] == expected:
                return state
            await asyncio.sleep(.01)


@pytest.mark.asyncio
@pytest.mark.parametrize('engine_id,module,name', [
    ('claude', 'claude.cli', 'ClaudeCodeEngine'),
    ('claude_agent_sdk', 'claude.sdk', 'ClaudeAgentSDKEngine'),
])
async def test_native_login_api_pastes_code_and_shares_credentials(native, monkeypatch, engine_id, module, name):
    from importlib import import_module
    import api.engine_login as api
    from services.engine_login import EngineLoginManager
    from services.config import config_store
    from engines.claude import login as _claude_login
    engine_type = getattr(import_module(f'engines.{module}'), name)
    binary, home = native
    monkeypatch.setattr(engine_type, 'resolve_binary', staticmethod(lambda: str(binary)))
    monkeypatch.setattr(api, 'create_engine', lambda _: engine_type())
    manager = EngineLoginManager()
    monkeypatch.setattr(api, 'login_manager', manager)
    cleared = []
    monkeypatch.setattr(config_store, 'clear_engine_models', cleared.append)
    monkeypatch.setattr(config_store, 'set_engine_verified', lambda *_: None)
    revision = _claude_login.runtime_env()
    app = FastAPI(); app.include_router(api.router, prefix='/api/engine')
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            url = f'/api/engine/{engine_id}/login'
            assert (await client.get(url)).json()['authenticated'] is False
            response = await client.post(url)
            assert response.status_code == 200
            state = await phase(manager, engine_id, 'waiting_code')
            assert state['authorization_url'].startswith('https://claude.ai/')
            assert not (home / '.credentials.json').exists()
            assert (await client.post(url)).json()['id'] == state['id']
            response = await client.post(url + '/code', json={'id': state['id'], 'code': 'test-code#fixture'})
            assert response.status_code == 200
            await phase(manager, engine_id, 'succeeded')
            result = await client.get(url)
            assert result.json()['authenticated'] is True
            assert 'test-code' not in result.text and 'native fixture credential' not in result.text
            assert (home / '.credentials.json').read_text() == 'native fixture credential'
            assert cleared == ['claude', 'claude_agent_sdk']
            assert revision != _claude_login.runtime_env()
            assert manager.sessions[engine_id].process.returncode is not None
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_slow_native_auth_status_keeps_health_responsive(native, monkeypatch):
    import time
    import subprocess
    import api.engine_login as api
    from engines.claude.cli import ClaudeCodeEngine
    from services.engine_login import EngineLoginManager
    binary, _ = native
    monkeypatch.setattr(ClaudeCodeEngine, 'resolve_binary', staticmethod(lambda: str(binary)))
    monkeypatch.setattr(api, 'create_engine', lambda _: ClaudeCodeEngine())
    monkeypatch.setattr(api, 'login_manager', EngineLoginManager())
    real_run = subprocess.run
    def slow(*args, **kwargs):
        time.sleep(.2)
        return real_run(*args, **kwargs)
    monkeypatch.setattr(subprocess, 'run', slow)
    app = FastAPI(); app.include_router(api.router, prefix='/api/engine')
    @app.get('/health')
    async def health(): return {'ok': True}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        pending = asyncio.create_task(client.get('/api/engine/claude/login'))
        await asyncio.sleep(.02)
        assert (await asyncio.wait_for(client.get('/health'), .1)).status_code == 200
        assert (await pending).json()['authenticated'] is False


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['cancel', 'timeout', 'failure', 'evil'])
async def test_native_login_cleans_up_and_never_exposes_secret(native, monkeypatch, outcome):
    from engines.claude.login import ClaudeLogin
    from services.engine_login import EngineLoginManager
    from types import SimpleNamespace
    binary, _ = native
    if outcome in ('timeout', 'evil'):
        monkeypatch.setenv('LOGIN_FIXTURE', 'hang' if outcome == 'timeout' else 'evil')
    manager = EngineLoginManager()
    engine = SimpleNamespace(SUPPORTS_LOGIN=True, create_login_session=lambda: ClaudeLogin(str(binary), timeout=.2))
    try:
        state = await manager.start('claude', engine)
        if outcome in ('cancel', 'failure'):
            await phase(manager, 'claude', 'waiting_code')
            with pytest.raises(ValueError):
                await manager.submit('claude', state['id'], 'invalid\ncode')
            if outcome == 'cancel':
                await manager.cancel('claude', state['id'])
                await phase(manager, 'claude', 'cancelled')
            else:
                await manager.submit('claude', state['id'], 'private-secret#fixture')
                await phase(manager, 'claude', 'failed')
        else:
            await phase(manager, 'claude', 'failed')
        result = manager.status('claude')
        assert 'private-secret' not in json.dumps(result)
        assert result['authorization_url'] is None
        assert manager.sessions['claude'].process.returncode is not None
    finally:
        await manager.shutdown()
