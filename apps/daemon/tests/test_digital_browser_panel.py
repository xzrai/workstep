import asyncio
import sys

import psutil

import pytest

from services import digital_browser_panel as browser
from services.digital_browser_panel import BrowserPanel


async def test_takeover_serializes_input_and_agent_calls(monkeypatch):
    panel = BrowserPanel()
    seen = []

    async def send(operation, args, scope=None):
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


async def test_session_tabs_run_in_parallel_and_takeover_is_local(monkeypatch):
    panel = BrowserPanel()
    first = ('project', 'first')
    second = ('project', 'second')
    first_started = asyncio.Event()
    second_started = asyncio.Event()

    async def send(operation, args, scope=None):
        if scope == first:
            first_started.set()
            await asyncio.wait_for(second_started.wait(), 1)
        elif scope == second:
            second_started.set()
            await asyncio.wait_for(first_started.wait(), 1)
        return {'url': args['url']}

    monkeypatch.setattr(panel, '_send', send)
    results = await asyncio.gather(
        panel.agent('navigate', {'url': 'https://a.example/'}, scope=first),
        panel.agent('navigate', {'url': 'https://b.example/'}, scope=second),
    )
    assert [result['url'] for result in results] == ['https://a.example/', 'https://b.example/']
    await panel.view('take', {}, 'viewer', scope=first)
    with pytest.raises(ValueError, match='taken control'):
        await panel.agent('snapshot', {}, scope=first)
    assert await panel.agent('navigate', {'url': 'https://b.example/'}, scope=second) == {
        'url': 'https://b.example/',
    }


async def test_manual_tabs_share_session_scope_and_global_capacity():
    panel = BrowserPanel()
    first = ('project', 'first')
    second = ('project', 'second')
    tabs = [await panel.view('new_tab', {}, 'viewer', scope=first) for _ in range(browser.TAB_LIMIT - 2)]
    tab_id = tabs[0]['tab_id']
    assert [tab['id'] for tab in (await panel.view('frame', {}, 'viewer', scope=first))['tabs']] == [
        '', *(tab['tab_id'] for tab in tabs),
    ]
    assert (await panel.view('frame', {}, 'viewer', scope=second))['tabs'] == [{'id': '', 'label': ''}]
    with pytest.raises(ValueError, match='tab limit'):
        await panel.view('new_tab', {}, 'viewer', scope=second)
    with pytest.raises(ValueError, match='closed'):
        await panel.view('take', {}, 'viewer', scope=second, tab_id=tab_id)
    await panel.view('take', {}, 'viewer', scope=first, tab_id=tab_id)
    with pytest.raises(ValueError, match='in use'):
        await panel.view('close_tab', {}, 'other', scope=first, tab_id=tab_id)
    await panel.view('close_tab', {}, 'viewer', scope=first, tab_id=tab_id)
    assert (await panel.view('new_tab', {}, 'viewer', scope=first))['tab_id'] != tab_id


async def test_close_tab_waits_for_preview_and_does_not_reopen_it(monkeypatch):
    panel = BrowserPanel()
    tab_id = (await panel.view('new_tab', {}, 'viewer'))['tab_id']
    key = (None, tab_id)
    panel.tabs[key].opened = True
    started = asyncio.Event()
    finish = asyncio.Event()

    async def send(operation, args, scope=None):
        assert operation == 'frame' and scope == key
        started.set()
        await finish.wait()
        return {'image': 'frame'}

    async def exchange(scope, operation, args):
        assert scope == key and operation == 'close'
        return {}

    monkeypatch.setattr(panel, '_send', send)
    monkeypatch.setattr(panel, '_exchange', exchange)
    poll = asyncio.create_task(panel.view('frame', {}, 'viewer', tab_id=tab_id))
    await started.wait()
    close = asyncio.create_task(panel.view('close_tab', {}, 'viewer', tab_id=tab_id))
    await asyncio.sleep(0)
    late_poll = asyncio.create_task(panel.view('frame', {}, 'viewer', tab_id=tab_id))
    finish.set()
    await poll
    assert (await close)['tabs'] == [{'id': '', 'label': ''}]
    assert 'image' not in await late_poll
    assert key not in panel.tabs


