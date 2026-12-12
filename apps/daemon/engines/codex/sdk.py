"""CodexSDKEngine — Codex via the official ``openai-codex`` Python SDK."""

import asyncio
import importlib.metadata
import inspect
import json
import logging
import os
import re
import time
import tomllib
import uuid
from contextlib import aclosing
from typing import Any, AsyncIterator
from services.prompt_sections import prompt_section

from engines.codex.compaction import compact_codex_thread
from engines.codex.config import codex_hosted_web_search_override
from engines.codex.runtime_model import runtime_model_event
from engines.codex.sdk_events import CodexSDKNotificationMapper
from engines.codex.sdk_clients import (
    client_fingerprint,
    deny_idle_request,
    get_codex_client_pool,
)
from engines.codex.image_input import codex_sdk_input, codex_wire_input
from engines.core.base import EngineSkillPolicy
from engines.core.interaction_policy import automatic_response
from engines.core.permissions import EnginePermissionPolicy, decode_permission_selection
from engines.core.acp_base import AcpEngineBase
from agent_assistants.session_state import PROVIDER_HANDOFF_REQUIRED
from engines.core.base import (
    EngineInstallResult,
    EngineModel,
    ProviderRuntimeConfig,
    WIRE_API_BY_PROTOCOL,
    install_python_package,
)

from engines.core.events import (
    InternalEvent,
    agent_message_chunk,
    compacted_event,
)
from engines.core.interactions import (
    codex_user_input_request,
    elicitation_request,
    permission_request,
    permission_signature,
)
from engines.core.input_items import workstep_input_commands
from engines.core.packages import RuntimePackage
from engines.core.schema import EngineConfigField, EngineConfigOption, EngineImage
from engines.codex.account import CODEX_LOGIN, codex_account_runtime, codex_api_home
from services import providers as provider_service
from services.config import config_store
from services.engine_packages import managed_package_version
from engines.codex.config import (
    codex_model_efforts,
    resolve_codex_thinking_effort,
    CODEX_REASONING_EFFORTS,
    CODEX_REASONING_EFFORT_LABELS,
    CODEX_SANDBOX_LABELS,
    CODEX_SDK_APPROVAL_LABELS,
    normalize_codex_custom_config,
    parse_codex_custom_config,
)

logger = logging.getLogger(__name__)


_TRANSPORT_CLOSED_RE = re.compile(
    r"Codex process (?:closed stdout|is not running)",
    re.IGNORECASE,
)


def _public_transport_error(error: BaseException) -> str:
    """Hide SDK stderr dumps from user-visible assistant messages."""
    if _TRANSPORT_CLOSED_RE.search(str(error)):
        return "Codex 会话已结束，后台服务可能已重启。"
    return str(error)


async def _thread_model_provider(thread) -> str:
    try:
        provider = (await thread.read()).thread.model_provider
    except Exception as exc:
        raise ValueError(PROVIDER_HANDOFF_REQUIRED) from exc
    if not provider or not provider.strip():
        raise ValueError(PROVIDER_HANDOFF_REQUIRED)
    return provider


