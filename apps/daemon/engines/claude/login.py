"""Drive the unmodified Claude runtime's own browser/code-paste login."""
import asyncio
import re
import subprocess
from urllib.parse import urlsplit

from engines.core.login import EngineLoginSession
from engines.core.process_cleanup import finish_cleanup, terminate_owned_process
from engines.core.stream_lines import iter_stream_chunks

from engines.core.base import ProviderRuntimeConfig
from engines.core.provider_accounts import ProviderAuth, account_directory

CLAUDE_LOGIN = ProviderAuth('claude-login', 'Claude Code · Claude', 'login')

_revision = 0


def claude_account_runtime(provider, model):
    directory = account_directory('claude', provider['id'])
    return ProviderRuntimeConfig(
        provider_id=provider['id'], model=model,
        env={'CLAUDE_CONFIG_DIR': str(directory), **runtime_env()},
        unset_env={'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_BASE_URL',
                   'CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CODE_USE_BEDROCK',
                   'CLAUDE_CODE_USE_FOUNDRY', 'CLAUDE_CODE_USE_VERTEX', 'ANTHROPIC_PROFILE'},
    )


def runtime_env():
    return {'WORKSTEP_CLAUDE_LOGIN_REVISION': str(_revision)} if _revision else {}


def _completed():
    global _revision
    from services.config import config_store
    for engine_id in ('claude', 'claude_agent_sdk'):
        config_store.clear_engine_models(engine_id)
        config_store.set_engine_verified(engine_id, False)
    _revision += 1


class ClaudeLogin(EngineLoginSession):
    def __init__(self, binary, *, timeout=300, runtime=None):
        super().__init__()
        self.binary = binary
        self.runtime = runtime
        self.timeout = timeout
        self.process = self.task = None

    def _process_env(self):
        return {'env': self.runtime.child_env()} if self.runtime else {}

    def is_authenticated(self):
        result = subprocess.run(
            [self.binary, 'auth', 'status'], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, **self._process_env(),
        )
        if result.returncode not in (0, 1):
            raise RuntimeError('Native login status unavailable')
        return result.returncode == 0

    async def start(self):
        self.task = asyncio.create_task(self._run())

    async def _launch(self):
        self.process = await asyncio.create_subprocess_exec(
            self.binary, 'auth', 'login', stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, **self._process_env(),
        )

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
                output = bytearray()
                async for chunk in iter_stream_chunks(self.process.stdout, 4096):
                    output.extend(chunk)
                    if len(output) > 256 * 1024:
                        break
                    if self.state.phase != 'starting':
                        continue
                    text = output.decode(errors='replace')
                    # Claude prints OSC hyperlinks and a prompt without newline.
                    text = re.sub(r'\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)', '', text)
                    text = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', text)
                    for match in re.finditer(r'https://[^\s<>]+(?=\s)', text):
                        url = match.group()
                        parsed = urlsplit(url)
                        if (parsed.hostname in ('claude.ai', 'console.anthropic.com', 'platform.claude.com')
                                and parsed.path == '/oauth/authorize' and parsed.port in (None, 443)
                                and parsed.username is None and parsed.password is None):
                            self.state.authorization_url = url
                    if self.state.authorization_url and 'paste code here' in text.lower():
                        self.state.phase = 'waiting_code'
                else:
                    if await self.process.wait() == 0:
                        phase, error = 'succeeded', None
        except TimeoutError:
            error = 'login_timeout'
        except asyncio.CancelledError:
            phase, error = 'cancelled', None
        except Exception:
            # Native diagnostics and pasted codes are private, not UI messages.
            pass
        finally:
            try:
                if self.process:
                    await finish_cleanup(terminate_owned_process(self.process))
                if phase == 'succeeded':
                    await asyncio.to_thread(_completed)
            except Exception:
                phase, error = 'failed', 'login_failed'
            finally:
                self.state.phase, self.state.error = phase, error
                self.state.authorization_url = None

    async def submit(self, code):
        code = code.strip()
        if (not code or len(code) > 8192 or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in code)
                or code.count('#') != 1 or not all(code.split('#'))):
            raise ValueError('Paste the full authorization code, including #state')
        if self.state.phase != 'waiting_code' or not self.process or self.process.returncode is not None:
            raise ValueError('Login is not waiting for an authorization code')
        self.state.phase = 'submitting'
        self.state.authorization_url = None
        try:
            self.process.stdin.write((code + '\n').encode())
            await self.process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            raise ValueError('Login session expired; start again') from None

    async def cancel(self):
        if self.task and not self.task.done():
            self.task.cancel()
            await finish_cleanup(asyncio.gather(self.task, return_exceptions=True))
        if self.state.active:
            self.state.phase = 'cancelled'
            self.state.authorization_url = None
