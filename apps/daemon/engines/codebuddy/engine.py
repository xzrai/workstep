"""Tencent CodeBuddy's native stdio ACP adapter."""

import asyncio
from contextlib import aclosing, asynccontextmanager
import os
from pathlib import Path
import shutil
import subprocess

import acp
from acp import schema

from engines.codebuddy import quota as codebuddy_quota
from engines.core.acp_base import AcpEngineBase
from engines.core.acp_reuse import pooled_acp_process
from engines.core.acp_streaming_client import ACPStreamingClient
from engines.core.base import (
    EngineConfigField, EngineConfigOption, EngineInstallResult, EngineModel,
    ProviderRuntimeConfig, RuntimePackage, install_with_command,
)
from engines.core.events import InternalEvent, agent_message_chunk
from engines.core.login import EngineLoginSession
from engines.core.permissions import EnginePermissionPolicy
from engines.core.quota import QuotaUnavailable
from services.config import config_store
from settings import settings


class CodeBuddyEngine(AcpEngineBase):
    ENGINE_ID = 'codebuddy'
    ENGINE_ICON = 'codebuddy'
    ENGINE_COLOR = '#155eef'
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
        consent_values={'plan': False, 'dontAsk': False, 'bypassPermissions': True},
    )
    RUNTIME_PACKAGE = RuntimePackage('@tencent-ai/codebuddy-code', 'npm')
    PROVIDER_AUTH = (codebuddy_quota.CODEBUDDY_LOGIN,)
    ACP_RESTORE_METHODS = ('resume', 'load')
    DROP_REPLAYED_HISTORY_ON_RESUME = True
    LIVE_INTERRUPT_ON_MESSAGE = True
    # CodeBuddy CLI enforces a 500ms cancel barrier after session/cancel.
    LIVE_CANCEL_COOLDOWN_SECONDS = 0.55
    SUPPORTS_QUOTA = True
    SUPPORTS_QUOTA_LOGIN = True
    SUPPORTS_LOGIN = True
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
        label_keys = {
            'default': 'standard',
            'acceptEdits': 'autoEdit',
            'plan': 'plan',
            'auto': 'autoReview',
            'dontAsk': 'noAsk',
            'bypassPermissions': 'bypass',
        }
        return [EngineConfigField(
            key='permission_mode', category='mode', label='权限模式', label_key='approval', type='select',
            options=tuple(
                EngineConfigOption(value, label, label_key=label_keys.get(value, ''))
                for value, label in cls.PERMISSION_MODES.items()
            ),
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

    _AUTH_ENV_KEYS = (
        'CODEBUDDY_AUTH_TOKEN',
        'CODEBUDDY_API_KEY',
        'CODEBUDDY_INTERNET_ENVIRONMENT',
        'CODEBUDDY_CUSTOM_HEADERS',
    )

    def build_provider_runtime(self, provider, model, protocol=None) -> ProviderRuntimeConfig:
        if provider.get('auth_kind') == codebuddy_quota.CODEBUDDY_LOGIN.kind:
            return ProviderRuntimeConfig(
                provider_id=str(provider['id']),
                model=model,
                unset_env=set(self._AUTH_ENV_KEYS),
            )
        return super().build_provider_runtime(provider, model, protocol)

    @staticmethod
    def _message_phase(update) -> str | None:
        """Read an explicit commentary/final_answer marker from ACP ``_meta``.

        CodeBuddy's ACP ``agent_message_chunk`` carries no message-level phase;
        if the CLI starts sending one, honour it before falling back to the
        turn-shape inference below.
        """
        meta = getattr(update, 'field_meta', None) or {}
        value = meta.get('phase') or meta.get('codebuddy.ai/phase')
        nested = meta.get('codebuddy.ai')
        if not value and isinstance(nested, dict):
            value = nested.get('phase')
        return value if value in ('commentary', 'final_answer') else None

    def _map_notification(self, update) -> InternalEvent | None:
        # Keep the ACP ``messageId`` so turn-shape classification can group the
        # chunks of one assistant message. The shared mapper drops it, which is
        # why every CodeBuddy message used to render as full-size body text.
        if isinstance(update, schema.AgentMessageChunk) and not isinstance(update, InternalEvent):
            text = self._content_text(update.content)
            if text is not None:
                event = agent_message_chunk(
                    text, source_item_id=getattr(update, 'message_id', None) or None,
                )
                phase = self._message_phase(update)
                if phase:
                    event.data['phase'] = phase
                return event
        return super()._map_notification(update)

    # A complete sentence is emitted as soon as its terminator arrives so the
    # client can start TTS playback while the rest of the reply is streaming.
    # Only terminators trigger eager emission: short progress narration (no
    # terminator) stays buffered and is classified at the next tool call, and
    # a no-punctuation reply still coalesces into one event.
    _SENTENCE_TERMINATORS = '。！？!?；;\n'

    @classmethod
    def _drain_sentences(cls, text: str, *, final: bool = False):
        """Split buffered text into complete sentences and the trailing fragment.

        Returns ``(sentences, rest)``. ``final`` flushes the whole buffer as a
        single sentence; otherwise only text up to the last terminator is
        released and the unterminated tail is kept for the next drain.
        """
        if not text:
            return [], ''
        if final:
            return [text], ''
        sentences: list[str] = []
        start = 0
        for index, char in enumerate(text):
            if char in cls._SENTENCE_TERMINATORS:
                piece = text[start:index + 1]
                if piece.strip():
                    sentences.append(piece)
                start = index + 1
        return sentences, text[start:]

    async def _classify_codebuddy_messages(self, stream):
        """Stream CodeBuddy text at sentence boundaries, like the Codex SDK path.

        CodeBuddy emits a separate ACP message before each tool call and a final
        answer at the end of the turn. The previous adapter buffered a whole
        message into one event released at ``status(done)``, so TTS playback was
        held until the entire turn had been generated. Here each completed
        sentence is emitted immediately as ``final_answer``; the unterminated
        tail is held back and closed with its resolved phase at the next
        message/tool-call boundary. CodeBuddy carries no message-level phase,
        so like Codex's live-delta path an eager sentence cannot be reclassified
        later — progress narration without terminators is still demoted to
        ``commentary`` because it is flushed at its tool-call boundary.
        """
        parts: list[str] = []
        buffered_id: str | None = None

        def flush_tail(phase: str) -> list[InternalEvent]:
            nonlocal parts, buffered_id
            if not parts:
                return []
            text = ''.join(parts)
            parts = []
            sid, buffered_id = buffered_id, None
            return [agent_message_chunk(text, phase=phase, source_item_id=sid)]

        async for event in stream:
            sid = (
                event.data.get('source_item_id')
                if event.type == 'agent_message_chunk' else None
            )
            if sid and not event.data.get('phase'):
                if buffered_id is not None and sid != buffered_id:
                    # A new message proves the previous one was progress.
                    for item in flush_tail('commentary'):
                        yield item
                parts.append(str((event.data.get('content') or {}).get('text', '')))
                buffered_id = sid
                sentences, rest = self._drain_sentences(''.join(parts))
                parts = [rest] if rest else []
                for sentence in sentences:
                    yield agent_message_chunk(sentence, phase='final_answer', source_item_id=sid)
                continue
            if event.type == 'agent_message_chunk':
                # No message id (legacy/other transports) or an explicit phase:
                # pass through untouched; anything buffered before it is narration.
                for item in flush_tail('commentary'):
                    yield item
                yield event
                continue
            if event.type in {
                'tool_call', 'tool_call_update', 'agent_thought_chunk', 'user_message_chunk',
            }:
                # The buffered message is followed by more turn activity.
                for item in flush_tail('commentary'):
                    yield item
                yield event
                continue
            if event.type == 'live_message':
                # A live-message re-prompt starts a new reply; close the old
                # one before the session layer switches to a new bubble.
                for item in flush_tail('final_answer'):
                    yield item
                yield event
                continue
            if event.type == 'error' or (
                event.type == 'status' and event.data.get('status') in {'done', 'stopped'}
            ):
                # Close the answer before the turn's terminal event.
                for item in flush_tail('final_answer'):
                    yield item
                yield event
                continue
            yield event
        for item in flush_tail('final_answer'):
            yield item

    async def spawn(self, *args, config_overrides=None, **kwargs):
        if self._workbuddy_env is not None:
            raise RuntimeError('A same engine instance is already running')
        self._workbuddy_env = {}
        try:
            try:
                provider = await asyncio.to_thread(
                    self._resolve_provider_config,
                    (config_overrides or {}).get('provider_id'),
                )
            except ValueError as exc:
                yield InternalEvent(type='error', data={'message': str(exc)})
                return
            provider_id = (
                str(provider['id'])
                if provider and provider.get('auth_kind') == codebuddy_quota.CODEBUDDY_LOGIN.kind
                else None
            )
            try:
                self._workbuddy_env = (
                    await codebuddy_quota.execution_env(provider_id)
                    if provider_id
                    else await codebuddy_quota.execution_env()
                )
            except (RuntimeError, QuotaUnavailable, OSError) as exc:
                message = str(exc) if isinstance(exc, RuntimeError) else 'WorkBuddy authentication unavailable'
                yield InternalEvent(type='error', data={'message': message})
                return
            async with aclosing(super().spawn(*args, config_overrides=config_overrides, **kwargs)) as stream:
                async for event in self._classify_codebuddy_messages(stream):
                    yield event
        finally:
            self._permission_overrides = None
            self._workbuddy_env = None

    @property
    def supports_session_fork(self) -> bool:
        # The stdio initialize response does not advertise native fork.
        return False


    @asynccontextmanager
    async def _probe(self, cwd: str, provider_id: str | None = None):
        command = await asyncio.to_thread(self.get_command)
        if not command:
            raise RuntimeError('CodeBuddy CLI is not installed')
        env = {**os.environ, **self.project_skill_env(cwd)}
        if provider_id:
            for key in self._AUTH_ENV_KEYS:
                env.pop(key, None)
            env.update(await codebuddy_quota.execution_env(provider_id))
        else:
            env.update(await codebuddy_quota.execution_env())
        async with pooled_acp_process(
            self, ACPStreamingClient('ask'), [*command, '--no-session-persistence'],
            cwd=cwd, env=env, session_id=None, settings=(provider_id,) if provider_id else (),
        ) as (client, _process):
            await client.initialize(protocol_version=acp.PROTOCOL_VERSION,
                                    client_info={'name': 'WorkStep', 'version': settings.version})
            yield client

    async def list_models(self, cwd: str, provider=None) -> list[EngineModel]:
        provider_id = (
            str(provider['id'])
            if provider and provider.get('auth_kind') == codebuddy_quota.CODEBUDDY_LOGIN.kind
            else None
        )
        async with asyncio.timeout(12), self._probe(cwd, provider_id=provider_id) as client:
            session = await client.new_session(cwd=cwd, mcp_servers=[])
            for option in session.config_options or []:
                if option.id == self.ACP_MODEL_CONFIG_ID and hasattr(option, 'options'):
                    return [EngineModel(choice.value, choice.name, choice.description,
                                        is_default=choice.value == option.current_value)
                            for group in option.options for choice in getattr(group, 'options', [group])]
            return []

    def create_login_session(self, provider=None) -> EngineLoginSession:
        if provider and provider.get('auth_kind') == codebuddy_quota.CODEBUDDY_LOGIN.kind:
            return codebuddy_quota.WorkBuddyLogin(provider)
        from engines.codebuddy import login as codebuddy_login
        return codebuddy_login.CodeBuddyLogin(self.get_command())

    def create_quota_login_session(self) -> EngineLoginSession:
        return codebuddy_quota.WorkBuddyLogin()

    async def get_quota(self, cwd: str = '') -> dict:
        return await codebuddy_quota.read_quota()

    async def get_provider_quota(self, cwd: str, provider: dict) -> dict:
        if provider.get('auth_kind') != codebuddy_quota.CODEBUDDY_LOGIN.kind:
            raise QuotaUnavailable('unsupported')
        return await codebuddy_quota.read_quota(provider_id=str(provider['id']))