class CodexSDKEngine(CodexSDKNotificationMapper, AcpEngineBase):
    """Codex driven by the official ``openai-codex`` Python SDK.

    The SDK launches ``codex app-server`` as a subprocess over stdio, without
    a shell wrapper or ACP bridge. Each active session retains its own lease
    on a shared app-server worker. The bundled ``openai-codex-cli-bin`` runtime
    is used unless an explicit binary override is configured; this adapter
    drives the async client and maps its notifications to internal events.
    """

    ENGINE_ID = "codex_sdk"
    ENGINE_MODE = "sdk"
    COORDINATOR_PRIORITY = 40
    DISPLAY_ORDER = 2
    ENGINE_ICON = "codex"
    ENGINE_COLOR = "#2563eb"
    CARD_DISPLAY_NAME = "Codex"
    SUPPORTS_GOAL_MODE = True
    RETRY_FRESH_SESSION_ON_ERROR = True
    SUPPORTS_LOGIN = True
    PROVIDER_AUTH = (CODEX_LOGIN,)

    def create_login_session(self, provider=None):
        from engines.codex.login import CodexLogin
        binary = self.resolve_binary()
        if not binary:
            raise ValueError('Codex runtime is not installed')
        runtime = codex_account_runtime(provider) if provider else None
        return CodexLogin(binary, runtime=runtime) if runtime else CodexLogin(binary)

    SUPPORTS_QUOTA = True
    SUPPORTS_SERVICE_TIER = True
    SKILL_POLICY = EngineSkillPolicy.CODEX_CONFIG
    PERMISSION_POLICY = EnginePermissionPolicy(
        overrides={
            'read-only': {'sandbox': 'read-only'},
            'workspace-write': {'sandbox': 'workspace-write'},
            'danger-full-access': {'sandbox': 'danger-full-access'},
            'auto': {'approval_mode': 'auto_review'},
            'ask': {},
        },
        plan_overrides={'sandbox': 'read-only'},
        consent_key='approval_mode',
        consent_values={'': None, 'auto_review': None, 'deny_all': False},
        consent_default='',
        full_access={'sandbox': 'danger-full-access'},
    )
    supports_mcp = True
    SYSTEM_PROMPT_MODE = "developer"
    RUNTIME_PACKAGE = RuntimePackage(
        'openai-codex',
        'pypi',
        import_modules=('openai_codex', 'codex_cli_bin'),
    )
    UPDATE_PACKAGE = "openai-codex"
    QUOTA_TIMEOUT_SECONDS = 5

    @classmethod
    async def shutdown_runtime(cls) -> None:
        from engines.codex.sdk_clients import close_codex_clients

        await close_codex_clients()

    def _execution_retry_delays(self, message: str) -> tuple[float, ...]:
        if "selected model is at capacity" in message.casefold():
            return (5, 10, 20, 40)
        return super()._execution_retry_delays(message)

    @staticmethod
    def _combined_developer_instructions(config: dict, instruction: str) -> str:
        existing = next((
            value for key, value in parse_codex_custom_config(config.get("custom_config"))
            if key == "developer_instructions"
        ), "")
        existing = str(existing or "")
        if existing:
            try:
                existing = str(tomllib.loads(f"value = {existing}")["value"])
            except tomllib.TOMLDecodeError:
                pass
        return "\n\n".join(part for part in (existing, instruction) if part)

    async def _prepare_prompt_input(self, kwargs, system_prompt, *, each_turn=False):
        prepared = await super()._prepare_prompt_input(kwargs, system_prompt, each_turn=each_turn)
        if (
            prepared.get("system_prompt")
            and prepared.get("session_id")
            and self.supports_resume
            and not each_turn
        ):
            # Resume owns the saved instructions. Do not scan native logs or
            # override them when the application's rules change mid-session.
            # Empty also suppresses custom developer config in thread_resume.
            prepared["system_prompt"] = ""
        return prepared

    @classmethod
    def supported_provider_protocols(cls) -> set[str]:
        return {"openai_responses"}

    def build_provider_runtime(self, provider, model, protocol=None):
        if provider.get("auth_kind") == CODEX_LOGIN.kind:
            return codex_account_runtime(provider, model)
        selected_protocol = str(protocol or "openai_responses")
        base_url = provider_service.provider_runtime_base_url(
            provider, selected_protocol
        )
        wire_api = WIRE_API_BY_PROTOCOL.get(
            selected_protocol, "responses"
        )
        engine_config = [
            'model_provider="workstep"',
            'model_providers.workstep.name="WorkStep"',
            f"model_providers.workstep.base_url={json.dumps(base_url)}",
            'model_providers.workstep.env_key="WORKSTEP_LLM_API_KEY"',
            f'model_providers.workstep.wire_api="{wire_api}"',
        ]
        web_search = codex_hosted_web_search_override(base_url)
        if web_search:
            engine_config.append(web_search)
        home = codex_api_home(provider)
        return ProviderRuntimeConfig(
            provider_id=str(provider.get("id") or ""),
            model=model,
            protocol=selected_protocol,
            env={
                "WORKSTEP_LLM_API_KEY": str(provider.get("api_key") or ""),
                "CODEX_HOME": home,
                "CODEX_SQLITE_HOME": home,
            },
            engine_config=tuple(engine_config),
        )

    def __init__(self):
        super().__init__()
        self._running = False
        self._stream_task: asyncio.Task | None = None
        self._client: Any | None = None
        self._client_lease: Any | None = None
        self._spawn_active = False
        self._stop_requested = False
        self._goal_state: Any | None = None

    # --- Engine discovery ---

    @staticmethod
    def _sdk_available() -> bool:
        try:
            import openai_codex  # noqa: F401
            return True
        except Exception:
            return False

    @staticmethod
    def is_installed() -> bool:
        return CodexSDKEngine._sdk_available()

    @staticmethod
    def is_configured() -> bool:
        # Reuses the existing Codex auth state; no engine-specific config.
        return True

    @staticmethod
    def get_version() -> str | None:
        try:
            return managed_package_version("openai-codex")
        except importlib.metadata.PackageNotFoundError:
            return None

    @staticmethod
    def resolve_binary() -> str | None:
        """Resolve the codex binary: override → SDK bundled binary."""
        override = CodexSDKEngine.get_binary_override()
        if override is not None:
            return override if os.path.isfile(override) else None
        try:
            from codex_cli_bin import bundled_codex_path
            path = bundled_codex_path()
            return str(path) if path else None
        except Exception:
            return None

    @staticmethod
    def install_command() -> str:
        return "pip install openai-codex"

    async def install(self) -> EngineInstallResult:
        """Install the official ``openai-codex`` Python SDK package."""
        return await install_python_package("openai-codex")

    # --- Config schema (backend-driven settings form) ---

    @classmethod
    def config_schema(cls) -> list[EngineConfigField]:
        return [
            EngineConfigField(
                key="model_reasoning_effort",
                model_capability="supported_reasoning_efforts",
                label="推理强度",
                type="select",
                options=tuple(
                    EngineConfigOption(level, CODEX_REASONING_EFFORT_LABELS[level])
                    for level in CODEX_REASONING_EFFORTS
                ),
                placeholder="默认不覆盖",
                affects_connection=False,
                help="thread_start/thread_resume 的 config.model_reasoning_effort。",
            ),
            EngineConfigField(
                key="approval_mode",
                category="mode",
                label="审批模式",
                label_key="approval",
                chat_menu_visible=False,
                type="select",
                options=tuple(
                    EngineConfigOption(
                        mode,
                        label,
                        label_key={"auto_review": "autoReview", "deny_all": "noEscalation"}.get(mode, ""),
                    )
                    for mode, label in CODEX_SDK_APPROVAL_LABELS.items()
                ),
                placeholder="默认自动审批",
                help="auto_review 由引擎自动审查；deny_all 禁止申请提权，仍可执行沙箱允许的工具。",
            ),
            EngineConfigField(
                key="sandbox",
                category="mode",
                label="沙箱模式",
                label_key="sandbox",
                chat_menu_include_default=False,
                type="select",
                options=tuple(
                    EngineConfigOption(
                        mode,
                        label,
                        label_key={
                            "read-only": "readOnly",
                            "workspace-write": "workspaceWrite",
                            "danger-full-access": "fullAccess",
                        }.get(mode, ""),
                    )
                    for mode, label in CODEX_SANDBOX_LABELS.items()
                ),
                default="workspace-write",
                help="工具执行沙箱；danger-full-access 对应 SDK 的 full-access。",
            ),
            EngineConfigField(
                key="custom_config",
                label="自定义配置覆盖",
                type="textarea",
                step_hidden=True,
                placeholder="model_context_window = 128000\nmodel_max_output_tokens = 8192",
                help=(
                    "每行一条 key=value，写入 thread config（等价 config.toml 覆盖）。"
                    "# 开头为注释。已由 WorkStep / 供应商设置的键优先，此处只补充。"
                ),
            ),
        ]

    def get_config_values(self) -> dict:
        return config_store.get_codex_sdk_config()

    async def save_config_values(
        self,
        values: dict,
        clear: dict[str, bool] | None = None,
        confirmed: dict[str, bool] | None = None,
    ) -> None:
        await asyncio.to_thread(
            config_store.set_codex_sdk_config,
            model_reasoning_effort=str(values.get("model_reasoning_effort") or ""),
            approval_mode=str(values.get("approval_mode") or ""),
            sandbox=str(values.get("sandbox") or ""),
            custom_config=str(values.get("custom_config") or ""),
        )

    async def list_models(self, cwd: str, provider=None) -> list[EngineModel]:
        if not CodexSDKEngine._sdk_available():
            return []
        from openai_codex import AsyncCodex, CodexConfig

        options = {}
        if provider is not None:
            runtime = await asyncio.to_thread(codex_account_runtime, provider)
            options = {'env': runtime.child_env(), 'config_overrides': runtime.engine_config}
        client = AsyncCodex(config=CodexConfig(cwd=cwd or None, **options))
        try:
            response = await client.models()
        finally:
            await client.close()
        return [
            EngineModel(
                id=model.id,
                label=model.display_name or model.id,
                description=model.description,
                supported_reasoning_efforts=codex_model_efforts(model),
                is_default=bool(getattr(model, "is_default", False)),
            )
            for model in response.data
            if not getattr(model, "hidden", False)
        ]

    @staticmethod
    def _quota_window(value: Any) -> dict[str, Any] | None:
        if value is None:
            return None
        native_used = getattr(value, "used_percent", None)
        if native_used is None:
            return None
        used = float(native_used)
        return {
            "used_percent": used,
            "remaining_percent": round(max(0, 100 - used), 10),
            "resets_at": getattr(value, "resets_at", None),
            "window_duration_mins": getattr(value, "window_duration_mins", None),
        }

    async def _read_account_quota(self, client: Any) -> dict[str, Any]:
        """Read and normalize account limits from an initialized SDK client."""
        from openai_codex.generated.v2_all import GetAccountRateLimitsResponse

        response = await client._client.request(
            "account/rateLimits/read",
            None,
            response_model=GetAccountRateLimitsResponse,
        )
        snapshot = response.rate_limits
        data: dict[str, Any] = {
            "engine_id": self.ENGINE_ID,
            "primary": self._quota_window(snapshot.primary),
            "secondary": self._quota_window(snapshot.secondary),
            "limit_id": snapshot.limit_id,
            "limit_name": snapshot.limit_name,
            "plan_type": getattr(snapshot.plan_type, "value", snapshot.plan_type),
            "rate_limit_reached_type": getattr(
                snapshot.rate_limit_reached_type,
                "value",
                snapshot.rate_limit_reached_type,
            ),
        }
        if snapshot.credits is not None:
            data["credits"] = {
                "balance": snapshot.credits.balance,
                "has_credits": snapshot.credits.has_credits,
                "unlimited": snapshot.credits.unlimited,
            }
        if snapshot.individual_limit is not None:
            data["individual_limit"] = {
                "limit": snapshot.individual_limit.limit,
                "used": snapshot.individual_limit.used,
                "remaining_percent": snapshot.individual_limit.remaining_percent,
                "resets_at": snapshot.individual_limit.resets_at,
            }
        if response.rate_limits_by_limit_id is not None:
            data["rate_limits_by_limit_id"] = response.rate_limits_by_limit_id
        return data

    async def get_provider_quota(self, cwd, provider):
        runtime = await asyncio.to_thread(codex_account_runtime, provider)
        return await self._collect_quota(runtime.env["CODEX_HOME"], runtime=runtime)

    async def get_quota(self, cwd: str = "") -> dict[str, Any] | None:
        return await self._collect_quota(cwd)

    async def _collect_quota(self, cwd, *, runtime=None):
        """Fetch account quota through a short-lived Codex SDK connection."""
        from engines.core.process_cleanup import finish_cleanup
        from engines.codex.sdk_clients import CodexClientPool, CodexWorker

        def construct():
            from openai_codex import AsyncCodex, CodexConfig
            options = {'env': runtime.child_env(), 'config_overrides': runtime.engine_config} if runtime else {}
            return AsyncCodex(config=CodexConfig(
                codex_bin=self.get_binary_override() or None, cwd=cwd or None, **options,
            ))

        creating = asyncio.create_task(asyncio.to_thread(construct))
        starting = None

        async def fetch():
            nonlocal starting
            client = await asyncio.shield(creating)
            # Wait for the SDK's blocking Popen worker before reclaiming its handle.
            starting = asyncio.create_task(client._client.start())
            await asyncio.shield(starting)
            await client.__aenter__()
            return await self._read_account_quota(client)

        try:
            return await asyncio.wait_for(fetch(), timeout=self.QUOTA_TIMEOUT_SECONDS)
        except Exception:
            return None
        finally:
            async def cleanup():
                try:
                    client = await creating
                except Exception:
                    return
                if starting is not None:
                    try:
                        await starting
                    except Exception:
                        pass
                # Reuse proven process-tree and reader-thread cleanup, without
                # registering this short-lived client in any conversation pool.
                await CodexClientPool(keep_warm=False)._close_worker(CodexWorker(cwd, 'quota', client))
            await finish_cleanup(cleanup())

    # --- Execution ---

    async def spawn(
        self,
        prompt: str,
        cwd: str,
        model: str | None = None,
        add_dirs: list[str] | None = None,
        session_id: str | None = None,
        images: list[EngineImage] | None = None,
        live_message_queue: asyncio.Queue | None = None,
        thinking_effort: str | None = None,
        plan_mode: bool | None = None,
        goal_action: str | None = None,
        config_overrides: dict | None = None,
        system_prompt: str | None = None,
        rebuild_from_session_id: str | None = None,
    ) -> AsyncIterator[InternalEvent]:
        async with aclosing(self._spawn_with_sandbox(
            prompt=prompt,
            cwd=cwd,
            model=model,
            session_id=session_id,
            images=images,
            read_only=False,
            live_message_queue=live_message_queue,
            thinking_effort=thinking_effort,
            plan_mode=plan_mode,
            goal_action=goal_action,
            config_overrides=config_overrides,
            system_prompt=system_prompt,
            rebuild_from_session_id=rebuild_from_session_id,
        )) as stream:
            async for event in stream:
                yield event

    async def spawn_coordinator(
        self,
        prompt: str,
        cwd: str,
        model: str | None = None,
        session_id: str | None = None,
        images: list[EngineImage] | None = None,
        message_history: list | None = None,
        report_engine_state: bool = False,
        thinking_effort: str | None = None,
        workstep_tools: bool = False,
        config_overrides: dict | None = None,
        system_prompt: str | None = None,
        _coordinator_prepared: bool = False,
        live_message_queue: asyncio.Queue | None = None,
    ) -> AsyncIterator[InternalEvent]:
        # Codex SDK resumes context by native thread id.  Keep the common
        # coordinator signature, but do not round-trip host-managed history.
        guarded_prompt = (
            prompt if _coordinator_prepared or (session_id and self.supports_resume)
            else self._coordinator_prompt(prompt, workstep_tools=workstep_tools)
        )
        async with aclosing(self._spawn_with_sandbox(
            prompt=guarded_prompt,
            cwd=cwd,
            model=model,
            session_id=session_id,
            images=images,
            read_only=not workstep_tools,
            live_message_queue=live_message_queue,
            thinking_effort=thinking_effort,
            config_overrides=config_overrides,
            system_prompt=system_prompt,
        )) as stream:
            async for event in stream:
                yield event

    async def _spawn_with_sandbox(self, **kwargs) -> AsyncIterator[InternalEvent]:
        # Engine-local stream/stop/approval state cannot serve two turns at once.
        if self._spawn_active:
            yield InternalEvent(type="error", data={"message": "Codex engine is executing, please wait for the current response to complete"})
            return
        self._spawn_active = True
        self._stop_requested = False
        try:
            async with aclosing(self._spawn_owned(**kwargs)) as stream:
                async for event in stream:
                    yield event
        finally:
            self._spawn_active = False

    async def _spawn_owned(
        self,
        prompt: str,
        cwd: str,
        model: str | None = None,
        session_id: str | None = None,
        read_only: bool = False,
        images: list[EngineImage] | None = None,
        live_message_queue: asyncio.Queue | None = None,
        thinking_effort: str | None = None,
        plan_mode: bool | None = None,
        goal_action: str | None = None,
        config_overrides: dict | None = None,
        system_prompt: str | None = None,
        rebuild_from_session_id: str | None = None,
    ) -> AsyncIterator[InternalEvent]:
        """Internal spawn with an explicit codex sandbox policy."""
        if not CodexSDKEngine._sdk_available():
            yield InternalEvent(
                type="error", data={"message": "openai-codex SDK not installed"}
            )
            return
        try:
            from openai_codex import (
                ApprovalMode,
                AsyncCodex,
                AsyncTurnHandle,
                CodexConfig,
                Sandbox,
            )
        except Exception as exc:
            yield InternalEvent(
                type="error",
                data={"message": f"openai-codex SDK not installed: {exc}"},
            )
            return

        sdk_config = self.merge_config_overrides(
            await asyncio.to_thread(config_store.get_codex_sdk_config),
            config_overrides,
        )
        provider_runtime = await asyncio.to_thread(
            self.resolve_provider_runtime,
            provider_id=str((config_overrides or {}).get("provider_id") or ""),
            model=model,
        )
        model = provider_runtime.model
        sandbox_map = {
            "read-only": Sandbox.read_only,
            "workspace-write": Sandbox.workspace_write,
            "danger-full-access": Sandbox.full_access,
        }
        if read_only:
            sandbox = Sandbox.read_only
        else:
            sandbox = sandbox_map.get(sdk_config["sandbox"], Sandbox.workspace_write)
        approval_mode = None
        if sdk_config["approval_mode"]:
            approval_mode = ApprovalMode(sdk_config["approval_mode"])
        thread_config = {
            "model_reasoning_summary": "detailed",
            "model_supports_reasoning_summaries": True,
        }
        reasoning_effort = resolve_codex_thinking_effort(
            thinking_effort, sdk_config["model_reasoning_effort"],
        )
        if reasoning_effort:
            thread_config["model_reasoning_effort"] = reasoning_effort
        if sdk_config.get("service_tier"):
            thread_config["service_tier"] = sdk_config["service_tier"]
            if sdk_config["service_tier"] in {"priority", "fast", "ultrafast"}:
                thread_config["features.fast_mode"] = True
            if sdk_config["service_tier"] == "ultrafast":
                thread_config["features.ultrafast_mode"] = True
        from services.project_storage import data_directory
        from pathlib import Path
        storage_root = await asyncio.to_thread(data_directory, cwd)
        if not storage_root.is_relative_to(Path(cwd)) and not read_only:
            thread_config["sandbox_workspace_write.writable_roots"] = [str(storage_root)]
        # 自定义覆盖只补充：已由 WorkStep / 供应商设置的键优先。
        for key, value in parse_codex_custom_config(
            sdk_config.get("custom_config")
        ):
            thread_config.setdefault(key, value)
        # Codex 0.160 requires opting in to the TODO/checklist tool.
        thread_config.setdefault("tools.update_plan.enabled", True)
        from services.connectors.runtime import native_servers, codex_settings
        connector_servers = native_servers(config_overrides)
        if connector_servers:
            existing = dict(thread_config.get("mcp_servers") or {})
            if existing.keys() & connector_servers.keys():
                raise ValueError("Connector MCP name conflict")
            thread_config["mcp_servers"] = {**existing, **connector_servers}
        thread_kwargs: dict[str, Any] = {
            "cwd": cwd,
            "model": model or None,
            "sandbox": sandbox,
            "config": thread_config or None,
        }
        if system_prompt is not None:
            thread_config.pop("developer_instructions", None)
            if system_prompt and not session_id:
                rules = self._combined_developer_instructions(sdk_config, system_prompt)
                thread_kwargs["developer_instructions"] = (
                    prompt_section("workstep_system_rules", rules)
                )
        if approval_mode is not None:
            # thread_start 的 approval_mode 不接受 None（默认 auto_review）
            thread_kwargs["approval_mode"] = approval_mode
        override = self.get_binary_override()
        from services.skill_runtime import prepare_codex_skills

        skill_override = await asyncio.to_thread(
            lambda: prepare_codex_skills(self.project_skills(cwd))[1]
        )
        client_config = CodexConfig(
            codex_bin=override or None,
            cwd=cwd or None,
            config_overrides=provider_runtime.engine_config + (skill_override,) + tuple(codex_settings(config_overrides))
            + ("thread_unload_delay_secs=0",),
            env=(provider_runtime.child_env() if provider_runtime.provider_id or provider_runtime.has_execution_context else None),
        )

        self._running = True

        client: Any = None
        lease = None
        state: dict[str, Any] = {}
        finished = False
        pool = get_codex_client_pool()
        try:
            yield InternalEvent(type="status", data={"status": "initializing"})
            event_queue: asyncio.Queue[InternalEvent | None] = asyncio.Queue()
            self._permission_session_allow = set()
            self._permission_session_reject = set()
            approval_handler = self._build_approval_handler(
                event_queue,
                asyncio.get_running_loop(),
                session_id or "",
                approval_mode=sdk_config["approval_mode"],
            )
            fingerprint = await asyncio.to_thread(client_fingerprint, client_config, thread_kwargs)
            if self._stop_requested:
                yield InternalEvent(type="status", data={"status": "cancelled"})
                return
            lease = await pool.acquire(
                cwd, session_id, fingerprint, lambda: AsyncCodex(config=client_config),
            )
            self._client_lease = lease
            client = lease.client
            pool.set_handler(lease, approval_handler)
            lease.on_close = self._cancel_sdk_interactions
            self._client = client
            if self._stop_requested:
                yield InternalEvent(type="status", data={"status": "cancelled"})
                return
            state: dict[str, Any] = {
                "emitted_text": False,
                "emitted_thinking": False,
                "tool_emitted": set(),
            }
            model_since = time.time()
            codex_home = (client_config.env if client_config.env is not None else os.environ).get("CODEX_HOME")

            async def stream_turn(turn: Any) -> None:
                stream = turn.stream().__aiter__()
                child_reads: list[asyncio.Task] = []
                notification_task = asyncio.create_task(anext(stream))
                live_task = (
                    asyncio.create_task(live_message_queue.get())
                    if live_message_queue is not None
                    else None
                )
                try:
                    while True:
                        waiters = {notification_task}
                        if live_task is not None:
                            waiters.add(live_task)
                        done, _ = await asyncio.wait(
                            waiters,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        if live_task is not None and live_task in done:
                            live_items = [live_task.result()]
                            while not live_message_queue.empty():
                                live_items.append(live_message_queue.get_nowait())
                            injected = "\n\n".join(
                                content for _, content in live_items
                            )
                            # Close a buffered unphased message before the
                            # session layer switches to the new reply bubble.
                            for event in self._flush_turn_buffer(state, "final_answer"):
                                await event_queue.put(event)
                            try:
                                await turn.steer(injected)
                            except Exception as exc:
                                for message_id, _ in live_items:
                                    await event_queue.put(InternalEvent(
                                        type="live_message",
                                        data={
                                            "message_id": message_id,
                                            "status": "failed",
                                            "detail": str(exc) or "Failed to insert message",
                                        },
                                    ))
                            else:
                                for message_id, _ in live_items:
                                    await event_queue.put(InternalEvent(
                                        type="live_message",
                                        data={
                                            "message_id": message_id,
                                            "status": "delivered",
                                            "detail": "",
                                        },
                                    ))
                            live_task = asyncio.create_task(
                                live_message_queue.get()
                            )
                            continue
                        try:
                            notification = notification_task.result()
                        except StopAsyncIteration:
                            break
                        await self._enqueue_sdk_notification(
                            client, notification, state, event_queue, child_reads,
                        )
                        notification_task = asyncio.create_task(anext(stream))
                    if child_reads:
                        await asyncio.gather(*child_reads)
                    # SDK thread_start/resume discard the RPC's model field.
                    # Use this executed turn's native evidence, including on a
                    # retained thread; never promote the requested model.
                    if getattr(turn, "id", None) and not state.get("rerouted_model"):
                        model_event = await runtime_model_event(
                            str(turn.thread_id), model_since, codex_home, turn_id=str(turn.id),
                        )
                        if model_event is not None:
                            await event_queue.put(model_event)
                finally:
                    for task in child_reads:
                        if not task.done():
                            task.cancel()
                    if child_reads:
                        await asyncio.gather(*child_reads, return_exceptions=True)
                    # Interrupted/older streams may never complete an item. Keep
                    # its actual text without guessing a phase or losing the tail.
                    for item_id, item in state.get("message_items", {}).items():
                        stream = self._visualize_stream(state, item_id)
                        rendered = (
                            stream.feed(item["pending"])
                            if item["pending"]
                            else ""
                        ) + stream.flush()
                        if rendered:
                            flushed_event = agent_message_chunk(
                                rendered, phase=item.get("phase"), source_item_id=item_id,
                            )
                            if item.get("phase"):
                                await event_queue.put(flushed_event)
                            else:
                                for event in self._offer_unphased_text(
                                    state, item_id, flushed_event,
                                ):
                                    await event_queue.put(event)
                        if item["pending"]:
                            item["text"] += item["pending"]
                            item["pending"] = ""
                    for event in self._flush_turn_buffer(state, "final_answer"):
                        await event_queue.put(event)
                    notification_task.cancel()
                    if live_task is not None:
                        live_task.cancel()
                    await asyncio.gather(
                        notification_task,
                        *([live_task] if live_task is not None else []),
                        return_exceptions=True,
                    )

            async def pump() -> None:
                try:
                    if prompt.strip() == "/compact" and not session_id:
                        raise ValueError("No compressible Codex session")
                    source_provider = None
                    if rebuild_from_session_id:
                        from openai_codex import AsyncThread

                        source_provider = await _thread_model_provider(AsyncThread(client, rebuild_from_session_id))
                    if lease.thread is not None:
                        thread = lease.thread
                    elif session_id:
                        thread = await client.thread_resume(
                            session_id,
                            **thread_kwargs,
                        )
                    else:
                        thread = await client.thread_start(
                            **thread_kwargs,
                        )
                    pool.bind(lease, str(thread.id), thread)
                    if source_provider is not None and source_provider != await _thread_model_provider(thread):
                        raise ValueError(PROVIDER_HANDOFF_REQUIRED)
                    if session_id and system_prompt:
                        # thread/resume accepts developerInstructions but does not
                        # reliably update model-visible history on existing turns.
                        # Use the native history API instead of a user-text fallback.
                        from openai_codex.generated.v2_all import ThreadInjectItemsResponse
                        rules = self._combined_developer_instructions(sdk_config, system_prompt)
                        await client._client.request("thread/inject_items", {
                            "threadId": str(thread.id),
                            "items": [{"type": "message", "role": "developer", "content": [{
                                "type": "input_text",
                                "text": prompt_section("workstep_system_rules", rules),
                            }]}],
                        }, response_model=ThreadInjectItemsResponse)
                    await event_queue.put(InternalEvent(
                        type="session_started",
                        data={"session_id": str(thread.id)},
                    ))
                    await event_queue.put(InternalEvent(
                        type="status", data={"status": "running"}
                    ))
                    if prompt.strip() == "/compact":
                        await compact_codex_thread(client, thread)
                        await event_queue.put(compacted_event())
                        state["reuse_ok"] = True
                        return
                    if goal_action:
                        await self._run_goal_command(
                            client, thread, goal_action, prompt, state, event_queue,
                            model=model, reasoning_effort=reasoning_effort,
                            **({"initial_input": codex_wire_input(prompt, images)} if images else {}),
                        )
                        state["reuse_ok"] = True
                        return
                    lease.starting_turn = True
                    if plan_mode is None:
                        turn = await thread.turn(codex_sdk_input(prompt, images), model=model or None)
                    else:
                        turn = await self._start_collaboration_turn(
                            client,
                            thread,
                            prompt,
                            model=model,
                            reasoning_effort=reasoning_effort,
                            plan_mode=plan_mode,
                            turn_handle_type=AsyncTurnHandle,
                            images=images,
                        )
                    lease.turn = turn
                    lease.starting_turn = False
                    await stream_turn(turn)
                    lease.turn = None
                    if (
                        state.get("notification_error")
                        and not state.get("turn_completed")
                    ):
                        await event_queue.put(InternalEvent(
                            type="error",
                            data={"message": state["notification_error"]},
                        ))
                    state["reuse_ok"] = True
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception("Codex SDK turn error")
                    await event_queue.put(
                        InternalEvent(
                            type="error",
                            data={"message": _public_transport_error(exc)},
                        )
                    )
                finally:
                    await event_queue.put(None)

            stream_task = asyncio.create_task(pump())
            self._stream_task = stream_task
            while True:
                event = await event_queue.get()
                if event is None:
                    break
                if event.type == "error" or (
                    event.type == "status" and event.data.get("status") == "cancelled"
                ):
                    state["reuse_failed"] = True
                yield event
            await stream_task
            finished = True
        except asyncio.CancelledError:
            yield InternalEvent(type="status", data={"status": "cancelled"})
        except Exception as exc:
            logger.exception("CodexSDKEngine spawn error")
            yield InternalEvent(
                type="error",
                data={"message": _public_transport_error(exc)},
            )
        finally:
            if self._stream_task is not None and not self._stream_task.done():
                self._stream_task.cancel()
                await asyncio.gather(self._stream_task, return_exceptions=True)
            self._stream_task = None
            reusable = bool(
                finished and state.get("reuse_ok") and not state.get("reuse_failed")
                and self._client is client
            )
            self._client = None
            self._client_lease = None
            if lease is not None:
                if reusable:
                    lease.on_close = None
                else:
                    self._cancel_sdk_interactions()
                await pool.release(lease, reusable=reusable)
            self._running = False

    async def _run_goal_command(
        self,
        client: Any,
        thread: Any,
        action: str,
        objective: str,
        state: dict[str, Any],
        event_queue: asyncio.Queue,
        *,
        model: str | None = None,
        reasoning_effort: str | None = None,
        initial_input: str | list[dict] | None = None,
    ) -> None:
        """Run one native goal operation through the shared engine event stream."""
        from openai_codex.generated.v2_all import (
            ThreadGoalGetResponse, ThreadGoalStatus, TurnStartResponse,
        )

        raw = client._client
        if action in {"status", "pause", "clear"}:
            if action == "clear":
                await raw.thread_goal_clear(thread.id)
                await event_queue.put(InternalEvent(
                    type="goal_update", data={"status": "cleared"},
                ))
                return
            if action == "pause":
                response = await raw.pause_goal(thread.id)
            else:
                response = await raw.request(
                    "thread/goal/get", {"threadId": thread.id},
                    response_model=ThreadGoalGetResponse,
                )
            goal = getattr(response, "goal", None)
            await event_queue.put(InternalEvent(type="goal_update", data=(
                self._goal_data(goal) if goal is not None else {"status": "cleared"}
            )))
            return

        if action == "start":
            if not model:
                raise RuntimeError("Codex target mode requires an explicit model")
            goal_state = raw.register_goal_operation(thread.id)
            started_turn_id: str | None = None
            try:
                # An automatic goal continuation can inherit a persisted Plan
                # mode. Start the first turn explicitly in Default mode, then
                # attach the goal to that running turn. Later turns remain native.
                await raw.thread_goal_clear(thread.id)
                goal_state.activate_turn_routing()
                # turn_start rejects threads with a registered goal route.
                # Use the protocol request: the goal route already captures
                # first-turn notifications, including those before the reply.
                turn_input = initial_input if initial_input is not None else objective
                if isinstance(turn_input, str):
                    turn_input = [{"type": "text", "text": turn_input}]
                started = await raw.request("turn/start", {
                    "threadId": thread.id,
                    "input": turn_input,
                    "collaborationMode": {
                        "mode": "default",
                        "settings": {
                            "model": model,
                            "reasoning_effort": reasoning_effort,
                            "developer_instructions": None,
                        },
                    },
                }, response_model=TurnStartResponse)
                started_turn_id = str(started.turn.id)
                await raw.thread_goal_set(
                    thread.id, objective=objective, status=ThreadGoalStatus.active,
                )
            except BaseException:
                if started_turn_id is not None:
                    try:
                        await raw.turn_interrupt(thread.id, started_turn_id)
                    except Exception:
                        logger.warning("Failed to interrupt orphaned Codex goal turn", exc_info=True)
                raw.unregister_goal_operation(goal_state)
                raise
        elif action == "resume":
            goal_state = raw.register_goal_operation(thread.id)
            try:
                goal_state.activate_turn_routing()
                await raw.thread_goal_set(thread.id, status=ThreadGoalStatus.active)
                started = await asyncio.to_thread(goal_state.wait_for_start, 30)
                if started is None:
                    raise RuntimeError("Waiting for Codex target recovery timed out")
            except BaseException:
                raw.unregister_goal_operation(goal_state)
                raise
        else:
            raise ValueError(f"Unsupported goal action: {action}")

        self._goal_state = goal_state
        seen_running = False
        active_turn = True
        completed_turn = False
        terminal_goal = False
        child_reads: list[asyncio.Task] = []
        try:
            while True:
                notification = await raw.next_goal_notification(goal_state)
                if getattr(notification, "method", None) == "turn/completed":
                    active_turn = False
                    completed_turn = True
                for event in self._map_notification(notification, state):
                    if event.type == "goal_update":
                        terminal_goal = event.data.get("status") in {
                            "paused", "blocked", "usageLimited", "budgetLimited", "complete", "cleared",
                        }
                    if event.type == "status":
                        status = str(event.data.get("status") or "")
                        if status == "running":
                            active_turn = True
                            if seen_running:
                                continue
                            seen_running = True
                        elif status in {"done", "failed", "cancelled"}:
                            active_turn = False
                            completed_turn = True
                            # Physical turn completion is not goal completion.
                            continue
                    await event_queue.put(event)
                    self._schedule_subagent_read(client, event, state, event_queue, child_reads)
                # SDK reader state can run ahead of this consumer. Finish only
                # after consuming both the terminal goal and its final turn,
                # otherwise queued text and goal updates are silently dropped.
                if terminal_goal and completed_turn and not active_turn:
                    break
            if child_reads:
                await asyncio.gather(*child_reads)
            await event_queue.put(InternalEvent(type="status", data={"status": "done"}))
        except asyncio.CancelledError:
            self._cancel_sdk_interactions()
            await raw.cancel_goal_operation(goal_state)
            await event_queue.put(InternalEvent(
                type="goal_update", data={"objective": objective, "status": "paused"},
            ))
            raise
        finally:
            for task in child_reads:
                if not task.done():
                    task.cancel()
            if child_reads:
                await asyncio.gather(*child_reads, return_exceptions=True)
            raw.unregister_goal_operation(goal_state)
            self._goal_state = None

    @staticmethod
    async def _start_collaboration_turn(
        client: Any,
        thread: Any,
        prompt: str,
        *,
        model: str | None,
        reasoning_effort: str | None,
        plan_mode: bool,
        turn_handle_type: Any,
        images: list[EngineImage] | None = None,
    ) -> Any:
        """Start a native Codex collaboration-mode turn.

        The app-server protocol exposes ``turn/start.collaborationMode``, but
        current openai-codex releases still omit it from ``AsyncThread.turn``.
        Prefer the public argument once a future SDK adds it; until then use
        the SDK's raw turn-start seam while preserving its early subscription.
        """
        if not model:
            raise RuntimeError("Codex SDK native plan mode requires an explicit model")
        mode = {
            "mode": "plan" if plan_mode else "default",
            "settings": {
                "model": model,
                "reasoning_effort": reasoning_effort,
                "developer_instructions": None,
            },
        }
        try:
            public_parameters = inspect.signature(thread.turn).parameters
        except (TypeError, ValueError):
            public_parameters = {}
        if "collaboration_mode" in public_parameters:
            return await thread.turn(
                codex_sdk_input(prompt, images),
                model=model,
                collaboration_mode=mode,
            )

        async_client = getattr(client, "_client", None)
        if async_client is None:
            raise RuntimeError("The current openai-codex SDK does not support native plan mode")
        params = {"collaborationMode": mode}
        start_with_subscription = getattr(async_client, "_start_turn", None)
        if callable(start_with_subscription):
            started, subscription = await start_with_subscription(
                thread.id,
                codex_wire_input(prompt, images),
                params=params,
                for_handle=True,
            )
            return turn_handle_type(
                client,
                thread.id,
                str(started.turn.id),
                _subscription=subscription,
            )

        start_turn = getattr(async_client, "turn_start", None)
        if not callable(start_turn):
            raise RuntimeError("The current openai-codex SDK does not support native plan mode")
        started = await start_turn(thread.id, codex_wire_input(prompt, images), params=params)
        return turn_handle_type(client, thread.id, str(started.turn.id))

    def _build_approval_handler(
        self,
        event_queue: asyncio.Queue[InternalEvent | None],
        loop: asyncio.AbstractEventLoop,
        session_id: str,
        *,
        approval_mode: str = "",
    ) -> Any:
        """Expose ACP interactions as async and synchronous SDK callbacks.

        Shared workers use async_handler without blocking their SDK reader.
        The callable wrapper also supports direct synchronous SDK consumers.
        """
        approval_methods = {
            "item/commandExecution/requestApproval",
            "item/fileChange/requestApproval",
        }
        self.configure_interaction_policy({"approval_mode": approval_mode})

        async def async_handler(method: str, params: Any) -> dict:
            user_input = method in {
                "item/tool/requestUserInput", "mcpServer/elicitation/request",
            }
            if method not in approval_methods and not user_input:
                return {}
            if user_input:
                return await self._ask_user_input(event_queue, session_id, method, params or {}, approval_mode)
            result = await self._ask_approval(event_queue, session_id, method, params or {})
            return {"decision": "accept" if result else "deny"}

        def handler(method: str, params: Any) -> dict:
            if method not in approval_methods and method not in {
                "item/tool/requestUserInput", "mcpServer/elicitation/request",
            }:
                return {}
            if loop.is_closed() or not loop.is_running():
                return deny_idle_request(method, params)
            response = async_handler(method, params)
            try:
                future = asyncio.run_coroutine_threadsafe(response, loop)
            except RuntimeError:
                response.close()
                if loop.is_closed():
                    return deny_idle_request(method, params)
                raise
            try:
                return future.result(timeout=300)
            except Exception:
                future.cancel()
                return deny_idle_request(method, params)

        handler.async_handler = async_handler
        return handler

    async def _ask_user_input(
        self, event_queue: asyncio.Queue, session_id: str,
        method: str, params: dict[str, Any], approval_mode: str,
    ) -> dict[str, Any]:
        """Bridge native Codex question/form callbacks through ACP elicitation."""
        interaction_id = str(uuid.uuid4())
        response = None
        if method == "item/tool/requestUserInput":
            questions = params.get("questions") or []
            if not questions or any(
                not isinstance(question, dict) or not question.get("id")
                or question.get("isSecret") for question in questions
            ):
                return {"answers": {}}
            event = codex_user_input_request(interaction_id, params)
            event.data["tool_call_id"] = str(params.get("itemId") or interaction_id)
        else:
            if params.get("mode", "form") != "form":
                return {"action": "decline", "content": None, "_meta": None}
            requested_schema = params.get("requestedSchema")
            if not isinstance(requested_schema, dict):
                return {"action": "decline", "content": None, "_meta": None}
            event = elicitation_request(
                interaction_id=interaction_id,
                message=str(params.get("message") or "需要你的输入"),
                requested_schema=requested_schema,
            )
            # Native auto-review handles command approvals separately from MCP consent.
            runtime_mode = self.runtime_permission_mode()
            if approval_mode in {"", "auto_review"} and (
                not runtime_mode or runtime_mode == "ask" or decode_permission_selection(runtime_mode) is not None
            ):
                response = automatic_response(event.data, True)
        if response is None:
            event.data["session_id"] = str(params.get("threadId") or session_id)
            response = await self.request_interaction(event, event_queue.put)
        action = response.get("action")
        content = response.get("content")
        if method == "item/tool/requestUserInput":
            answers = {}
            if action == "accept" and isinstance(content, dict):
                for question in questions:
                    key = str(question["id"])
                    value = content.get(key)
                    if isinstance(value, str):
                        answers[key] = {"answers": [value]}
                    elif isinstance(value, list) and all(isinstance(item, str) for item in value):
                        answers[key] = {"answers": value}
            return {"answers": answers}
        return {
            "action": action if action in {"accept", "decline", "cancel"} else "cancel",
            "content": content if action == "accept" and isinstance(content, dict) else None,
            "_meta": None,
        }

    async def _ask_approval(
        self,
        event_queue: asyncio.Queue[InternalEvent | None],
        session_id: str,
        method: str,
        params: dict[str, Any],
    ) -> bool:
        """Ask the user to allow/deny a Codex approval request (ACP-shaped)."""
        runtime_decision = self.runtime_permission_decision()
        if runtime_decision is not None:
            return runtime_decision
        raw = params if isinstance(params, dict) else {}
        if method == "item/fileChange/requestApproval":
            tool_name = "Edit"
            title = "文件修改"
            tool_input = raw
        else:
            tool_name = "Bash"
            proposed = raw.get("proposed_exec") or {}
            command = (
                raw.get("command")
                or (proposed.get("command") if isinstance(proposed, dict) else None)
                or ""
            )
            title = f"执行命令: {command[:120]}" if command else "执行命令"
            tool_input = {"command": command} if command else raw
        signature = permission_signature(tool_name, tool_input)
        session_allow = getattr(self, "_permission_session_allow", None)
        if session_allow is None:
            session_allow = set()
            self._permission_session_allow = session_allow
        session_reject = getattr(self, "_permission_session_reject", None)
        if session_reject is None:
            session_reject = set()
            self._permission_session_reject = session_reject
        if signature and signature in session_allow:
            return True
        if signature and signature in session_reject:
            return False
        event = permission_request(
            interaction_id=str(uuid.uuid4()),
            session_id=str(raw.get("threadId") or session_id or "codex-sdk"),
            tool_call={
                "tool_call_id": str(raw.get("approval_id") or uuid.uuid4()),
                "title": title,
                "name": tool_name,
                "raw_input": raw,
            },
            options=[
                {"option_id": "allow_once", "name": "允许一次", "kind": "allow_once"},
                {"option_id": "allow_for_session", "name": "允许本次运行", "kind": "allow_for_session"},
                {"option_id": "reject_once", "name": "拒绝", "kind": "reject_once"},
                {"option_id": "reject_for_session", "name": "拒绝本次运行", "kind": "reject_for_session"},
            ],
        )
        response = await self.request_interaction(event, event_queue.put)
        outcome = response.get("outcome") or {}
        option_id = str(outcome.get("option_id") or "")
        if option_id == "allow_for_session" and signature:
            session_allow.add(signature)
        elif option_id == "reject_for_session" and signature:
            session_reject.add(signature)
        return option_id in {"allow_once", "allow_for_session"}

    async def stop(self) -> None:
        self._stop_requested = True
        # Keep ownership before awaiting the pump: the outer stream may clear
        # its fields while still waiting for this lease's cleanup to finish.
        lease = self._client_lease
        if self._retry_wait_task is not None:
            self._retry_wait_task.cancel()
        # Goal cancellation sends pause/interrupt RPCs. Unblock the SDK reader
        # first if it is waiting for an approval, so it can receive those replies.
        self._cancel_sdk_interactions()
        if self._stream_task is not None and not self._stream_task.done():
            self._stream_task.cancel()
            await asyncio.gather(self._stream_task, return_exceptions=True)
            self._stream_task = None
        self._client_lease = None
        self._client = None
        self._cancel_sdk_interactions()
        if lease is not None:
            await get_codex_client_pool().discard(lease)
        self._running = False

    def _cancel_sdk_interactions(self) -> None:
        for future in list(getattr(self, "_pending_interaction_responses", {}).values()):
            if not future.done():
                future.cancel()

    async def respond_interaction(self, request: dict, response: dict) -> bool:
        interaction_id = str(request.get("interaction_id") or "")
        pending = getattr(self, "_pending_interaction_responses", {})
        if interaction_id not in pending:
            return False
        return await super().respond_interaction(request, response)

    async def inject_response(self, tool_use_id: str, content: str) -> None:
        logger.warning("inject_response is not supported by CodexSDKEngine")

    @property
    def supports_vision(self) -> bool:
        return True

    @property
    def supports_process_reuse(self) -> bool:
        return True

    @property
    def supports_resume(self) -> bool:
        return True

    @property
    def supports_interactive(self) -> bool:
        return True  # Same-thread turns accept ordinary user messages mid-run

    @property
    def supports_live_step_message(self) -> bool:
        return True

    @property
    def supports_thinking_effort(self) -> bool:
        """``config.model_reasoning_effort`` supports a per-turn override."""
        return True

    @property
    def supports_plan_mode(self) -> bool:
        """Codex app-server accepts native ``collaborationMode`` turns."""
        return True

    @property
    def supports_goal_mode(self) -> bool:
        """Codex app-server persists goals and automatically continues turns."""
        return True

    # --- ACP 会话 / 审批契约（非 ACP 引擎：用自己的传输实现等价语义） ---

    #: spawn 实际产出的 ACP 词汇事件（声明 = 实际；无原生来源不合成）。
    acp_events: frozenset[str] = frozenset({
        "subagent",
        "agent_message_chunk",
        "agent_thought_chunk",
        "tool_call",
        "tool_call_update",
        "plan",
        "usage_update",
        "interaction_request",
        "live_message",
        "status",
        "session_started",
        "compacted",
        "error",
        "acp_raw",
    })

    @property
    def supports_sessions(self) -> bool:
        """SDK 的 thread_resume 原生支持按 thread_id 恢复会话。"""
        return True

    @property
    def supports_session_fork(self) -> bool:
        """The official SDK exposes ``thread_fork`` as a native primitive."""
        return True

    async def fork_session(
        self,
        session_id: str,
        cwd: str,
        *,
        fork_point: str | None = None,
        model: str | None = None,
        provider_id: str | None = None,
    ) -> str | None:
        """Fork a persisted Codex thread and return the new thread id."""
        if not session_id:
            return None
        from openai_codex import AsyncCodex, CodexConfig

        override = self.get_binary_override()
        provider_runtime = self.resolve_provider_runtime(
            provider_id=provider_id or "",
            model=model,
        )
        client = AsyncCodex(config=CodexConfig(
            codex_bin=override or None,
            cwd=cwd or None,
            config_overrides=provider_runtime.engine_config,
            env=(provider_runtime.child_env() if provider_runtime.provider_id or provider_runtime.has_execution_context else None),
        ))
        try:
            thread = await client.thread_fork(
                session_id,
                cwd=cwd or None,
                model=provider_runtime.model or None,
            )
            forked_id = str(thread.id)
            return forked_id if forked_id and forked_id != session_id else None
        finally:
            close = getattr(client, "close", None)
            if callable(close):
                await close()

    @property
    def supports_tool_approval(self) -> bool:
        """SDK approval_handler 桥接审批回调到 interaction_request，原生审批语义。"""
        return True

    async def create_session(
        self,
        cwd: str,
        add_dirs: list[str] | None = None,
        mcp_servers: list | None = None,
    ) -> str | None:
        """无法脱离提示词创建空会话；会话在首次 spawn（thread_start）时建立。"""
        logger.info("CodexSDK create_session: not supported without a prompt")
        return None

    async def resume_session(
        self,
        session_id: str,
        cwd: str,
        add_dirs: list[str] | None = None,
        mcp_servers: list | None = None,
    ) -> bool:
        """SDK thread_resume 原生恢复；spawn(session_id=...) 时实际恢复。"""
        return bool(session_id)

    async def close_session(self, session_id: str, cwd: str | None = None) -> None:
        """Close this session's active or idle transport, preserving disk history."""
        if self._client_lease is not None and self._client_lease.key[1] == session_id:
            await self.stop()
        await get_codex_client_pool().close_session(session_id, cwd)

    async def cancel_session(self, session_id: str, cwd: str | None = None) -> None:
        await self.close_session(session_id, cwd)

    async def set_config_option(
        self,
        config_id: str,
        value: str | bool,
        session_id: str | None = None,
    ) -> None:
        """配置在 spawn 时从 config_store 读取（sandbox / approval_mode / reasoning）；
        运行中修改无原生入口。"""
        return None

    async def reset_options(self, session_id: str | None = None) -> None:
        """无原生 reset；新会话从全局配置重新读取。"""
        return None

    def build_resume_params(self, session_id: str) -> dict:
        return {"session_id": session_id}
    @property
    def skill_invocation_prefix(self) -> str:
        return "$"

    def input_commands(self) -> list[dict[str, str]]:
        return workstep_input_commands(goal=True)
