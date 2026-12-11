"""WorkBuddy account used by CodeBuddy chats and credit queries."""

import asyncio
from decimal import Decimal
import json
import logging
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import time
from urllib.parse import quote
from uuid import uuid4

import httpx

from engines.core.login import EngineLoginSession
from engines.core.process_cleanup import finish_cleanup
from engines.core.quota import QuotaAuthenticationRequired, QuotaUnavailable
from engines.core.provider_accounts import ProviderAuth, account_directory
from services.config import CONFIG_DIR, config_store


CODEBUDDY_LOGIN = ProviderAuth('codebuddy-workbuddy', 'CodeBuddy · WorkBuddy', 'login', quota=True)

_ORIGIN = 'https://copilot.tencent.com'
# WorkBuddy's login page uses this version to decide which sign-in methods to offer.
_LOGIN_VERSION = '5.9.3'
_BILLING_USER_AGENT = f'WorkBuddy/{_LOGIN_VERSION} WorkBuddy/{_LOGIN_VERSION} CLI/2.165.0'
_BALANCE_PATH = '/billing/meter/get-user-resource-summary'
_REFRESH_PATH = '/v2/plugin/auth/token/refresh'
_MAX_REPORT_BYTES = 64 * 1024
_credentials_lock = asyncio.Lock()
_account_locks: dict[str, asyncio.Lock] = {}
_NO_ACCOUNT = {'X-No-User-Id': 'true', 'X-No-Enterprise-Id': 'true'}


def _lock_for(provider_id: str | None = None) -> asyncio.Lock:
    if not provider_id:
        return _credentials_lock
    lock = _account_locks.get(provider_id)
    if lock is None:
        lock = asyncio.Lock()
        _account_locks[provider_id] = lock
    return lock


class _RedactDeviceState(logging.Filter):
    def filter(self, record):
        message = record.getMessage()
        redacted = re.sub(
            r'(https://copilot\.tencent\.com/v2/plugin/(?:auth/token|login/account)\?)\S+?(?=[\s\"\x27]|$)',
            r'\1[REDACTED]', message,
        )
        if redacted != message:
            record.msg, record.args = redacted, ()
        return True


logging.getLogger('httpx').addFilter(_RedactDeviceState())


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=_ORIGIN, timeout=8, follow_redirects=False)


def _credential_path(provider_id: str | None = None) -> Path:
    if provider_id:
        return account_directory('codebuddy', provider_id) / 'credentials.json'
    return CONFIG_DIR / 'runtime' / 'codebuddy-quota' / 'credentials.json'


def _load_credentials(*, allow_missing=False, provider_id: str | None = None) -> dict | None:
    try:
        value = json.loads(_credential_path(provider_id).read_text(encoding='utf-8'))
    except FileNotFoundError:
        if allow_missing:
            return None
        raise QuotaAuthenticationRequired() from None
    except ValueError:
        raise QuotaAuthenticationRequired() from None
    if not isinstance(value, dict) or not all(
        isinstance(value.get(key), str) and value[key] for key in ('access', 'uid')
    ):
        raise QuotaAuthenticationRequired()
    return value


def _save_credentials(value: dict, *, provider_id: str | None = None) -> None:
    path = _credential_path(provider_id)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(value, stream)
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def _amount(value) -> Decimal:
    amount = str(value)
    if not re.fullmatch(r'[0-9]{1,14}(?:\.[0-9]{1,10})?', amount):
        raise ValueError('Invalid credit amount')
    return Decimal(amount)


