"""WorkBuddy credits from a dedicated, user-authorized browser profile."""

import asyncio
from decimal import Decimal
import json
from pathlib import Path
import re

from engines.core.login import EngineLoginSession
from engines.core.process_cleanup import close_subprocess, finish_cleanup
from engines.core.quota import QuotaAuthenticationRequired, QuotaUnavailable
from services import digital_person_browser
from services.config import CONFIG_DIR


_profile_lock = asyncio.Lock()
_max_report_bytes = 64 * 1024


class BrowserUnavailable(Exception):
    pass


def _profile() -> Path:
    return CONFIG_DIR / 'runtime' / 'codebuddy-quota-browser'


def has_profile() -> bool:
    return _profile().is_dir()


def browser_command() -> list[str]:
    found = digital_person_browser.detect()
    driver = digital_person_browser.BUNDLED_PLAYWRIGHT if found['builtin'] else found['cli']
    if not found['node'] or not found['browser'] or not driver:
        raise BrowserUnavailable()
    script = Path(__file__).with_suffix('.cjs')
    return [found['node'], str(script), str(driver), str(found['browser']), str(_profile())]


def parse_balance(payload: object) -> str | None:
    if not isinstance(payload, dict) or type(payload.get('code')) is not int or payload['code'] != 0:
        return None
    data = payload.get('data')
    packages = data.get('Packages') if isinstance(data, dict) else None
    if not isinstance(packages, list):
        return None
    total = Decimal(0)
    found = False
    for package in packages:
        if not isinstance(package, dict) or package.get('CapacityUnit') != 'credits':
            continue
        amount = str(package.get('CycleRemainCapacity'))
        if not re.fullmatch(r'[0-9]{1,14}(?:\.[0-9]{1,10})?', amount):
            return None
        total += Decimal(amount)
        found = True
    return format(total, 'f') if found else None


async def _read_report(launching: asyncio.Task) -> dict:
    process = None
    try:
        process = await asyncio.shield(launching)
        report = bytearray()
        while block := await process.stdout.read(_max_report_bytes):
            report.extend(block)
            if len(report) > _max_report_bytes:
                raise QuotaUnavailable('invalid_report')
        if await process.wait():
            raise QuotaUnavailable('command_failed')
        try:
            payload = json.loads(report)
        except ValueError:
            raise QuotaUnavailable('invalid_report') from None
        if not isinstance(payload, dict):
            raise QuotaUnavailable('invalid_report')
        return payload
    except OSError:
        raise QuotaUnavailable('command_failed') from None
    finally:
        async def cleanup():
            if process is not None:
                await close_subprocess(process)
            else:
                try:
                    started = await launching
                except OSError:
                    return
                await close_subprocess(started)

        await finish_cleanup(cleanup())


async def _run(mode: str) -> dict:
    # Don't release the profile lock while a cancelled discovery or child is still running.
    options = await finish_cleanup(asyncio.to_thread(browser_command))
    launching = asyncio.create_task(asyncio.create_subprocess_exec(
        *options, mode, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    ))
    return await _read_report(launching)


async def read_quota() -> dict:
    if not await asyncio.to_thread(has_profile):
        raise QuotaAuthenticationRequired()
    try:
        async with asyncio.timeout(16), _profile_lock:
            report = await _run('read')
    except TimeoutError:
        raise QuotaUnavailable('timeout') from None
    except BrowserUnavailable:
        raise QuotaUnavailable('command_failed') from None
    if report.get('status') == 'unauthenticated':
        raise QuotaAuthenticationRequired()
    if report.get('status') == 'rate_limited':
        raise QuotaUnavailable('rate_limited')
    if report.get('status') == 'unavailable':
        raise QuotaUnavailable('command_failed')
    balance = parse_balance(report)
    if balance is None:
        raise QuotaUnavailable('invalid_report')
    return {'credits': {'balance': balance, 'has_credits': Decimal(balance) > 0}}


class CodeBuddyQuotaLogin(EngineLoginSession):
    def __init__(self):
        super().__init__()
        self.task: asyncio.Task | None = None

    async def start(self):
        from services.engine_quota import unified_quota_service

        unified_quota_service.invalidate()
        self.state.phase = 'waiting_browser'
        self.task = asyncio.create_task(self._authenticate())

    async def _authenticate(self):
        from services.engine_quota import unified_quota_service

        try:
            async with asyncio.timeout(180), _profile_lock:
                report = await _run('login')
            if report.get('status') != 'authenticated':
                raise QuotaUnavailable('command_failed')
            self.state.phase = 'succeeded'
        except TimeoutError:
            self.state.phase, self.state.error = 'failed', 'login_timeout'
        except BrowserUnavailable:
            self.state.phase, self.state.error = 'failed', 'quota_browser_unavailable'
        except Exception:
            self.state.phase, self.state.error = 'failed', 'login_failed'
        finally:
            unified_quota_service.invalidate()

    async def submit(self, code: str):
        raise ValueError('Complete WorkBuddy sign-in in the browser')

    async def cancel(self):
        if self.task is not None and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.state.phase = 'cancelled'