async def test_empty_takeover_releases_slot_without_starting_chromium():
    panel = BrowserPanel()
    for number in range(browser.TAB_LIMIT * 2):
        scope = ('project', str(number))
        await panel.view('take', {}, 'viewer', scope=scope)
        await panel.view('release', {}, 'viewer', scope=scope)
    assert list(panel.tabs) == [None]
    assert panel.process is None


async def test_single_tab_timeout_leaves_other_tabs_and_driver_running(monkeypatch):
    panel = BrowserPanel()
    failing = ('project', 'slow')
    healthy = ('project', 'healthy')
    process = object()
    panel.process = process
    calls = []

    async def start():
        pass

    async def exchange(scope, operation, args, resume_url=''):
        calls.append((scope, operation))
        if scope == failing and len(calls) == 1:
            raise TimeoutError
        return {}

    monkeypatch.setattr(panel, '_start', start)
    monkeypatch.setattr(panel, '_exchange', exchange)
    with pytest.raises(TimeoutError):
        await panel.agent('snapshot', {}, scope=failing)
    assert panel.process is process
    await panel.agent('snapshot', {}, scope=healthy)
    await panel.agent('snapshot', {}, scope=failing)
    assert calls == [(failing, 'snapshot'), (healthy, 'snapshot'),
                     (failing, 'close'), (failing, 'snapshot')]


async def test_queued_agent_request_checks_access_after_waiting_for_tab(monkeypatch):
    panel = BrowserPanel()
    tab = panel.tabs[None]

    async def send(*args):
        pytest.fail('A revoked browser request must not reach Chromium')

    async def check_access():
        assert tab.lock.locked()
        raise PermissionError('Browser permission revoked')

    monkeypatch.setattr(panel, '_send', send)
    async with tab.lock:
        pending = asyncio.create_task(panel.agent('snapshot', {}, check_access=check_access))
        await asyncio.sleep(0)
        assert not pending.done()
    with pytest.raises(PermissionError, match='revoked'):
        await pending


async def test_resource_recovery_eviction_prefers_background_tab(monkeypatch):
    panel = BrowserPanel()
    now = asyncio.get_running_loop().time()
    kept = ('project', 'visible')
    removed = ('project', 'background')
    panel._tab(kept).watching_until = now + 60
    panel._tab(removed).opened = True
    panel.tabs[removed].last_url = 'https://example.test/'
    closed = []

    async def exchange(scope, operation, args):
        closed.append((scope, operation))
        return {}

    monkeypatch.setattr(panel, '_exchange', exchange)
    assert await panel._relieve_pressure(now)
    assert closed == [(removed, 'close')]
    assert kept in panel.tabs and removed not in panel.tabs
    assert panel.recent_urls[removed] == 'https://example.test/'


async def test_active_pressure_prefers_measured_heavy_tab_even_if_navigated_earlier(monkeypatch):
    panel = BrowserPanel()
    working = ('project', 'working')
    heavy = ('project', 'heavy')
    now = asyncio.get_running_loop().time()
    for scope, navigated_at in ((working, now - 1), (heavy, now - 2)):
        tab = panel._tab(scope)
        tab.opened = True
        tab.last_url = 'https://example.test/' + scope[1]
        tab.navigated_at = navigated_at
        tab.watching_until = now + 60
        tab.owner = scope[1]
        tab.expires = now + 60

    async def exchange(scope, operation, args):
        if operation == 'estimate_usage':
            return {'bytes': 320 * 1024**2 if scope == heavy else 8 * 1024**2}
        assert (scope, operation) == (heavy, 'close')
        return {}

    monkeypatch.setattr(panel, '_exchange', exchange)
    assert await panel._relieve_pressure(now)
    assert panel.tabs[working].opened
    frame = await panel.view('frame', {}, 'heavy', scope=heavy)
    assert frame['resource_limit'] and not frame.get('image')
    assert not panel.tabs[heavy].opened
    assert panel.tabs[working].owner == 'working'