def parse_balance(payload: object) -> str | None:
    if not isinstance(payload, dict) or type(payload.get('code')) is not int or payload['code'] != 0:
        return None
    data = payload.get('data')
    if not isinstance(data, dict):
        return None
    raw_groups = data.get('CreditGroups')
    groups = [
        row for row in (raw_groups if isinstance(raw_groups, list) else [])
        if isinstance(row, dict) and row.get('CycleTotalCapacity') not in (None, '')
    ]
    raw_packages = data.get('Packages')
    packages = raw_packages if isinstance(raw_packages, list) else []
    balances = []
    try:
        if groups:
            capacity = sum(_amount(row['CycleTotalCapacity']) for row in groups)
            used = sum(_amount(row['CycleUsedCapacity']) for row in groups)
            balances.append(max(Decimal(0), capacity - used))
        for row in packages:
            # The device API also returns credit packages without a unit.
            if not isinstance(row, dict) or row.get('CapacityUnit') not in (None, 'credits'):
                continue
            capacity = row.get('CycleTotalCapacity')
            remain = row.get('CycleRemainCapacity')
            if capacity not in (None, '') and not groups:
                total = _amount(capacity)
                if remain in (None, ''):
                    remain = max(Decimal(0), total - _amount(row.get('CycleUsedCapacity')))
                balances.append(min(total, _amount(remain)))
            elif capacity in (None, '') and remain not in (None, ''):
                balances.append(_amount(remain))
    except (KeyError, ValueError):
        return None
    return format(sum(balances), 'f') if balances else None


async def _request(client, method, path, *, pending_code=None, **kwargs) -> dict | None:
    try:
        async with client.stream(method, path, **kwargs) as response:
            status = response.status_code
            if pending_code is not None and status in (408, 429):
                return None
            if status == 401:
                raise QuotaAuthenticationRequired()
            if status == 429:
                raise QuotaUnavailable('rate_limited')
            if not response.is_success:
                raise QuotaUnavailable('command_failed')
            content = bytearray()
            async for block in response.aiter_bytes():
                content.extend(block)
                if len(content) > _MAX_REPORT_BYTES:
                    raise QuotaUnavailable('invalid_report')
    except httpx.TimeoutException:
        raise QuotaUnavailable('timeout') from None
    except httpx.HTTPError:
        raise QuotaUnavailable('command_failed') from None
    try:
        payload = json.loads(content)
    except (UnicodeError, ValueError):
        raise QuotaUnavailable('invalid_report') from None
    if not isinstance(payload, dict):
        raise QuotaUnavailable('invalid_report')
    code = payload.get('code', 0)
    if isinstance(code, str) and re.fullmatch(r'[0-9]{1,9}', code):
        code = int(code)
    data = payload.get('data')
    if pending_code is not None and (code == pending_code or (code == 0 and data is None)):
        return None
    if code != 0 or not isinstance(data, dict):
        raise QuotaUnavailable('invalid_report')
    return data


def _text(data, key):
    value = data.get(key)
    return value if isinstance(value, str) else ''


def _expiry(data, field, now):
    instant = data.get(f'{field}At')
    if type(instant) is int and instant > 0:
        return instant / 1000 if instant > 10_000_000_000 else instant
    duration = data.get(f'{field}In')
    return now + duration if type(duration) is int and duration > 0 else 0


def _tokens(data, previous):
    access = _text(data, 'accessToken')
    if not access:
        raise QuotaUnavailable('invalid_report')
    now = time.time()
    refresh = _text(data, 'refreshToken')
    return {
        **previous, 'access': access, 'expires': _expiry(data, 'expires', now),
        'refresh': refresh or previous.get('refresh', ''),
        'refresh_expires': _expiry(data, 'refreshExpires', now) if refresh else previous.get('refresh_expires', 0),
        'domain': _text(data, 'domain') or previous.get('domain', 'copilot.tencent.com'),
    }


def _account_headers(credentials):
    enterprise = _text(credentials, 'enterprise')
    return {
        'X-Product': 'SaaS', 'X-IDE-Type': 'WorkBuddy', 'X-IDE-Name': 'WorkBuddy',
        'X-IDE-Version': _LOGIN_VERSION, 'X-Requested-With': 'XMLHttpRequest',
        'X-Domain': quote(_text(credentials, 'domain') or 'copilot.tencent.com', safe='.:_-'),
        **({'X-Enterprise-Id': quote(enterprise, safe=''), 'X-Tenant-Id': quote(enterprise, safe='')} if enterprise else {}),
    }


