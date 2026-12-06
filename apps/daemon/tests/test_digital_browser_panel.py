import asyncio
import sys

import psutil

import pytest

from services import digital_browser_panel as browser
from services.digital_browser_panel import BrowserPanel


async def test_takeover_serializes_input_and_agent_calls(monkeypatch):
    panel = BrowserPanel()
    seen = []

    async def send(operation, args):
        seen.append(operation)
        return {}

    monkeypatch.setattr(panel, '_send', send)
    await panel.agent('snapshot', {})
    await panel.view('take', {}, 'viewer')
    with pytest.raises(ValueError):
        await panel.agent('snapshot', {})
    with pytest.raises(ValueError):
        await panel.view('click', {}, 'other')
    await panel.view('click', {}, 'viewer')
    await panel.view('release', {}, 'viewer')
    await panel.agent('snapshot', {})
    assert seen == ['snapshot', 'click', 'snapshot']


async def test_idle_viewer_does_not_keep_control(monkeypatch):
    panel = BrowserPanel()

    async def send(operation, args):
        return {}

    monkeypatch.setattr(panel, '_send', send)
    await panel.view('take', {}, 'viewer')
    panel.expires = asyncio.get_running_loop().time() - 1
    await panel.agent('snapshot', {})
    assert panel.owner is None

async def test_idle_reap_preserves_profile_and_explicit_clear_removes_it(tmp_path, monkeypatch):
    panel = BrowserPanel()
    profile = tmp_path / 'panel-profile'
    profile.mkdir()
    (profile / 'Cookies').write_text('fixture')
    monkeypatch.setattr(panel, '_profile', lambda: profile)
    monkeypatch.setattr(browser, 'CHECK_INTERVAL', .01)
    monkeypatch.setattr(browser, 'IDLE_SECONDS', 0)
    panel.process = await asyncio.create_subprocess_exec(
        sys.executable, '-c', 'import sys; sys.stdin.read()', stdin=asyncio.subprocess.PIPE)
    process = panel.process
    panel.last_url = 'https://example.org/'
    panel.monitor = asyncio.create_task(panel._monitor())
    await asyncio.wait_for(panel.monitor, 3)
    assert process.returncode == 0
    assert (profile / 'Cookies').exists()

    async def restore(operation, args):
        assert operation == 'frame'
        return {'url': 'https://example.org/'}

    monkeypatch.setattr(panel, '_send', restore)
    restored = await panel.view('frame', {}, 'viewer')
    assert restored['url'] == 'https://example.org/'
    await panel.view('clear', {}, 'viewer')
    assert not profile.exists()
    assert not (await panel.view('frame', {}, 'viewer')).get('url')


