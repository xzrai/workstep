"""Tencent CodeBuddy's native stdio ACP adapter."""

import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path
import shutil
import subprocess

import acp

from engines.core import codebuddy_quota
from engines.core.acp_base import AcpEngineBase
from engines.core.acp_reuse import pooled_acp_process
from engines.core.acp_streaming_client import ACPStreamingClient
from engines.core.base import EngineInstallResult, EngineModel, RuntimePackage, install_with_command
from engines.core.login import EngineLoginSession
from settings import settings


class CodeBuddyEngine(AcpEngineBase):
    ENGINE_ID = 'codebuddy'
    COMMAND = ['codebuddy', '--acp', '--permission-mode', 'default']
    RUNTIME_PACKAGE = RuntimePackage('@tencent-ai/codebuddy-code', 'npm')
    ACP_RESTORE_METHODS = ('resume', 'load')
    DROP_REPLAYED_HISTORY_ON_RESUME = True
    SUPPORTS_LOGIN = True
    SUPPORTS_QUOTA = True
    SUPPORTS_QUOTA_LOGIN = True
    supports_mcp = True
    supports_vision = True
    _login_revision = 0

    @staticmethod
    def resolve_binary() -> str | None:
        override = CodeBuddyEngine.get_binary_override() or os.environ.get('CODEBUDDY_BIN')
        if override:
            return override if os.path.isfile(override) else None
        return shutil.which('codebuddy') or shutil.which('codebuddy', path=str(Path.home() / '.local/bin'))

    @staticmethod
    def is_installed() -> bool:
        return CodeBuddyEngine.resolve_binary() is not None

    @staticmethod
    def get_version() -> str | None:
        binary = CodeBuddyEngine.resolve_binary()
        if not binary:
            return None
        try:
            flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
            result = subprocess.run([binary, '--version'], capture_output=True, text=True,
                                    timeout=5, creationflags=flags)
            return (result.stdout.strip() or None) if result.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired):
            return None

    @staticmethod
    def install_command() -> str:
        return 'npm install -g @tencent-ai/codebuddy-code'

    async def install(self) -> EngineInstallResult:
        if await asyncio.to_thread(self.is_installed):
            return EngineInstallResult(success=True, already_installed=True, message='CodeBuddy is already installed')
        return await install_with_command(self.install_command().split(), display='CodeBuddy')

    def get_command(self) -> list[str]:
        binary = self.resolve_binary()
        return [binary, *self.COMMAND[1:]] if binary else []

    def get_permission_mode(self) -> str:
        return 'ask'

    def project_skill_env(self, cwd: str) -> dict[str, str]:
        # WorkStep routes updates by the active turn. Keep detached turns out of this connection.
        return {
            'CODEBUDDY_CODE_DISABLE_BACKGROUND_TASKS': '1',
            'CODEBUDDY_CODE_EXPERIMENTAL_AGENT_TEAMS': '0',
            'WORKSTEP_CODEBUDDY_LOGIN_REVISION': str(self._login_revision),
        }

    @property
    def supports_session_fork(self) -> bool:
        # The stdio initialize response does not advertise native fork.
        return False

    @asynccontextmanager
    async def _probe(self, cwd: str):
        command = await asyncio.to_thread(self.get_command)
        if not command:
            raise RuntimeError('CodeBuddy CLI is not installed')
        env = {**os.environ, **self.project_skill_env(cwd)}
        async with pooled_acp_process(
            self, ACPStreamingClient('ask'), [*command, '--no-session-persistence'],
            cwd=cwd, env=env, session_id=None, settings=(),
        ) as (client, _process):
            await client.initialize(protocol_version=acp.PROTOCOL_VERSION,
                                    client_info={'name': 'WorkStep', 'version': settings.version})
            yield client

    async def list_models(self, cwd: str) -> list[EngineModel]:
        async with asyncio.timeout(12), self._probe(cwd) as client:
            session = await client.new_session(cwd=cwd, mcp_servers=[])
            for option in session.config_options or []:
                if option.id == self.ACP_MODEL_CONFIG_ID and hasattr(option, 'options'):
                    return [EngineModel(choice.value, choice.name, choice.description,
                                        is_default=choice.value == option.current_value)
                            for group in option.options for choice in getattr(group, 'options', [group])]
            return []

    def create_login_session(self) -> EngineLoginSession:
        return _CodeBuddyLogin(self)

    def create_quota_login_session(self) -> EngineLoginSession:
        return codebuddy_quota.CodeBuddyQuotaLogin()

    async def get_quota(self, cwd: str = '') -> dict:
        return await codebuddy_quota.read_quota()


class _CodeBuddyLogin(EngineLoginSession):
    def __init__(self, engine: CodeBuddyEngine):
        super().__init__()
        self.engine = engine
        self.task: asyncio.Task | None = None

    async def start(self):
        CodeBuddyEngine._login_revision += 1
        self.state.phase = 'waiting_browser'
        self.task = asyncio.create_task(self._authenticate())

    async def _authenticate(self):
        from services.config import config_store

        try:
            cwd = await asyncio.to_thread(Path.home)
            async with asyncio.timeout(180), self.engine._probe(str(cwd)) as client:
                response = await client.authenticate(method_id='internal')
                if response is None or not (response.field_meta or {}).get('codebuddy.ai/userinfo'):
                    raise RuntimeError('CodeBuddy did not confirm native login')
            await asyncio.to_thread(self._clear_verification, config_store)
            self.state.phase = 'succeeded'
        except TimeoutError:
            self.state.phase, self.state.error = 'failed', 'login_timeout'
        except Exception:
            self.state.phase, self.state.error = 'failed', 'login_failed'
        finally:
            CodeBuddyEngine._login_revision += 1

    def _clear_verification(self, store):
        store.clear_engine_models(self.engine.ENGINE_ID)
        store.set_engine_verified(self.engine.ENGINE_ID, False)

    async def submit(self, code: str):
        raise ValueError('Complete CodeBuddy sign-in in the browser')

    async def cancel(self):
        if self.task is not None and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.state.phase = 'cancelled'