def _expires_within(credentials, key, seconds=0):
    expires = credentials.get(key)
    return type(expires) in (int, float) and 0 < expires <= time.time() + seconds


async def _refresh(client, credentials, *, provider_id: str | None = None):
    refresh = _text(credentials, 'refresh')
    if not refresh or _expires_within(credentials, 'refresh_expires'):
        raise QuotaAuthenticationRequired()
    data = await _request(client, 'POST', _REFRESH_PATH, json={}, headers={
        **_account_headers(credentials), 'X-Refresh-Token': refresh, 'X-Auth-Refresh-Source': 'plugin',
    })
    credentials = _tokens(data, credentials)
    # A refresh token can be single-use. Finish persisting it before releasing the lock.
    await finish_cleanup(asyncio.to_thread(_save_credentials, credentials, provider_id=provider_id))
    return credentials


async def execution_env(provider_id: str | None = None) -> dict[str, str]:
    """Use the selected account in the child only; a legacy CLI login needs no override."""
    try:
        async with _lock_for(provider_id):
            credentials = await asyncio.to_thread(
                _load_credentials, allow_missing=not bool(provider_id), provider_id=provider_id,
            )
            if credentials is None:
                return {}
            if _expires_within(credentials, 'expires', 60) and _text(credentials, 'refresh'):
                try:
                    async with _client() as client:
                        credentials = await _refresh(client, credentials, provider_id=provider_id)
                except (QuotaAuthenticationRequired, QuotaUnavailable):
                    if _expires_within(credentials, 'expires'):
                        raise
            if _expires_within(credentials, 'expires'):
                raise QuotaAuthenticationRequired()
    except QuotaAuthenticationRequired:
        message = (
            'Sign in to this CodeBuddy supplier first'
            if provider_id
            else 'WorkBuddy authentication required'
        )
        raise RuntimeError(message) from None
    headers = {**_account_headers(credentials), 'X-User-Id': quote(credentials['uid'], safe='')}
    headers.pop('User-Agent', None)
    return {
        'CODEBUDDY_AUTH_TOKEN': credentials['access'],
        'CODEBUDDY_API_KEY': '',
        'CODEBUDDY_INTERNET_ENVIRONMENT': 'internal',
        'CODEBUDDY_CUSTOM_HEADERS': '\n'.join(f'{name}: {value}' for name, value in headers.items()),
    }


async def _balance(client, credentials) -> dict:
    report = await _request(client, 'POST', _BALANCE_PATH, json={}, headers={
        **_account_headers(credentials), 'Authorization': f"Bearer {credentials['access']}",
        'X-User-Id': quote(credentials['uid'], safe=''),
        'User-Agent': _BILLING_USER_AGENT,
    })
    balance = parse_balance({'code': 0, 'data': report})
    if balance is None:
        raise QuotaUnavailable('invalid_report')
    return {'credits': {'balance': balance, 'has_credits': Decimal(balance) > 0}}


async def read_quota(provider_id: str | None = None) -> dict:
    try:
        async with asyncio.timeout(20), _lock_for(provider_id), _client() as client:
            credentials = await asyncio.to_thread(_load_credentials, provider_id=provider_id)
            if _expires_within(credentials, 'expires', 60) and _text(credentials, 'refresh'):
                try:
                    credentials = await _refresh(client, credentials, provider_id=provider_id)
                except (QuotaAuthenticationRequired, QuotaUnavailable):
                    if _expires_within(credentials, 'expires'):
                        raise
                else:
                    return await _balance(client, credentials)
            try:
                return await _balance(client, credentials)
            except QuotaAuthenticationRequired:
                return await _balance(client, await _refresh(client, credentials, provider_id=provider_id))
    except TimeoutError:
        raise QuotaUnavailable('timeout') from None
    except OSError:
        raise QuotaUnavailable('command_failed') from None