async def test_idle_viewer_does_not_keep_control(monkeypatch):
    panel = BrowserPanel()

    async def send(operation, args, scope=None):
        return {}

    monkeypatch.setattr(panel, '_send', send)
    await panel.view('take', {}, 'viewer')
    panel.tabs[None].expires = asyncio.get_running_loop().time() - 1
    await panel.agent('snapshot', {})
    assert panel.tabs[None].owner is None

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
    panel.tabs[None].last_url = 'https://example.org/'
    panel.monitor = asyncio.create_task(panel._monitor())
    await asyncio.wait_for(panel.monitor, 3)
    assert process.returncode == 0
    assert (profile / 'Cookies').exists()

    async def restore(operation, args, scope=None):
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


async def test_agent_route_requires_session_selection_and_project_match(monkeypatch):
    from fastapi import FastAPI, HTTPException
    from httpx import ASGITransport, AsyncClient
    from api import digital_browser_panel as api
    from api.digital_person import router

    async def scope(project, session):
        if project != 'project':
            raise HTTPException(404, 'Chat session not found')
        return project, session

    async def agent(operation, args, *, scope, check_access):
        await check_access()
        return {'scope': scope}

    async def view(operation, args, viewer, *, scope, tab_id):
        return {'scope': scope}

    monkeypatch.setattr(api, '_session_scope', scope)
    monkeypatch.setattr(api, '_selected_browser', lambda project, session: session in ('ordinary', 'main'))
    monkeypatch.setattr(api.browser_panel, 'agent', agent)
    monkeypatch.setattr(api.browser_panel, 'view', view)
    app = FastAPI()
    app.include_router(router)
    panel_route = '/api/digital-person/browser/panel'
    route = panel_route + '/agent'
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        rejected = await client.post(panel_route, headers={'Origin': 'https://other.example'},
                                     json={'operation': 'frame', 'viewer': 'browser-panel-test'})
        assert rejected.status_code == 403
        payload = {'project': 'project', 'session': 'ordinary', 'operation': 'identify'}
        assert (await client.post(route, json=payload)).status_code == 403
        monkeypatch.setattr(api, 'local_cli_authenticated', lambda request: True)
        assert (await client.post(route, json=payload)).json() == {'shared': True}
        assert (await client.post(route, json={**payload, 'session': 'unselected'})).json() == {'shared': False}
        assert (await client.post(route, json={**payload, 'project': 'wrong'})).status_code == 404
        for session in ('main', 'ordinary'):
            agent_payload = {**payload, 'session': session, 'operation': 'snapshot'}
            response = await client.post(route, json=agent_payload)
            assert response.json() == {'scope': ['project', session]}
            viewer_payload = {**agent_payload, 'operation': 'frame', 'viewer': 'browser-panel-test'}
            assert (await client.post(panel_route, json=viewer_payload)).json() == response.json()
        assert (await client.post(route, json={**payload, 'session': 'unselected', 'operation': 'snapshot'})).status_code == 403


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

    arrivals = set()
    both_tabs = asyncio.Event()

    async def site(reader, writer):
        request = await reader.readuntil(b'\r\n\r\n')
        path = request.split(b' ', 2)[1]
        if path in (b'/first', b'/second'):
            arrivals.add(path)
            if len(arrivals) == 2:
                both_tabs.set()
            await asyncio.wait_for(both_tabs.wait(), 3)
        login = request.startswith(b'GET /login ')
        logged_in = b'signed_in=yes' in request.lower()
        content = b'<button>Signed in</button>' if login or logged_in else b'<button>Sign in</button>'
        writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n'
                     + (b'Set-Cookie: signed_in=yes; Max-Age=3600; Path=/; HttpOnly\r\n' if login else b'')
                     + b'\r\n' + (b'<title>First page</title>' if path == b'/first' else b'<title>Second page</title>' if path == b'/second' else b'') + content)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(site, '127.0.0.1', 0)
    base = f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}'
    try:
        first = ('project', 'first')
        second = ('project', 'second')
        await asyncio.gather(
            panel.agent('navigate', {'url': base + '/first'}, scope=first),
            panel.agent('navigate', {'url': base + '/second'}, scope=second),
        )
        await panel.view('take', {}, 'first-viewer', scope=first)
        frame_a, page_b = await asyncio.gather(
            panel.view('frame', {}, 'first-viewer', scope=first),
            panel.agent('snapshot', {}, scope=second),
        )
        assert frame_a['controlling'] and frame_a['url'] == base + '/first'
        assert frame_a['tabs'][0] == {'id': '', 'label': base + '/first', 'title': 'First page'}
        assert page_b['url'] == base + '/second'
        await panel.view('navigate', {'url': base + '/changed'}, 'first-viewer', scope=first)
        changed = await panel.view('frame', {}, 'first-viewer', scope=first)
        assert changed['can_go_back'] and not changed['can_go_forward']
        assert changed['tabs'][0] == {'id': '', 'label': base + '/changed'}
        await panel.view('back', {}, 'first-viewer', scope=first)
        previous = await panel.view('frame', {}, 'first-viewer', scope=first)
        assert previous['url'] == base + '/first' and previous['can_go_forward']
        await panel.view('forward', {}, 'first-viewer', scope=first)
        assert (await panel.view('frame', {}, 'first-viewer', scope=first))['url'] == base + '/changed'
        extra = (await panel.view('new_tab', {}, 'first-viewer', scope=first))['tab_id']
        await panel.view('take', {}, 'first-viewer', scope=first, tab_id=extra)
        await panel.view('navigate', {'url': base + '/extra'}, 'first-viewer', scope=first, tab_id=extra)
        extra_frame = await panel.view('frame', {}, 'first-viewer', scope=first, tab_id=extra)
        assert extra_frame['url'] == base + '/extra' and not extra_frame['can_go_forward']
        await panel.view('close_tab', {}, 'first-viewer', scope=first, tab_id=extra)
        with pytest.raises(ValueError, match='page changed'):
            await panel.view('click', {'x': .1, 'y': .1, 'frame_version': frame_a['frame_version']},
                             'first-viewer', scope=first)
        assert (await panel.agent('snapshot', {}, scope=second))['url'] == base + '/second'
        sized = await panel.view('frame', {'viewport_width': 640, 'viewport_height': 950},
                                 'first-viewer', scope=first)
        assert (sized['width'], sized['height']) == (640, 950)
        observed = await panel.view('frame', {'viewport_width': 500, 'viewport_height': 500},
                                    'observer', scope=first)
        assert (observed['width'], observed['height']) == (640, 950)
        await panel.view('close_tab', {}, 'first-viewer', scope=first)
        blank = await panel.view('frame', {}, 'first-viewer', scope=first)
        assert not blank.get('image') and blank['tabs'] == [{'id': '', 'label': ''}]
        await panel.view('take', {}, 'first-viewer', scope=first)
        await panel.view('navigate', {'url': base + '/changed'}, 'first-viewer', scope=first)
        assert not (await panel.view('frame', {}, 'first-viewer', scope=first))['can_go_back']
        await panel.view('release', {}, 'first-viewer', scope=first)
        await panel.agent('navigate', {'url': base + '/login'})
        frame = await panel.view('frame', {}, 'viewer')
        assert frame['url'] == base + '/login' and frame['image']
        await panel.agent('navigate', {'url': base})
        panel.active_at -= browser.IDLE_SECONDS
        panel.tabs[None].watching_until = 0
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
