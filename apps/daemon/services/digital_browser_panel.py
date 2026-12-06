"""Own one Chromium page for the digital person's main conversation."""
import asyncio
import json
import logging
import shutil
from pathlib import Path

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
CHECK_INTERVAL = 5
logger = logging.getLogger(__name__)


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


class BrowserPanel:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.owner = None
        self.expires = 0
        self.process = None
        self.reader = None
        self.owned = set()
        self.monitor = None
        self.active_at = 0
        self.watching_until = 0
        self.frames = {}
        self.last_url = ''
        self.frame_at = 0
        self.backoff_until = 0
        self.reaped_for_resources = False

    def _profile(self):
        return digital_person_browser.directory() / 'panel-profile'

    async def _send(self, operation, args):
        now = asyncio.get_running_loop().time()
        if (operation == 'frame' and self.frames and now - self.frame_at < .35
                and self.process and self.process.returncode is None):
            return self.frames
        resume_url = ''
        if not self.process or self.process.returncode is not None:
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
            self.reader = ChunkedLineReader(self.process.stdout, max_line_bytes=MESSAGE_LIMIT)
            if operation != 'navigate':
                resume_url = self.last_url
            self.active_at = now
            self.reaped_for_resources = False
            if self.monitor is None or self.monitor.done():
                self.monitor = asyncio.create_task(self._monitor(), name='digital-browser-panel-monitor')
        try:
            async with asyncio.timeout(15):
                self.process.stdin.write(json.dumps([operation, args, resume_url]).encode() + b'\n')
                await self.process.stdin.drain()
                line = await self.reader.readline()
                if not line:
                    raise OSError('Browser process disconnected')
                result = json.loads(line)
        except (OSError, ValueError, TimeoutError, asyncio.CancelledError):
            await finish_cleanup(self._close())
            raise
        if not isinstance(result, dict):
            await self._close()
            raise OSError('Invalid browser process response')
        if 'error' in result:
            raise ValueError(result['error'])
        url = result.get('url', '')
        if url.startswith(('http://', 'https://')):
            self.last_url = url
        if operation == 'frame':
            self.frames, self.frame_at = result, now
        else:
            self.active_at = now
            self.frames = {}
        return result

    async def _monitor(self):
        try:
            while True:
                await asyncio.sleep(CHECK_INTERVAL)
                async with self.lock:
                    if self.process is None:
                        return
                    now = asyncio.get_running_loop().time()
                    idle = now >= self.watching_until and now - self.active_at >= IDLE_SECONDS
                    if self.process.returncode is not None or idle:
                        await self._close()
                        return
                    try:
                        usage, count, self.owned = await asyncio.to_thread(_process_usage, self.process, self.owned)
                    except (OSError, psutil.Error) as exc:
                        logger.warning('Unable to inspect browser processes (%s)', type(exc).__name__)
                        continue
                    if usage > MEMORY_LIMIT or count > PROCESS_LIMIT:
                        self.reaped_for_resources = True
                        self.backoff_until = now + 15
                        logger.warning('Browser closed after exceeding its resource budget')
                        await self._close()
                        return
        except (OSError, RuntimeError, psutil.Error) as exc:
            logger.warning('Browser supervisor stopped (%s)', type(exc).__name__)

    async def _close(self):
        process, self.process = self.process, None
        self.reader = None
        self.owner = None
        self.frames = {}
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

    async def close(self):
        async with self.lock:
            await self._close()
            if self.monitor is not None:
                self.monitor.cancel()
                await asyncio.gather(self.monitor, return_exceptions=True)
                self.monitor = None

    def _expire_control(self):
        if self.expires <= asyncio.get_running_loop().time():
            self.owner = None

    async def agent(self, operation, args):
        async with self.lock:
            self._expire_control()
            if self.owner:
                raise ValueError('The user has taken control of the browser. Wait until control is released.')
            return await self._send(operation, args)

    async def view(self, operation, args, viewer):
        async with self.lock:
            self._expire_control()
            if operation == 'clear':
                if self.owner and self.owner != viewer:
                    raise ValueError('The browser is in use')
                await self._close()
                profile = self._profile()
                await asyncio.to_thread(self._remove_profile, profile)
                self.last_url = ''
                self.reaped_for_resources = False
                self.backoff_until = 0
                return {}
            if operation == 'release':
                if self.owner == viewer:
                    self.owner = None
                return {}
            if operation == 'frame':
                self.watching_until = asyncio.get_running_loop().time() + FRAME_INTEREST_SECONDS
                can_restore = self.last_url and not self.reaped_for_resources
                result = await self._send(operation, args) if self.process or can_restore else {}
                if self.owner == viewer:
                    self.expires = asyncio.get_running_loop().time() + CONTROL_SECONDS
                return {
                    **result, 'available': not self.owner or self.owner == viewer,
                    'controlling': self.owner == viewer, 'resource_limit': self.reaped_for_resources,
                }
            if operation == 'take':
                if self.owner and self.owner != viewer:
                    raise ValueError('The browser is in use')
                self.owner = viewer
                self.expires = asyncio.get_running_loop().time() + CONTROL_SECONDS
                return {}
            if self.owner != viewer:
                raise ValueError('Take control of the browser first')
            self.expires = asyncio.get_running_loop().time() + CONTROL_SECONDS
            return await self._send(operation, args)


browser_panel = BrowserPanel()