async def _poll(client, path, state, pending_code, headers=None):
    while True:
        data = await _request(
            client, 'GET', path, params={'state': state}, headers=headers, pending_code=pending_code,
        )
        if data:
            return data
        await asyncio.sleep(1)


class WorkBuddyLogin(EngineLoginSession):
    def __init__(self, provider: dict | None = None):
        super().__init__()
        self._provider_id: str | None = str(provider['id']) if provider else None
        self.task: asyncio.Task | None = None
        self._failure: dict[str, str] | None = None

    def snapshot(self):
        state = super().snapshot()
        if self._failure is not None:
            state['diagnostics'] = self._failure
        return state

    def is_authenticated(self):
        """Read persisted WorkBuddy credentials off-loop; no network required."""
        try:
            return _load_credentials(allow_missing=True, provider_id=self._provider_id) is not None
        except QuotaAuthenticationRequired:
            return False

    def _fail(self, stage, reason, error='login_failed'):
        self._failure = {'stage': stage, 'reason': reason}
        self.state.phase, self.state.error = 'failed', error

    async def start(self):
        self.task = asyncio.create_task(self._authenticate())

    async def _authenticate(self):
        from services.engine_quota import unified_quota_service

        stage = 'authorization_link'
        try:
            async with asyncio.timeout(300), _client() as client:
                start = await _request(client, 'POST', '/v2/plugin/auth/state', params={'platform': 'workbuddy'},
                                       headers={**_NO_ACCOUNT, 'X-No-Authorization': 'true',
                                                'X-No-Department-Info': 'true'}, json={})
                state = _text(start, 'state')
                url = httpx.URL(_text(start, 'authUrl'))
                if not state or (url.scheme, url.host, url.port, url.path, url.userinfo) != (
                    'https', 'copilot.tencent.com', None, '/login', b'',
                ) or url.params.get('state') != state:
                    raise QuotaUnavailable('invalid_report')
                self.state.authorization_url = str(url.copy_merge_params({
                    'version': _LOGIN_VERSION, 'loginSessionId': uuid4().hex,
                }))
                self.state.phase = 'waiting_browser'
                stage = 'device_token'
                token = await _poll(client, '/v2/plugin/auth/token', state, 11217)
                credentials = _tokens(token, {})
                stage = 'account'
                account = await _poll(client, '/v2/plugin/login/account', state, 12151, {
                    **_NO_ACCOUNT, 'Authorization': f"Bearer {credentials['access']}",
                    'X-Domain': _account_headers(credentials)['X-Domain'],
                })
                credentials.update(uid=_text(account, 'uid'), enterprise=_text(account, 'enterpriseId'))
                if not credentials['uid']:
                    raise QuotaUnavailable('invalid_report')
                async with _lock_for(self._provider_id):
                    stage = 'credential_storage'
                    async def commit():
                        if self._provider_id:
                            await asyncio.to_thread(config_store.clear_provider_models, self._provider_id)
                        else:
                            await asyncio.to_thread(config_store.clear_engine_models, 'codebuddy')
                        await asyncio.to_thread(_save_credentials, credentials, provider_id=self._provider_id)
                        self.state.phase = 'succeeded'

                    await finish_cleanup(commit())
        except TimeoutError:
            self._fail(stage, 'timeout', 'login_timeout')
        except QuotaAuthenticationRequired:
            self._fail(stage, 'unauthenticated')
        except QuotaUnavailable as exc:
            self._fail(stage, exc.reason)
        except (ValueError, OSError):
            self._fail(stage, 'invalid_data' if stage != 'credential_storage' else 'write_failed')
        finally:
            self.state.authorization_url = None
            if self._provider_id:
                unified_quota_service.invalidate_account(self._provider_id)
            else:
                unified_quota_service.invalidate()

    async def submit(self, code: str):
        raise ValueError('Complete WorkBuddy sign-in in the browser')

    async def cancel(self):
        if self.task is not None and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            if self.state.active:
                self.state.phase = 'cancelled'
