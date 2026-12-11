"""Official device-code login using the selected Codex runtime's app-server."""
import asyncio
import json
import subprocess
from urllib.parse import urlsplit

from engines.core.login import EngineLoginSession
from engines.core.process_cleanup import finish_cleanup, terminate_owned_process
from engines.core.stream_lines import ChunkedLineReader

login_revision = 0


def login_completed(provider_id=""):
    global login_revision
    from services.config import config_store
    from services.engine_quota import unified_quota_service

    for engine_id in ('codex', 'codex_sdk'):
        if provider_id:
            config_store.clear_engine_models(f'{engine_id}:{provider_id}')
        else:
            config_store.clear_engine_models(engine_id)
            config_store.set_engine_verified(engine_id, False)
    if provider_id:
        unified_quota_service.invalidate_account(provider_id)
    else:
        login_revision += 1
        unified_quota_service.invalidate()


class CodexLogin(EngineLoginSession):
    LOGIN_METHOD = 'device_code'

    def __init__(self, binary, *, timeout=600, on_success=login_completed, runtime=None):
        super().__init__()
        self.binary = binary
        self.runtime = runtime
        self.timeout = timeout
        self.on_success = (lambda: login_completed(runtime.provider_id)) if runtime and on_success is login_completed else on_success
        self.process = None
        self.task = None

    def _process_config(self):
        if self.runtime is None:
            return (), {}
        flags = tuple(arg for item in self.runtime.engine_config for arg in ('-c', item))
        return flags, {'env': self.runtime.child_env()}

    def is_authenticated(self):
        flags, options = self._process_config()
        result = subprocess.run(
            [self.binary, *flags, 'login', 'status'], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, **options,
        )
        if result.returncode not in (0, 1):
            raise RuntimeError('Native login status unavailable')
        return result.returncode == 0

    async def start(self):
        self.task = asyncio.create_task(self._run())

    async def _launch(self):
        flags, options = self._process_config()
        self.process = await asyncio.create_subprocess_exec(
            self.binary, *flags, 'app-server', stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, **options,
        )

    async def _send(self, message):
        self.process.stdin.write((json.dumps(message) + '\n').encode())
        await self.process.stdin.drain()

    async def _run(self):
        phase, error = 'failed', 'login_failed'
        try:
            async with asyncio.timeout(self.timeout):
                launch = asyncio.create_task(self._launch())
                try:
                    await asyncio.shield(launch)
                except asyncio.CancelledError:
                    await finish_cleanup(launch)
                    raise
                from version import APP_VERSION
                await self._send({'id': 1, 'method': 'initialize', 'params': {
                    'clientInfo': {'name': 'workstep', 'version': APP_VERSION},
                }})
                login_id = None
                reader = ChunkedLineReader(self.process.stdout, chunk_size=4096, max_line_bytes=64 * 1024)
                async for line in reader:
                    message = json.loads(line)
                    if message.get('error'):
                        break
                    if message.get('id') == 1:
                        await self._send({'method': 'initialized'})
                        await self._send({'id': 2, 'method': 'account/login/start',
                                          'params': {'type': 'chatgptDeviceCode'}})
                    elif message.get('id') == 2:
                        result = message['result']
                        url = result['verificationUrl']
                        parsed = urlsplit(url)
                        code = result['userCode']
                        if (parsed.scheme != 'https' or parsed.hostname != 'auth.openai.com'
                                or parsed.path != '/codex/device' or parsed.port not in (None, 443)
                                or parsed.username or parsed.password or parsed.query or parsed.fragment
                                or not isinstance(code, str) or not 1 <= len(code) <= 64
                                or not all(c.isascii() and (c.isalnum() or c == '-') for c in code)):
                            break
                        login_id = result['loginId']
                        if not isinstance(login_id, str) or not login_id:
                            break
                        self.state.authorization_url = url
                        self.state.verification_code = code
                        self.state.phase = 'waiting_browser'
                    elif message.get('method') == 'account/login/completed':
                        params = message.get('params') or {}
                        if login_id and params.get('loginId') == login_id:
                            if params.get('success') is True:
                                phase, error = 'succeeded', None
                            break
        except TimeoutError:
            error = 'login_timeout'
        except asyncio.CancelledError:
            phase, error = 'cancelled', None
        except Exception:
            # Auth failures can include private account data. Never expose raw output.
            pass
        finally:
            try:
                if self.process:
                    await finish_cleanup(terminate_owned_process(self.process))
                if phase == 'succeeded':
                    await asyncio.to_thread(self.on_success)
            except Exception:
                phase, error = 'failed', 'login_failed'
            finally:
                self.state.phase, self.state.error = phase, error
                self.state.authorization_url = None
                self.state.verification_code = None

    async def submit(self, code):
        raise ValueError('Enter the device code on the authorization page')

    async def cancel(self):
        if self.task and not self.task.done():
            self.task.cancel()
            await finish_cleanup(asyncio.gather(self.task, return_exceptions=True))
        if self.state.active:
            self.state.phase = 'cancelled'
            self.state.authorization_url = None
            self.state.verification_code = None