async def test_resource_budget_reaps_owned_descendants(monkeypatch):
    panel = BrowserPanel()
    monkeypatch.setattr(browser, 'CHECK_INTERVAL', .01)
    monkeypatch.setattr(browser, '_process_usage', lambda process, seen: (browser.MEMORY_LIMIT + 1, 1, seen))
    panel.process = await asyncio.create_subprocess_exec(
        sys.executable, '-c',
        'import subprocess,sys; p=subprocess.Popen([sys.executable,"-c","import time; time.sleep(60)"]); print(p.pid,flush=True); sys.stdin.read()',
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    child = psutil.Process(int(await panel.process.stdout.readline()))
    panel.active_at = asyncio.get_running_loop().time()
    panel.monitor = asyncio.create_task(panel._monitor())
    try:
        await asyncio.wait_for(panel.monitor, 6)
        assert panel.reaped_for_resources
        assert panel.process is None
        assert not child.is_running() or child.status() == psutil.STATUS_ZOMBIE
    finally:
        await panel.close()
        if child.is_running() and child.status() != psutil.STATUS_ZOMBIE:
            child.kill()


async def test_browser_memory_probe_does_not_block_health(monkeypatch):
    from threading import Event
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    entered, release = Event(), Event()
    panel = BrowserPanel()
    monkeypatch.setattr(browser, 'CHECK_INTERVAL', .01)

    def slow_probe(process, seen):
        entered.set()
        release.wait(2)
        return 0, 1, seen

    monkeypatch.setattr(browser, '_process_usage', slow_probe)
    panel.process = await asyncio.create_subprocess_exec(
        sys.executable, '-c', 'import sys; sys.stdin.read()', stdin=asyncio.subprocess.PIPE)
    panel.active_at = asyncio.get_running_loop().time()
    panel.monitor = asyncio.create_task(panel._monitor())
    app = FastAPI()

    @app.get('/health')
    async def health():
        return {'ok': True}

    try:
        assert await asyncio.to_thread(entered.wait, 1)
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            assert (await asyncio.wait_for(client.get('/health'), .3)).json() == {'ok': True}
    finally:
        release.set()
        await panel.close()


async def test_agent_route_rejects_browser_and_other_sessions(monkeypatch):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from api import digital_browser_panel as api
    from api.digital_person import router

    async def identity():
        return 'project', 'main'

    monkeypatch.setattr(api, '_identity', identity)
    app = FastAPI()
    app.include_router(router)
    route = '/api/digital-person/browser/panel/agent'
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        rejected = await client.post('/api/digital-person/browser/panel',
                                     headers={'Origin': 'https://other.example'},
                                     json={'operation': 'frame', 'viewer': 'browser-panel-test'})
        assert rejected.status_code == 403
        payload = {'project': 'project', 'session': 'other', 'operation': 'identify'}
        assert (await client.post(route, json=payload)).status_code == 403
        monkeypatch.setattr(api, 'local_cli_authenticated', lambda request: True)
        assert (await client.post(route, json=payload)).json() == {'shared': False}
        assert (await client.post(route, json={**payload, 'operation': 'snapshot'})).status_code == 403


@pytest.mark.parametrize('bundled', [False, True])
async def test_real_chromium_reuses_login_cookie_and_clears_it(tmp_path, monkeypatch, bundled):
    import os
    from pathlib import Path
    from shutil import which

    cli, executable = (os.environ.get(name) for name in ('PANEL_TEST_MCP', 'PANEL_TEST_CHROME'))
    if not (cli and executable):
        pytest.skip('Set PANEL_TEST_MCP and PANEL_TEST_CHROME for the real browser integration test')
    if bundled:
        monkeypatch.setattr(browser.digital_person_browser, 'BUNDLED_PLAYWRIGHT',
                            Path(cli).parents[2] / 'playwright')
    monkeypatch.setattr(browser.digital_person_browser, 'detect', lambda: {
        'cli': None if bundled else cli, 'node': which('node'), 'browser': executable, 'builtin': bundled,
    })
    panel = BrowserPanel()
    monkeypatch.setattr(panel, '_profile', lambda: Path(tmp_path) / 'profile')

    async def site(reader, writer):
        request = await reader.readuntil(b'\r\n\r\n')
        login = request.startswith(b'GET /login ')
        logged_in = b'signed_in=yes' in request.lower()
        content = b'<button>Signed in</button>' if login or logged_in else b'<button>Sign in</button>'
        writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n'
                     + (b'Set-Cookie: signed_in=yes; Max-Age=3600; Path=/; HttpOnly\r\n' if login else b'')
                     + b'\r\n' + content)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(site, '127.0.0.1', 0)
    base = f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}'
    try:
        await panel.agent('navigate', {'url': base + '/login'})
        frame = await panel.view('frame', {}, 'viewer')
        assert frame['url'] == base + '/login' and frame['image']
        await panel.agent('navigate', {'url': base})
        panel.active_at -= browser.IDLE_SECONDS
        panel.watching_until = 0
        monkeypatch.setattr(browser, 'CHECK_INTERVAL', .05)
        await asyncio.wait_for(panel.monitor, browser.CHECK_INTERVAL + 7)
        assert panel.process is None
        restored = await panel.view('frame', {}, 'viewer')
        assert restored['url'] == base + '/' and restored['image']
        assert 'Signed in' in (await panel.agent('snapshot', {}))['snapshot']
        await panel.view('clear', {}, 'viewer')
        await panel.agent('navigate', {'url': base})
        assert 'Sign in' in (await panel.agent('snapshot', {}))['snapshot']
    finally:
        server.close()
        await server.wait_closed()
        await panel.close()


def test_shared_memory_is_not_counted_once_per_renderer(monkeypatch):
    from types import SimpleNamespace

    class Child:
        def memory_full_info(self):
            return SimpleNamespace(rss=400 * 1024**2, uss=35 * 1024**2)

    children = {Child() for _ in range(6)}
    monkeypatch.setattr(browser, '_snapshot', lambda handle: children)
    monkeypatch.setattr(browser, '_alive', lambda child: True)
    usage, count, observed = browser._process_usage(None, set())
    assert usage == 210 * 1024**2
    assert count == 6
    assert observed == children


async def test_killed_driver_reaps_reparented_worker():
    panel = BrowserPanel()
    panel.process = await asyncio.create_subprocess_exec(
        sys.executable, '-c',
        'import subprocess,sys; p=subprocess.Popen([sys.executable,"-c","import time; time.sleep(60)"]); print(p.pid,flush=True); sys.stdin.read()',
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    child = psutil.Process(int(await panel.process.stdout.readline()))
    try:
        _, _, panel.owned = await asyncio.to_thread(browser._process_usage, panel.process, set())
        assert child in panel.owned
        panel.process.kill()
        async with asyncio.timeout(3):
            while panel.process.returncode is None:
                await asyncio.sleep(.01)
        await panel.close()
        assert not child.is_running() or child.status() == psutil.STATUS_ZOMBIE
    finally:
        await panel.close()
        if child.is_running() and child.status() != psutil.STATUS_ZOMBIE:
            child.kill()
