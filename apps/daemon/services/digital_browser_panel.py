"""Manage independent session tabs in one Chromium profile."""
import asyncio
import json
import logging
import shutil
from contextlib import asynccontextmanager
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

import psutil

from engines.core.process_cleanup import (
    _alive, _snapshot, close_subprocess, finish_cleanup, terminate_owned_process,
)
from engines.core.stream_lines import ChunkedLineReader
from services import digital_person_browser

MESSAGE_LIMIT = 2_000_000
IDLE_SECONDS = 300
FRAME_INTEREST_SECONDS = 5
CONTROL_SECONDS = 10
MEMORY_LIMIT = 768 * 1024**2
PROCESS_LIMIT = 32
TAB_LIMIT = 8
RECENT_TAB_LIMIT = 64
CHECK_INTERVAL = 5
logger = logging.getLogger(__name__)


def chat_session_exists(project_id: str, session_id: str) -> bool:
    """Whether a chat session row exists for the project (DB work unit)."""
    from models.chat_session import ChatSession

    return ChatSession.select().where(
        ChatSession.id == session_id, ChatSession.project_id == project_id,
    ).exists()


def _process_usage(process, previously_seen):
    # Keep identities of live descendants even if their parent was killed and
    # the OS has reparented them before the next cleanup.
    owned = set(previously_seen) | set(_snapshot(process))
    owned = {child for child in owned if _alive(child)}
    memory = 0
    fallback = 0
    for child in owned:
        try:
            info = child.memory_full_info()
            # PSS apportions shared pages on Linux. Where only USS is
            # available, it measures the process's private allocation.
            measured = getattr(info, 'pss', getattr(info, 'uss', None))
            if measured is None:
                fallback = max(fallback, info.rss)
            else:
                memory += measured
        except psutil.AccessDenied:
            try:
                fallback = max(fallback, child.memory_info().rss)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        except psutil.NoSuchProcess:
            pass
    return max(memory, fallback), len(owned), owned


@dataclass
class BrowserTab:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    owner: str | None = None
    expires: float = 0
    active_at: float = 0
    watching_until: float = 0
    frames: dict = field(default_factory=dict)
    last_url: str = ''
    title: str = ''
    frame_at: float = 0
    opened: bool = False
    retiring: bool = False
    navigated_at: float = 0
    reclaimed: bool = False
    users: int = 0


