"""Tencent CodeBuddy's native stdio ACP adapter."""

import asyncio
from contextlib import aclosing, asynccontextmanager
import os
from pathlib import Path
import shutil
import subprocess

import acp

from engines.core import codebuddy_quota
from engines.core.acp_base import AcpEngineBase
from engines.core.acp_reuse import pooled_acp_process
from engines.core.acp_streaming_client import ACPStreamingClient
from engines.core.base import (
    EngineConfigField, EngineConfigOption, EngineInstallResult, EngineModel,
    RuntimePackage, install_with_command,
)
from engines.core.events import InternalEvent
from engines.core.login import EngineLoginSession
from engines.core.permissions import EnginePermissionPolicy
from engines.core.quota import QuotaUnavailable
from services.config import config_store
from settings import settings


class CodeBuddyEngine(AcpEngineBase):
    ENGINE_ID = 'codebuddy'
    COMMAND = ['codebuddy', '--acp', '--permission-mode', 'default']
    PERMISSION_MODES = {
        'default': '操作需审批',
        'acceptEdits': '自动批准编辑',
        'plan': '计划模式',
        'auto': '自动审核',
        'dontAsk': '拒绝待审批操作',
        'bypassPermissions': '跳过权限检查',
    }
    PERMISSION_POLICY = EnginePermissionPolicy(
        overrides={'ask': {'permission_mode': 'default'}, 'auto': {'permission_mode': 'auto'}},
        plan_overrides={'permission_mode': 'plan'},
        consent_key='permission_mode',
        consent_values={'plan': False, 'dontAsk': False},
    )
    RUNTIME_PACKAGE = RuntimePackage('@tencent-ai/codebuddy-code', 'npm')
    ACP_RESTORE_METHODS = ('resume', 'load')
    DROP_REPLAYED_HISTORY_ON_RESUME = True
    SUPPORTS_QUOTA = True
    SUPPORTS_QUOTA_LOGIN = True
    supports_mcp = True
    supports_vision = True
    supports_plan_mode = True
    _workbuddy_env: dict[str, str] | None = None
    _permission_overrides: dict | None = None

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

    @classmethod
    def config_schema(cls) -> list[EngineConfigField]:
        return [EngineConfigField(
            key='permission_mode', category='mode', label='权限模式', type='select',
            options=tuple(EngineConfigOption(value, label) for value, label in cls.PERMISSION_MODES.items()),
            default='default', required=True, confirm_values=('bypassPermissions',),
        )]

    def get_config_values(self) -> dict:
        mode = config_store.get('codebuddy_permission_mode', 'default')
        return {'permission_mode': mode if isinstance(mode, str) and mode in self.PERMISSION_MODES else 'default'}

    async def save_config_values(self, values, clear=None, confirmed=None) -> None:
        reset = (clear or {}).get('permission_mode')
        if not reset and 'permission_mode' not in values:
            return
        mode = 'default' if reset else values['permission_mode']
        if not isinstance(mode, str) or mode not in self.PERMISSION_MODES:
            raise ValueError('Unsupported CodeBuddy permission mode')
        if mode == 'bypassPermissions' and not (confirmed or {}).get('permission_mode'):
            raise ValueError('Bypass permissions requires explicit risk confirmation')
        await asyncio.to_thread(config_store.set, 'codebuddy_permission_mode', mode)

    async def _open_acp_turn_session(self, client, cwd, session_id, add_dirs, config_overrides):
        self._permission_overrides = config_overrides
        return await super()._open_acp_turn_session(client, cwd, session_id, add_dirs, config_overrides)

    async def _configure_session_mode(self, client, session_id, plan_mode):
        saved = await asyncio.to_thread(self.get_config_values)
        selected = self.permission_config_overrides(self.runtime_permission_mode() or '')
        effective = self.merge_config_overrides({**saved, **selected}, self._permission_overrides)
        mode = 'plan' if plan_mode else effective['permission_mode'] or 'default'
        if not isinstance(mode, str) or mode not in self.PERMISSION_MODES:
            raise ValueError('Unsupported CodeBuddy permission mode')
        # CodeBuddy owns its mode rules. Requests it still sends require consent,
        # except in modes that explicitly reject operations requiring approval.
        decision = self.configured_permission_decision({'permission_mode': mode})
        self._handler.permission_decision = lambda: decision
        await client.set_config_option(config_id='mode', session_id=session_id, value=mode)

    def project_skill_env(self, cwd: str) -> dict[str, str]:
        # WorkStep routes updates by the active turn. Keep detached turns out of this connection.
        return {
            'CODEBUDDY_CODE_DISABLE_BACKGROUND_TASKS': '1',
            'CODEBUDDY_CODE_EXPERIMENTAL_AGENT_TEAMS': '0',
            **(self._workbuddy_env or {}),
        }

    async def spawn(self, *args, **kwargs):
        if self._workbuddy_env is not None:
            raise RuntimeError('A same engine instance is already running')
        self._workbuddy_env = {}
        try:
            try:
                self._workbuddy_env = await codebuddy_quota.execution_env()
            except (RuntimeError, QuotaUnavailable, OSError) as exc:
                message = str(exc) if isinstance(exc, RuntimeError) else 'WorkBuddy authentication unavailable'
                yield InternalEvent(type='error', data={'message': message})
                return
            async with aclosing(super().spawn(*args, **kwargs)) as stream:
                async for event in stream:
                    yield event
        finally:
            self._permission_overrides = None
            self._workbuddy_env = None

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
        env.update(await codebuddy_quota.execution_env())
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

    def create_quota_login_session(self) -> EngineLoginSession:
        return codebuddy_quota.WorkBuddyLogin()

    async def get_quota(self, cwd: str = '') -> dict:
        return await codebuddy_quota.read_quota()