class BrowserPanel:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.tabs = {None: BrowserTab()}
        self.recent_urls = OrderedDict()
        self.process = None
        self.responses = None
        self.pending = {}
        self.request_id = 0
        self.owned = set()
        self.monitor = None
        self.active_at = 0
        self.backoff_until = 0
        self.reaped_for_resources = False

    def _tab(self, scope, create=True):
        tab = self.tabs.get(scope)
        if tab is None and create:
            if len(self.tabs) >= TAB_LIMIT:
                raise ValueError('Browser tab limit reached. Wait for an inactive tab to be released.')
            tab = self.tabs[scope] = BrowserTab(last_url=self.recent_urls.pop(scope, ''), active_at=asyncio.get_running_loop().time())
        return tab

    def _idle_tabs(self, now):
        return [scope for scope, tab in self.tabs.items()
                if scope is not None and not tab.users and now >= tab.watching_until
                and now - tab.active_at >= IDLE_SECONDS]

    def _retire(self, scope, *, remember=True):
        tab = self.tabs.pop(scope)
        if remember and tab.last_url:
            self.recent_urls[scope] = tab.last_url
            if len(self.recent_urls) > RECENT_TAB_LIMIT:
                self.recent_urls.popitem(last=False)

    @asynccontextmanager
    async def _use_tab(self, scope, operation, *, manual=False):
        async with self.lock:
            now = asyncio.get_running_loop().time()
            if self.process is None:
                self._retire_idle_tabs(now)
            create = operation not in ('frame', 'release', 'close_tab') or (
                operation == 'frame' and scope in self.recent_urls and len(self.tabs) < TAB_LIMIT
            )
            tab = self._tab(scope, create=create and (
                not manual or scope in self.recent_urls
            ))
            if tab is not None:
                tab.users += 1
        if tab is None:
            yield None
            return
        try:
            async with tab.lock:
                yield tab if self.tabs.get(scope) is tab else None
        finally:
            tab.users -= 1
            if (scope is not None and not manual and not tab.users and not tab.owner
                    and not tab.opened and not tab.last_url and not tab.retiring
                    and self.tabs.get(scope) is tab):
                self.tabs.pop(scope)

    async def _close_tab(self, scope, *, remember=True):
        tab = self.tabs[scope]
        if tab.opened or tab.retiring:
            result = await self._exchange(scope, 'close', {})
            if not isinstance(result, dict) or 'error' in result:
                raise OSError('Could not retire browser tab')
        self._retire(scope, remember=remember)

    async def _relieve_pressure(self, now):
        candidates = [(scope, tab) for scope, tab in self.tabs.items()
                      if (tab.opened or tab.retiring) and not tab.users]
        background = [(scope, tab) for scope, tab in candidates
                      if scope is not None and now >= tab.watching_until
                      and (tab.owner is None or now >= tab.expires)]
        try:
            if background:
                scope, _ = min(background, key=lambda entry: entry[1].active_at)
                await self._close_tab(scope)
                return True
            if len(candidates) < 2:
                return False
            async def measure(scope):
                try:
                    async with asyncio.timeout(2):
                        result = await self._exchange(scope, 'estimate_usage', {})
                    size = result.get('bytes') if isinstance(result, dict) else None
                    return size if type(size) is int and size > 0 else None
                except (OSError, TimeoutError):
                    return None

            sizes = await asyncio.gather(*(measure(scope) for scope, _ in candidates))
            # A JS heap estimate omits some renderer memory. Fall back to
            # navigation order when the browser cannot compare all candidates.
            if all(size is not None for size in sizes) and len(set(sizes)) > 1:
                index = max(range(len(sizes)), key=lambda i: (sizes[i], candidates[i][1].navigated_at))
                scope, tab = candidates[index]
            else:
                scope, tab = max(candidates, key=lambda entry: entry[1].navigated_at)
            if await self._exchange(scope, 'close', {}) != {}:
                return False
            tab.opened = False
            tab.retiring = False
            tab.frames = {}
            tab.reclaimed = True
            logger.warning('Browser reclaimed an active tab after exceeding its resource budget; tab estimates (MiB): %s',
                           [round(size / 1024**2) if size is not None else None for size in sizes])
        except (OSError, TimeoutError):
            return False
        return True

    def _retire_idle_tabs(self, now):
        for scope in self._idle_tabs(now):
            self._retire(scope)

    def _profile(self):
        return digital_person_browser.directory() / 'panel-profile'

    async def _read_responses(self, stdout):
        reader = ChunkedLineReader(stdout, max_line_bytes=MESSAGE_LIMIT)
        try:
            while line := await reader.readline():
                request_id, result = json.loads(line)
                future = self.pending.get(request_id)
                if future and not future.done():
                    future.set_result(result)
        except (OSError, ValueError, TypeError):
            logger.warning('Invalid browser driver response')
        finally:
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(OSError('Browser process disconnected'))

    async def _start(self):
        if self.process and self.process.returncode is None and self.responses and not self.responses.done():
            return
        now = asyncio.get_running_loop().time()
        if now < self.backoff_until:
            raise ValueError('Browser is cooling down after exceeding its resource budget')
        if self.process is not None:
            await self._close()
        found = await asyncio.to_thread(digital_person_browser.detect)
        driver = str(digital_person_browser.BUNDLED_PLAYWRIGHT) if found.get('builtin') else found['cli']
        if not found['node'] or not found['browser'] or not driver:
            raise ValueError('Browser components are missing')

        async def spawn():
            self.process = await asyncio.create_subprocess_exec(
                found['node'], str(Path(__file__).with_suffix('.cjs')), str(driver),
                str(found['browser']), str(self._profile()), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )

        try:
            await finish_cleanup(spawn())
        except asyncio.CancelledError:
            await finish_cleanup(self._close())
            raise
        self.responses = asyncio.create_task(self._read_responses(self.process.stdout))
        self.active_at = now
        self.reaped_for_resources = False
        if self.monitor is None or self.monitor.done():
            self.monitor = asyncio.create_task(self._monitor(), name='digital-browser-panel-monitor')

    async def _exchange(self, scope, operation, args, resume_url=''):
        self.request_id += 1
        request_id = self.request_id
        future = self.pending[request_id] = asyncio.get_running_loop().create_future()
        process = self.process
        try:
            async with asyncio.timeout(22):
                process.stdin.write(json.dumps([request_id, scope, operation, args, resume_url]).encode() + b'\n')
                await process.stdin.drain()
                return await future
        finally:
            self.pending.pop(request_id, None)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                future.exception()

    async def _send(self, operation, args, scope=None):
        tab = self.tabs[scope]
        now = asyncio.get_running_loop().time()
        if (operation == 'frame' and tab.frames and now - tab.frame_at < .35
                and self.process and self.process.returncode is None
                and all(not args.get(field) or args[field] == tab.frames.get(axis)
                        for field, axis in (('viewport_width', 'width'), ('viewport_height', 'height')))):
            return tab.frames
        async with self.lock:
            await self._start()
            process = self.process
        if tab.retiring:
            if await finish_cleanup(self._exchange(scope, 'close', {})) != {}:
                raise OSError('Could not reset browser tab')
            tab.opened = False
            tab.retiring = False
        resume_url = tab.last_url if not tab.opened and operation != 'navigate' else ''
        if tab.reclaimed and operation != 'navigate':
            raise ValueError('This tab was closed to free browser resources. Open a page to continue.')
        try:
            result = await finish_cleanup(self._exchange(scope, operation, args, resume_url))
            if not isinstance(result, dict):
                raise OSError('Invalid browser process response')
        except (TimeoutError, asyncio.CancelledError):
            tab.frames = {}
            tab.retiring = True
            raise
        except OSError:
            async with self.lock:
                if self.process is process:
                    await self._close()
            raise
        if operation == 'frame' and result.get('transient_frame'):
            return {**tab.frames, 'frame_pending': True}
        tab.opened = result.get('opened', True)
        if 'error' in result:
            tab.frames = {}
            raise ValueError(result['error'])
        url = result.get('url', '')
        if operation == 'navigate':
            tab.reclaimed = False
        if url and (url != tab.last_url or operation == 'navigate'):
            tab.title = ''
        if url.startswith(('http://', 'https://')):
            if url != tab.last_url or operation == 'navigate':
                tab.navigated_at = asyncio.get_running_loop().time()
            tab.last_url = url
            if operation == 'frame':
                tab.title = result.get('title', '')
        elif url == 'about:blank':
            tab.last_url = ''
        if operation == 'frame':
            tab.frames, tab.frame_at = result, now
        else:
            self.active_at = tab.active_at = now
            tab.frames = {}
        return result

    async def _monitor(self):
        try:
            while True:
                await asyncio.sleep(CHECK_INTERVAL)
                async with self.lock:
                    if self.process is None:
                        return
                    now = asyncio.get_running_loop().time()
                    idle = not any(tab.users or now < tab.watching_until
                                   for tab in self.tabs.values()) and now - self.active_at >= IDLE_SECONDS
                    if self.process.returncode is not None or idle:
                        await self._close()
                        return
                    for scope in self._idle_tabs(now):
                        try:
                            await self._close_tab(scope)
                        except (OSError, TimeoutError):
                            logger.warning('Could not release an idle browser tab')
                    try:
                        usage, count, self.owned = await asyncio.to_thread(_process_usage, self.process, self.owned)
                    except (OSError, psutil.Error) as exc:
                        logger.warning('Unable to inspect browser processes (%s)', type(exc).__name__)
                        continue
                    if usage > MEMORY_LIMIT or count > PROCESS_LIMIT:
                        if await self._relieve_pressure(now):
                            continue
                        self.reaped_for_resources = True
                        self.backoff_until = now + 15
                        logger.warning('Browser closed after exceeding its resource budget')
                        await self._close()
                        return
        except (OSError, TimeoutError, RuntimeError, psutil.Error) as exc:
            logger.warning('Browser supervisor stopped (%s)', type(exc).__name__)
            async with self.lock:
                await self._close()

    async def _close(self):
        process, self.process = self.process, None
        responses, self.responses = self.responses, None
        if responses:
            responses.cancel()
            await asyncio.gather(responses, return_exceptions=True)
        for tab in self.tabs.values():
            tab.frames = {}
            tab.opened = False
            tab.retiring = False
        if process:
            known, self.owned = self.owned, set()

            async def reap():
                if process.returncode is not None:
                    # Descendants can still hold the driver's stdio pipes open.
                    await terminate_owned_process(process, snapshot=list(known))
                    return
                try:
                    await close_subprocess(process, close_stdin=True)
                except TimeoutError:
                    if not known:
                        raise
                    await terminate_owned_process(process, snapshot=list(known))
                else:
                    if known:
                        await terminate_owned_process(process, snapshot=list(known))

            await finish_cleanup(reap())

    @staticmethod
    def _remove_profile(profile):
        try:
            shutil.rmtree(profile)
        except FileNotFoundError:
            pass

    async def _clear_data(self):
        await asyncio.to_thread(self._remove_profile, self._profile())
        self.tabs = {None: BrowserTab()}
        self.recent_urls.clear()
        self.reaped_for_resources = False
        self.backoff_until = 0

    async def close(self):
        async with self.lock:
            await self._close()
            if self.monitor is not None:
                self.monitor.cancel()
                await asyncio.gather(self.monitor, return_exceptions=True)
                self.monitor = None

    @staticmethod
    def _expire_control(tab, now):
        if tab.expires <= now:
            tab.owner = None

    async def agent(self, operation, args, *, scope=None, check_access=None):
        async with self._use_tab(scope, operation) as tab:
            if check_access is not None:
                await check_access()
            now = asyncio.get_running_loop().time()
            self._expire_control(tab, now)
            if tab.owner:
                raise ValueError('The user has taken control of the browser. Wait until control is released.')
            tab.active_at = now
            return await self._send(operation, args, scope)

    def _tab_list(self, scope):
        def entry(tab_id, key):
            tab = self.tabs.get(key)
            label = tab.last_url if tab else self.recent_urls.get(key, '')
            item = {'id': tab_id, 'label': label}
            if tab and tab.title:
                item['title'] = tab.title
            return item

        tabs = [entry('', scope)]
        for key in self.tabs:
            if key is not None and key[0] == scope:
                tabs.append(entry(key[1], key))
        for key, url in self.recent_urls.items():
            if key is not None and key[0] == scope:
                tabs.append({'id': key[1], 'label': url})
        return tabs

    async def _change_tabs(self, operation, scope, tab_id, viewer, now):
        if operation == 'new_tab':
            async with self.lock:
                if self.process is None:
                    self._retire_idle_tabs(now)
                # Keep the session's primary page available alongside its extra tabs.
                if len(self.tabs) + (scope not in self.tabs) >= TAB_LIMIT:
                    raise ValueError('Browser tab limit reached. Wait for an inactive tab to be released.')
                self._tab(scope)
                tab_id = uuid4().hex
                self._tab((scope, tab_id))
                return {'tab_id': tab_id, 'tabs': self._tab_list(scope)}
        key = (scope, tab_id) if tab_id else scope
        async with self._use_tab(key, 'close_tab', manual=bool(tab_id)) as tab:
            async with self.lock:
                if tab is not None:
                    self._expire_control(tab, asyncio.get_running_loop().time())
                    if tab.owner and tab.owner != viewer:
                        raise ValueError('The browser tab is in use')
                    await finish_cleanup(self._close_tab(key, remember=False))
                self.recent_urls.pop(key, None)
                return {'tabs': self._tab_list(scope)}

    async def view(self, operation, args, viewer, *, scope=None, tab_id=''):
        now = asyncio.get_running_loop().time()
        if operation == 'clear':
            async with self.lock:
                for tab in self.tabs.values():
                    self._expire_control(tab, now)
                    if tab.users or (tab.owner and tab.owner != viewer):
                        raise ValueError('The browser is in use')
                await self._close()
                await finish_cleanup(self._clear_data())
                return {}
        if operation in ('new_tab', 'close_tab'):
            return await self._change_tabs(operation, scope, tab_id, viewer, now)
        key = (scope, tab_id) if tab_id else scope
        async with self._use_tab(key, operation, manual=bool(tab_id)) as tab:
            if tab is None:
                if operation == 'release':
                    return {}
                if operation != 'frame':
                    raise ValueError('This browser tab is closed or unavailable')
                return {'available': len(self.tabs) < TAB_LIMIT,
                        'tab_limit': len(self.tabs) >= TAB_LIMIT, 'tabs': self._tab_list(scope),
                        'adaptive_viewport': True}
            now = asyncio.get_running_loop().time()
            self._expire_control(tab, now)
            if operation == 'release':
                if tab.owner == viewer:
                    tab.owner = None
                return {}
            if operation == 'frame':
                tab.watching_until = now + FRAME_INTEREST_SECONDS
                can_restore = tab.last_url and not tab.reclaimed and not self.reaped_for_resources
                frame_args = args if tab.owner == viewer else {}
                result = await self._send(operation, frame_args, key) if tab.opened or can_restore else {}
                if tab.owner == viewer:
                    tab.expires = asyncio.get_running_loop().time() + CONTROL_SECONDS
                    tab.active_at = now
                return {
                    **result, 'tabs': self._tab_list(scope), 'adaptive_viewport': True,
                    'available': not tab.owner or tab.owner == viewer,
                    'controlling': tab.owner == viewer,
                    'resource_limit': tab.reclaimed or self.reaped_for_resources,
                    'tab_reclaimed': tab.reclaimed,
                }
            if operation == 'take':
                if tab.owner and tab.owner != viewer:
                    raise ValueError('The browser is in use')
                tab.owner = viewer
                tab.active_at = now
                tab.expires = now + CONTROL_SECONDS
                if self.reaped_for_resources and not tab.reclaimed and now >= self.backoff_until and tab.last_url:
                    await self._send('frame', {}, key)
                return {}
            if tab.owner != viewer:
                raise ValueError('Take control of the browser first')
            tab.expires = now + CONTROL_SECONDS
            return await self._send(operation, args, key)


browser_panel = BrowserPanel()
