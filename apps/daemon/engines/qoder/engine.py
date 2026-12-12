"""QoderSDKEngine — Qoder via the official ``qoder-agent-sdk`` Python package."""

import asyncio
from engines.core.base import EngineSkillPolicy
from engines.core.permissions import EnginePermissionPolicy
from engines.core.session_pool import exclusive_engine_run
from engines.core.process_cleanup import close_sdk_client
import importlib.metadata
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import uuid
from collections.abc import Mapping
from typing import Any, AsyncIterator

from engines.core.image_input import render_image_prompt
from engines.core.acp_base import AcpEngineBase
from engines.qoder.events import QoderSDKEventMapper
from engines.core.packages import RuntimePackage
from engines.core.base import (
    EngineInstallResult,
    EngineModel,
    install_python_package,
    sdk_turn_watchdog,
)

from engines.core.events import InternalEvent, agent_message_chunk
from engines.core.interactions import elicitation_request
from engines.core.schema import EngineConfigField, EngineConfigOption, EngineImage
from engines.qoder.config import QODER_PERMISSION_MODES
from engines.core.provider_accounts import ProviderAuth
from services.config import config_store

logger = logging.getLogger(__name__)

# Stream assistant text at sentence boundaries so TTS playback starts while
# the reply is still generating, matching CodeBuddy's live behaviour. Kept in
# this module (not in engines.core) to avoid touching shared infrastructure.
_QODER_SENTENCE_TERMINATORS = '。！？!?；;\n'


def _drain_sentences(text: str, *, final: bool = False) -> tuple[list[str], str]:
    """Split buffered text into complete sentences and the trailing fragment."""
    if not text:
        return [], ''
    if final:
        return [text], ''
    sentences: list[str] = []
    start = 0
    for index, char in enumerate(text):
        if char in _QODER_SENTENCE_TERMINATORS:
            piece = text[start:index + 1]
            if piece.strip():
                sentences.append(piece)
            start = index + 1
    return sentences, text[start:]


async def _stream_phased_messages(stream):
    """Emit assistant text at sentence boundaries with Codex-style phases.

    Complete sentences are emitted immediately as ``final_answer``; the
    unterminated tail closes with its resolved phase at the next message /
    tool-call boundary or terminal event. A message followed by more turn
    activity is progress narration (``commentary``); the last is the answer.
    Explicit-phase chunks pass through untouched.
    """
    parts: list[str] = []
    buffered_id: str | None = None
    first_ts: int | None = None

    def flush_tail(phase: str) -> list[InternalEvent]:
        nonlocal parts, buffered_id, first_ts
        if not parts:
            return []
        text = ''.join(parts)
        event = agent_message_chunk(text, phase=phase, source_item_id=buffered_id)
        if first_ts is not None:
            event.timestamp = first_ts
        parts = []
        sid, buffered_id = buffered_id, None
        first_ts = None
        return [event]

    async for event in stream:
        sid = (
            event.data.get('source_item_id')
            if event.type == 'agent_message_chunk'
            and not event.data.get('phase') else None
        )
        if sid is not None:
            if buffered_id is not None and sid != buffered_id:
                for item in flush_tail('commentary'):
                    yield item
            if first_ts is None:
                first_ts = event.timestamp
            parts.append(str((event.data.get('content') or {}).get('text', '')))
            buffered_id = sid
            sentences, rest = _drain_sentences(''.join(parts))
            parts = [rest] if rest else []
            for sentence in sentences:
                yield agent_message_chunk(
                    sentence, phase='final_answer', source_item_id=sid,
                )
            continue
        if event.type == 'agent_message_chunk':
            for item in flush_tail('commentary'):
                yield item
            yield event
            continue
        if event.type in {
            'tool_call', 'tool_call_update', 'agent_thought_chunk', 'user_message_chunk',
        }:
            for item in flush_tail('commentary'):
                yield item
            yield event
            continue
        if event.type == 'live_message':
            for item in flush_tail('final_answer'):
                yield item
            yield event
            continue
        if event.type == 'error' or (
            event.type == 'status' and event.data.get('status') in {'done', 'stopped'}
        ):
            for item in flush_tail('final_answer'):
                yield item
            yield event
            continue
        yield event
    for item in flush_tail('final_answer'):
        yield item


# Qoder 官方模型别名，仅在运行时未安装/二进制缺失时作为兜底目录；
# 账号实际可用的模型以 ``QoderSDKClient.get_available_models()`` 实时返回为准。
QODER_MODEL_ALIASES: tuple[tuple[str, str], ...] = (
    ("auto", "Auto（按任务自动选择）"),
    ("performance", "Performance（高性能）"),
    ("efficient", "Efficient（均衡）"),
    ("lite", "Lite（轻量快速）"),
    ("ultimate", "Ultimate（最强推理）"),
)


class QoderSDKEngine(QoderSDKEventMapper, AcpEngineBase):
    """Qoder driven by the official ``qoder-agent-sdk`` Python package.

    The SDK launches the ``qodercli`` binary as a child process (stream-json
    protocol) — no shell wrapper, no ACP bridge. The SDK wheel bundles a
    platform-matched ``qodercli`` runtime, so no separate CLI install is
    required. This adapter drives the SDK's async ``query()`` API and maps its
    messages to internal events.

    Authentication priority: stored PAT → ``QODER_PERSONAL_ACCESS_TOKEN`` env
    → local ``qodercli`` login (``qodercli_auth()``).
    """

    async def set_permission_mode(self, mode: str) -> None:
        await super().set_permission_mode(mode)
        client = self._client
        if client is None:
            return
        mapped = (
            self.permission_config_overrides(mode).get("permission_mode", "")
            if mode
            else str(
                (await asyncio.to_thread(config_store.get_qoder_sdk_config))
                .get("permission_mode")
                or "default"
            )
        )
        await client.set_permission_mode(mapped)

    ENGINE_ID = "qoder_sdk"
    ENGINE_MODE = "sdk"
    COORDINATOR_PRIORITY = 50
    ENGINE_ICON = "qoder"
    ENGINE_COLOR = "#0891b2"
    PROVIDER_AUTH = (ProviderAuth('qoder-pat', 'Qoder · PAT', 'key', quota=True),)
    SUPPORTS_QUOTA = True
    QUOTA_TIMEOUT_SECONDS = 12
    SKILL_POLICY = EngineSkillPolicy.QODER_PLUGIN
    PERMISSION_POLICY = EnginePermissionPolicy(
        overrides={
            'read-only': {'permission_mode': 'plan'},
            'workspace-write': {'permission_mode': 'acceptEdits'},
            'danger-full-access': {'permission_mode': 'bypassPermissions'},
            'auto': {'permission_mode': 'auto'},
            'ask': {'permission_mode': 'default'},
        },
        plan_overrides={'permission_mode': 'plan'},
        consent_key='permission_mode',
        consent_values={'plan': False, 'auto': None, 'bypassPermissions': True, 'deny': False, 'deny_all': False, 'read-only': False},
    )
    supports_mcp = True
    SYSTEM_PROMPT_MODE = "system"
    RUNTIME_PACKAGE = RuntimePackage(
        'qoder-agent-sdk',
        'pypi',
        import_modules=('qoder_agent_sdk',),
    )
    UPDATE_PACKAGE = "qoder-agent-sdk"

    def resolve_provider_id(self, provider_id=None):
        pinned = getattr(self, "_pinned_provider_id", None)
        if pinned is not None:
            return pinned
        selected = str(provider_id or "").strip()
        get_binding = getattr(config_store, "get_engine_provider", None)
        return selected or (get_binding(self.ENGINE_ID) if callable(get_binding) else "")

    def __init__(self):
        super().__init__()
        self._running = False
        self._receive_task: asyncio.Task | None = None
        self._client = None

    # --- Engine discovery ---

    @staticmethod
    def _sdk_available() -> bool:
        try:
            import qoder_agent_sdk  # noqa: F401
            return True
        except Exception:
            return False

    @staticmethod
    def is_installed() -> bool:
        if not QoderSDKEngine._sdk_available():
            return False
        return QoderSDKEngine.resolve_binary() is not None

    _STATUS_TTL = 300.0
    _status_cache: tuple[float, bool] | None = None

    @classmethod
    def is_configured(cls) -> bool:
        get_binding = getattr(config_store, "get_engine_provider", None)
        binding = get_binding(cls.ENGINE_ID) if callable(get_binding) else ""
        if binding:
            provider = config_store.get_provider(binding)
            return bool(provider and provider.get("enabled", True) and cls.supports_provider(provider)
                        and provider.get("api_key"))
        config = config_store.get_qoder_sdk_config()
        if str(config.get("personal_access_token") or "").strip():
            return True
        if str(os.environ.get("QODER_PERSONAL_ACCESS_TOKEN") or "").strip():
            return True
        binary = cls.resolve_binary()
        if not binary:
            return False
        now = time.monotonic()
        if cls._status_cache is not None and now - cls._status_cache[0] < cls._STATUS_TTL:
            return cls._status_cache[1]
        try:
            result = subprocess.run(
                [binary, "status"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            ok = result.returncode == 0 and "not logged in" not in (
                f"{getattr(result, 'stdout', '')}\n{getattr(result, 'stderr', '')}"
            ).lower()
        except (OSError, subprocess.SubprocessError):
            ok = False
        cls._status_cache = (now, ok)
        return ok

    @staticmethod
    def get_version() -> str | None:
        try:
            return importlib.metadata.version("qoder-agent-sdk")
        except importlib.metadata.PackageNotFoundError:
            return None

    @staticmethod
    def resolve_binary() -> str | None:
        """Resolve qodercli binary: override → QODERCLI_PATH → SDK bundled → PATH.

        The SDK wheel ships a platform-matched ``_bundled/qodercli`` binary,
        so no separate qodercli install is required (SDK lookup order mirrors
        ``QoderAgentOptions.cli_path`` → ``QODERCLI_PATH`` → bundled → PATH).
        """
        override = QoderSDKEngine.get_binary_override()
        if override is not None:
            return override if os.path.isfile(override) else None
        env_bin = os.environ.get("QODERCLI_PATH")
        if env_bin and os.path.isfile(env_bin):
            return env_bin
        try:
            import qoder_agent_sdk
            bundled = Path(qoder_agent_sdk.__file__).parent / "_bundled" / (
                "qodercli.exe" if os.name == "nt" else "qodercli"
            )
            if bundled.is_file():
                return str(bundled)
        except Exception:
            pass
        return shutil.which("qodercli")

    @staticmethod
    def install_command() -> str:
        return "pip install qoder-agent-sdk"

    @staticmethod
    def third_party_terms_url() -> str:
        return "https://qoder.com/product-service"

    @staticmethod
    def requires_third_party_terms_acceptance() -> bool:
        return True

    async def install(self) -> EngineInstallResult:
        """Install the official ``qoder-agent-sdk`` Python package."""
        return await install_python_package("qoder-agent-sdk")

    # --- Config schema (backend-driven settings form) ---

    @classmethod
    def config_schema(cls) -> list[EngineConfigField]:
        return [
            EngineConfigField(
                key="personal_access_token",
                label="Personal Access Token",
                type="password",
                placeholder="qoder.com/account/integrations 生成的 PAT",
                sensitive=True,
                help="留空则读取环境变量 QODER_PERSONAL_ACCESS_TOKEN；"
                "都为空时复用本机 qodercli 登录。",
            ),
            EngineConfigField(
                key="permission_mode",
                category="mode",
                label="权限模式",
                label_key="approval",
                chat_menu_hidden_values=("plan",),
                type="select",
                options=tuple(
                    EngineConfigOption(
                        mode,
                        mode,
                        label_key={
                            "default": "standard",
                            "acceptEdits": "autoEdit",
                            "bypassPermissions": "bypass",
                            "plan": "plan",
                            "dontAsk": "noAsk",
                            "auto": "autoReview",
                        }.get(mode, ""),
                    )
                    for mode in sorted(QODER_PERMISSION_MODES)
                ),
                default="default",
                required=True,
                confirm_values=("bypassPermissions",),
                help="bypassPermissions 跳过全部权限检查，需要明确确认。",
            ),
            EngineConfigField(
                key="allowed_tools",
                label="工具白名单",
                type="textarea",
                placeholder="如 Read, Write, Edit, Glob, Grep, Bash",
                affects_connection=False,
                help="逗号分隔；白名单内工具自动授权，留空使用 SDK 默认。",
            ),
            EngineConfigField(
                key="max_turns",
                label="最大轮数",
                type="number",
                placeholder="留空为 SDK 默认",
                number_min=1,
                number_max=100,
                affects_connection=False,
                help="Agent 最多执行的工具调用轮数。",
            ),
            EngineConfigField(
                key="include_partial_messages",
                label="流式输出",
                type="checkbox",
                default=True,
                affects_connection=False,
                help="开启后实时推送文本/思考增量（打字机效果）。",
            ),
        ]

    def get_config_values(self) -> dict:
        config = config_store.get_qoder_sdk_config()
        return {
            "personal_access_token": "",  # masked
            "permission_mode": config["permission_mode"] or "default",
            "allowed_tools": config["allowed_tools"] or "",
            "max_turns": config["max_turns"] or "",
            "include_partial_messages": (
                "true" if config["include_partial_messages"] else "false"
            ),
        }

    def get_config_secrets(self) -> dict[str, bool]:
        config = config_store.get_qoder_sdk_config()
        return {"personal_access_token": bool(config["personal_access_token"])}

    def set_default_model(self, model: str) -> None:
        config = config_store.get("qoder_sdk_engine", {})
        config_store.set("qoder_sdk_engine", {**config, "model": model})
        super().set_default_model(model)

    def reveal_config_value(self, key: str) -> str | None:
        if key == "personal_access_token":
            return config_store.get_qoder_sdk_config().get(
                "personal_access_token"
            ) or None
        return None

    async def save_config_values(
        self,
        values: dict,
        clear: dict[str, bool] | None = None,
        confirmed: dict[str, bool] | None = None,
    ) -> None:
        clear = clear or {}
        confirmed = confirmed or {}
        mode = str(values.get("permission_mode") or "default").strip()
        if mode not in QODER_PERMISSION_MODES:
            raise ValueError("Unsupported permission mode")
        if mode == "bypassPermissions" and not confirmed.get("permission_mode"):
            raise ValueError("bypassPermissions requires explicit confirmation of the risk")

        token: str | None = None
        if clear.get("personal_access_token"):
            token = ""
        else:
            new_token = str(values.get("personal_access_token") or "").strip()
            if new_token:
                token = new_token

        max_turns = str(values.get("max_turns") or "").strip()
        if max_turns:
            try:
                turns = int(max_turns)
            except ValueError:
                raise ValueError("Maximum number of rounds must be a positive integer")
            if turns <= 0:
                raise ValueError("Maximum number of rounds must be a positive integer")

        include_partial = str(
            values.get("include_partial_messages") or ""
        ).lower() in {"true", "1", "on"}

        current_model = config_store.get_qoder_sdk_config().get("model") or ""
        await asyncio.to_thread(
            config_store.set_qoder_sdk_config,
            personal_access_token=token,
            permission_mode=mode,
            model=current_model,
            allowed_tools=str(values.get("allowed_tools") or "").strip(),
            max_turns=max_turns,
            include_partial_messages=include_partial,
        )

    async def _connected_sdk_client(self, cwd: str, provider=None):
        """Build and connect a short-lived client for control-plane reads.

        Shared by model-catalog and quota collection. Returns ``None`` when
        the runtime is unavailable; the caller owns ``disconnect()``.
        """
        from qoder_agent_sdk import (
            QoderAgentOptions,
            QoderSDKClient,
            access_token,
            access_token_from_env,
            qodercli_auth,
        )
        binary = await asyncio.to_thread(self.resolve_binary)
        if not binary:
            return None
        config = await asyncio.to_thread(config_store.get_qoder_sdk_config)
        token = str(
            (provider or {}).get("api_key")
            or config.get("personal_access_token")
            or ""
        ).strip()
        # 鉴权优先级与 spawn 一致：供应商 PAT → 配置 PAT → 环境变量 → 本机登录。
        if token:
            auth = access_token(token)
        elif os.environ.get("QODER_PERSONAL_ACCESS_TOKEN"):
            auth = access_token_from_env()
        else:
            auth = qodercli_auth()
        client = QoderSDKClient(QoderAgentOptions(
            auth=auth,
            cwd=cwd or None,
            cli_path=binary,
            setting_sources=[],
        ))
        try:
            await client.connect()
        except BaseException:
            # 半开的连接会留下 qodercli 子进程；失败路径尽力断开。
            try:
                await client.disconnect()
            except Exception:
                pass
            raise
        return client

    async def list_models(self, cwd: str, provider=None) -> list[EngineModel]:
        """Real-time model catalog via the SDK's ``get_available_models()``.

        Falls back to the official alias list when the runtime is not
        installed, connection fails, or the catalog is empty.
        """
        aliases = [
            EngineModel(model_id, label)
            for model_id, label in QODER_MODEL_ALIASES
        ]
        if not QoderSDKEngine._sdk_available():
            return aliases
        try:
            client = await self._connected_sdk_client(cwd, provider)
        except (ImportError, Exception):
            return aliases
        if client is None:
            return aliases
        try:
            infos = await client.get_available_models()
        except Exception:
            await client.disconnect()
            return aliases
        finally:
            try:
                await client.disconnect()
            except Exception:
                pass
        models: list[EngineModel] = []
        for info in infos or []:
            if not isinstance(info, dict):
                continue
            model_id = str(info.get("value") or "").strip()
            if not model_id:
                continue
            thinking = info.get("thinking_config") or {}
            efforts = (thinking.get("enabled") or {}).get("efforts") or {}
            models.append(EngineModel(
                id=model_id,
                label=str(info.get("displayName") or model_id),
                description=str(info.get("description") or "").strip() or None,
                supported_reasoning_efforts=list(efforts) or None,
            ))
        return models or aliases

    # --- Account quota (SDK get_usage_info) ---

    @staticmethod
    def _quota_window(
        bucket: Any, *, kind: str | None = None, label: str | None = None,
    ) -> dict[str, Any] | None:
        """UsageQuotaBucket → QuotaWindow dict (used/total or percentage)."""
        if not isinstance(bucket, Mapping):
            return None

        def number(key: str) -> float | None:
            value = bucket.get(key)
            return (
                float(value)
                if isinstance(value, (int, float)) and not isinstance(value, bool)
                else None
            )

        total, used = number("total"), number("used")
        if total is None:
            total = number("cap")
        percentage = number("percentage")
        if total and used is not None:
            used_percent = used / total * 100
        elif percentage is not None:
            used_percent = percentage
        else:
            return None
        used_percent = min(100.0, max(0.0, used_percent))
        window: dict[str, Any] = {
            "used_percent": round(used_percent, 4),
            "remaining_percent": round(100.0 - used_percent, 4),
        }
        if kind:
            window["kind"] = kind
        if label:
            window["label"] = label
        return window

    def _quota_snapshot(self, usage: Mapping[str, Any]) -> dict[str, Any] | None:
        """UsageInfo → EngineQuota-shaped snapshot; None when empty."""
        data: dict[str, Any] = {"engine_id": self.ENGINE_ID}
        user_type = usage.get("userType")
        if isinstance(user_type, str) and user_type.strip():
            data["plan_type"] = user_type.strip()
        quota_exceeded = bool(usage.get("isQuotaExceeded"))
        primary = self._quota_window(usage.get("userQuota"))
        if primary is not None and quota_exceeded:
            primary["used_percent"] = 100.0
            primary["remaining_percent"] = 0.0
        if primary is not None:
            data["primary"] = primary
        groups: list[dict[str, Any]] = []
        add_on = self._quota_window(
            usage.get("addOnQuota"), kind="addon", label="Add-on",
        )
        if add_on is not None:
            groups.append({"name": "Add-on", "windows": [add_on]})
        org = usage.get("orgResourcePackage")
        if isinstance(org, Mapping) and org.get("available", True):
            org_window = self._quota_window(
                org, kind="org", label="组织资源包",
            )
            if org_window is not None:
                groups.append({"name": "组织资源包", "windows": [org_window]})
        if groups:
            data["groups"] = groups
        if primary is None and not groups:
            return None
        return data

    async def get_quota(self, cwd: str = "") -> dict[str, Any] | None:
        return await self._collect_quota(cwd)

    async def get_provider_quota(self, cwd, provider) -> dict[str, Any] | None:
        return await self._collect_quota(cwd, provider=provider)

    async def _collect_quota(self, cwd, provider=None) -> dict[str, Any] | None:
        """Account quota through a short-lived SDK connection.

        None means temporarily unavailable; SDK/CLI exceptions stay local
        because they can carry account identifiers or endpoints.
        """
        if not QoderSDKEngine._sdk_available():
            return None
        client = None

        async def build():
            nonlocal client
            client = await self._connected_sdk_client(cwd, provider)
            return client

        try:
            built = await asyncio.wait_for(
                build(), timeout=self.QUOTA_TIMEOUT_SECONDS,
            )
            usage = await asyncio.wait_for(
                built.get_usage_info(), timeout=self.QUOTA_TIMEOUT_SECONDS,
            )
        except Exception:
            logger.debug("Qoder quota collection failed", exc_info=True)
            return None
        finally:
            if client is not None:
                try:
                    await client.disconnect()
                except Exception:
                    pass
        if not isinstance(usage, Mapping):
            return None
        return self._quota_snapshot(usage)

    # --- Execution ---

    @exclusive_engine_run
    async def spawn(
        self,
        prompt: str,
        cwd: str,
        model: str | None = None,
        add_dirs: list[str] | None = None,
        session_id: str | None = None,
        images: list[EngineImage] | None = None,
        live_message_queue: asyncio.Queue | None = None,
        config_overrides: dict | None = None,
        system_prompt: str | None = None,
    ) -> AsyncIterator[InternalEvent]:
        self.require_native_credentials_allowed()
        prompt = await asyncio.to_thread(render_image_prompt, prompt, images)
        if not self._sdk_available():
            yield InternalEvent(
                type="error", data={"message": "qoder-agent-sdk not installed"}
            )
            return
        binary = await asyncio.to_thread(self.resolve_binary)
        if not binary:
            yield InternalEvent(
                type="error", data={"message": "qodercli binary not found"}
            )
            return
        if not await asyncio.to_thread(self.is_configured):
            yield InternalEvent(type="error", data={
                "message": (
                    "Sign in to Qoder with `qodercli login` or set a personal access token in Settings."
                ),
            })
            return
        try:
            from qoder_agent_sdk import (
                PermissionResultAllow,
                PermissionResultDeny,
                QoderAgentOptions,
                QoderSDKClient,
                access_token,
                access_token_from_env,
                qodercli_auth,
            )
        except Exception as exc:
            yield InternalEvent(
                type="error",
                data={"message": f"qoder-agent-sdk not installed: {exc}"},
            )
            return

        event_queue: asyncio.Queue[InternalEvent | None] = asyncio.Queue()

        async def can_use_tool(tool_name, input_data, context):
            allowed, updated_input = await self.handle_tool_permission(
                event_queue.put,
                tool_name=str(tool_name),
                tool_input=input_data if isinstance(input_data, dict) else {},
                tool_use_id=str(getattr(context, "tool_use_id", "") or uuid.uuid4()),
                title=str(getattr(context, "title", "") or ""),
                session_id=session_id or "qoder-agent-sdk",
            )
            if allowed:
                return PermissionResultAllow(updated_input=updated_input)
            return PermissionResultDeny(message="用户拒绝了该操作")

        async def on_elicitation(request):
            request_data = request if isinstance(request, dict) else {}
            if request_data.get("mode", "form") != "form":
                return {"action": "decline"}
            interaction_id = str(
                request_data.get("elicitationId") or uuid.uuid4()
            )
            event = elicitation_request(
                interaction_id=interaction_id,
                message=str(request_data.get("message") or "需要你的输入"),
                requested_schema=request_data.get("requestedSchema") or {
                    "type": "object", "properties": {},
                },
                session_id=session_id or "qoder-agent-sdk",
            )
            return await self.request_interaction(event, event_queue.put)

        stderr_lines: list[str] = []

        def on_stderr(line: str) -> None:
            """Keep the CLI's stderr so spawn failures can surface the real cause."""
            text = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', str(line)).rstrip()
            if not text:
                return
            stderr_lines.append(text)
            del stderr_lines[:-20]
            logger.warning("qoder-agent-sdk stderr: %s", text)

        config = self.merge_config_overrides(
            await asyncio.to_thread(config_store.get_qoder_sdk_config),
            config_overrides,
        )
        self.configure_interaction_policy(config)
        provider = await asyncio.to_thread(self._resolve_provider_config, (config_overrides or {}).get('provider_id'))
        token = str((provider.get("api_key") if provider else config.get("personal_access_token")) or "").strip()
        if provider and not token:
            yield InternalEvent("done", {"stop_reason": "error", "error": "Qoder PAT is required"})
            return
        if token:
            auth = access_token(token)
        elif os.environ.get("QODER_PERSONAL_ACCESS_TOKEN"):
            auth = access_token_from_env()
        else:
            auth = qodercli_auth()

        from services.skill_runtime import prepare_qoder_plugin

        plugin_dir, skill_names = await asyncio.to_thread(
            lambda: prepare_qoder_plugin(self.project_skills(cwd))
        )
        from services.coordinator_source import coordinator_source_env
        from services.conversation_context import execution_env

        from services.connectors.runtime import native_servers
        options = QoderAgentOptions(
            **({"mcp_servers": native_servers(config_overrides)} if native_servers(config_overrides) else {}),
            auth=auth,
            cwd=cwd,
            cli_path=binary,
            model=model or (None if self.use_native_test_model else config["model"] or None),
            permission_mode=config["permission_mode"] or "default",
            include_partial_messages=bool(config["include_partial_messages"]),
            can_use_tool=can_use_tool,
            on_elicitation=on_elicitation,
            stderr=on_stderr,
            plugins=[{"type": "local", "path": str(plugin_dir)}],
            skills=skill_names,
            setting_sources=[],
            env=execution_env({**os.environ, **coordinator_source_env()}),
        )
        if add_dirs:
            options.add_dirs = list(add_dirs)
        # Startup rules are part of the reusable client fingerprint. Native
        # resume/recreation must still receive them; transcript persistence
        # does not guarantee startup-option persistence.
        if system_prompt:
            options.system_prompt = {
                "type": "preset", "preset": "qodercli", "append": system_prompt,
            }
        if session_id:
            options.resume = session_id
        if config["permission_mode"] == "bypassPermissions":
            options.allow_dangerously_skip_permissions = True
        allowed = str(config.get("allowed_tools") or "").strip()
        if allowed:
            options.allowed_tools = [
                item.strip() for item in allowed.split(",") if item.strip()
            ]
        max_turns = str(config.get("max_turns") or "").strip()
        if max_turns:
            try:
                options.max_turns = int(max_turns)
            except ValueError:
                options.max_turns = None

        logger.info(
            "QoderSDKEngine spawn: binary=%s cwd=%s model=%s",
            binary, cwd, options.model,
        )

        self._running = True
        yield InternalEvent(type="status", data={"status": "running"})

        state: dict[str, Any] = {
            "emitted_text": False,
            "emitted_thinking": False,
            "streamed_text": False,
            "streamed_thinking": False,
            "session_started": False,
        }

        from engines.core.sdk_reuse import PooledSDKClient
        client = PooledSDKClient(self, QoderSDKClient, options, cwd, session_id)
        self._client = client
        try:
            await client.connect()
        except BaseException as exc:
            self._client = None
            self._running = False
            await client.abort()
            if not isinstance(exc, Exception):
                raise
            detail = "\n".join(stderr_lines[-5:]).strip()
            message = str(exc)
            if detail and detail not in message:
                message = f"{message}\n{detail}"
            yield InternalEvent(type="error", data={"message": message})
            return

        warm_session = client.lease.key[1] if client.lease.thread is not None else None
        if warm_session is not None:
            state["session_started"] = True

        turn_ended = asyncio.Event()
        end_prompt = asyncio.Event()
        input_closed = asyncio.Event()

        def _user_message(content: str) -> dict:
            return {
                "type": "user",
                "message": {"role": "user", "content": content},
                "parent_tool_use_id": None,
                "session_id": "default",
            }

        async def prompt_source() -> AsyncIterator[dict]:
            """Stream the initial prompt and live injections to the SDK.

            The SDK keeps stdin open for the whole session; ending this source
            closes stdin so the CLI finishes the turn, exits gracefully, and
            the SDK emits its stream-end frame (deterministic end, not a
            timeout).
            """
            yield _user_message(prompt)
            if live_message_queue is None:
                return
            while True:
                get_task = asyncio.create_task(live_message_queue.get())
                state["input_get_task"] = get_task
                end_task = asyncio.create_task(end_prompt.wait())
                closed_task = asyncio.create_task(input_closed.wait())
                try:
                    done, _ = await asyncio.wait(
                        {get_task, end_task, closed_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                except asyncio.CancelledError:
                    for task in (get_task, end_task, closed_task):
                        task.cancel()
                    raise
                if end_task in done or closed_task in done:
                    if get_task in done:
                        # 消息已被取出但引擎收流：补报 error，避免静默丢失。
                        message_id, _ = get_task.result()
                        await event_queue.put(InternalEvent(
                            type="live_message",
                            data={
                                "message_id": message_id,
                                "status": "error",
                                "detail": "Engine execution has ended, unable to receive new messages",
                            },
                        ))
                    else:
                        get_task.cancel()
                    return
                message_id, content = get_task.result()
                state["input_get_task"] = None
                extras: list[tuple[str, str]] = []
                while not live_message_queue.empty():
                    extras.append(live_message_queue.get_nowait())
                combined = "\n\n".join(
                    [content] + [item[1] for item in extras]
                )
                for injected_id, _ in [(message_id, content), *extras]:
                    await event_queue.put(InternalEvent(
                        type="live_message",
                        data={
                            "message_id": injected_id,
                            "status": "delivered",
                            "detail": "",
                        },
                    ))
                yield _user_message(combined)

        query_task = asyncio.create_task(client.query(prompt_source()))

        async def receive() -> None:
            try:
                async for message in client.receive_messages():
                    if self._msg_type(message) == "result":
                        turn_ended.set()
                    for event in self._map_message(message, state):
                        await event_queue.put(event)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Qoder Agent SDK query error")
                await event_queue.put(
                    InternalEvent(type="error", data={"message": str(exc)})
                )
            finally:
                input_closed.set()
                if query_task is not None:
                    try:
                        # 等输入源收尾：prompt_source 可能在收流瞬间已取出
                        # 插入消息，需先补报 error 事件，避免被 None 抢先吞掉。
                        await asyncio.wait_for(
                            asyncio.shield(query_task), timeout=5
                        )
                    except asyncio.TimeoutError:
                        query_task.cancel()
                    except asyncio.CancelledError:
                        pass
                await event_queue.put(None)

        receive_task = asyncio.create_task(receive())
        watchdog_task = asyncio.create_task(sdk_turn_watchdog(
            turn_ended,
            end_prompt.set,
            disconnect=lambda: close_sdk_client(client),
            pending_injection=(
                (lambda: not live_message_queue.empty() or client.inflight > 0
                    or (state.get("input_get_task") is not None and state["input_get_task"].done()))
                if live_message_queue is not None else None
            ),
        ))
        self._receive_task = receive_task
        finished = False
        failed = False
        # Stream complete sentences immediately as final_answer so live
        # playback starts while the reply is still generating, matching
        # CodeBuddy. The unterminated tail closes with its resolved phase at
        # the next message/tool-call boundary or terminal event.
        async def queued_events():
            while True:
                event = await event_queue.get()
                if event is None:
                    break
                yield event

        try:
            if warm_session is not None:
                yield InternalEvent(type="session_started", data={"session_id": warm_session})
            async for event in _stream_phased_messages(queued_events()):
                if event.type == "error":
                    failed = True
                yield event
            await receive_task
            finished = True
        except asyncio.CancelledError:
            yield InternalEvent(type="status", data={"status": "cancelled"})
        except Exception as exc:
            logger.exception("QoderSDKEngine spawn error")
            yield InternalEvent(type="error", data={"message": str(exc)})
        finally:
            # 收流结束：尚未投递的插入消息标记失败，避免静默丢失。
            if live_message_queue is not None:
                remaining: list[tuple[str, str]] = []
                while not live_message_queue.empty():
                    remaining.append(live_message_queue.get_nowait())
                for message_id, _ in remaining:
                    yield InternalEvent(type="live_message", data={
                        "message_id": message_id,
                        "status": "error",
                        "detail": "Engine execution has ended, unable to receive new messages",
                    })
            for task in (receive_task, query_task, watchdog_task):
                if task is not None and not task.done():
                    task.cancel()
            for task in (query_task, watchdog_task):
                if task is not None:
                    await asyncio.gather(task, return_exceptions=True)
            self._receive_task = None
            self._client = None
            self._running = False
            await client.finish(reusable=finished and not failed)

    async def stop(self) -> None:
        receive_task = self._receive_task
        self._receive_task = None
        if receive_task is not None and not receive_task.done():
            receive_task.cancel()
            await asyncio.gather(receive_task, return_exceptions=True)
        client = self._client
        self._client = None
        self._running = False
        if client is not None:
            abort = getattr(client, "abort", None)
            if abort is not None:
                await abort()
            else:
                await close_sdk_client(client)

    async def inject_response(self, tool_use_id: str, content: str) -> None:
        logger.warning("inject_response is not supported by QoderSDKEngine")

    @property
    def supports_process_reuse(self) -> bool:
        return True

    @property
    def supports_resume(self) -> bool:
        return True

    @property
    def supports_interactive(self) -> bool:
        return True  # QoderSDKClient 双向流式：运行中 query() 注入 + can_use_tool

    @property
    def supports_live_step_message(self) -> bool:
        return True

    # --- ACP 会话 / 审批契约（非 ACP 引擎：用自己的传输实现等价语义） ---

    #: spawn 实际产出的 ACP 词汇事件（声明 = 实际；无原生来源不合成）。
    acp_events: frozenset[str] = frozenset({
        "agent_message_chunk",
        "agent_thought_chunk",
        "tool_call",
        "tool_call_update",
        "usage_update",
        "interaction_request",
        "live_message",
        "status",
        "session_started",
        "subagent",
        "compacted",
        "error",
    })

    @property
    def supports_sessions(self) -> bool:
        """QoderAgentOptions.resume 原生支持按 session_id 恢复会话。"""
        return True

    @property
    def supports_tool_approval(self) -> bool:
        """can_use_tool 回调桥接审批到 interaction_request，原生审批语义。"""
        return True

    async def create_session(
        self,
        cwd: str,
        add_dirs: list[str] | None = None,
        mcp_servers: list | None = None,
    ) -> str | None:
        """无法脱离提示词创建空会话；会话在首次 spawn（system/init）时建立。"""
        logger.info("QoderSDK create_session: not supported without a prompt")
        return None

    async def resume_session(
        self,
        session_id: str,
        cwd: str,
        add_dirs: list[str] | None = None,
        mcp_servers: list | None = None,
    ) -> bool:
        """SDK resume 原生恢复；spawn(session_id=...) 时实际恢复。"""
        return bool(session_id)

    async def close_session(self, session_id: str, cwd: str | None = None) -> None:
        """关闭会话 = 断开当前 client 并结束运行中的任务。"""
        if self._running:
            await self.stop()
        await self._close_cached_session(session_id, cwd)

    async def cancel_session(self, session_id: str, cwd: str | None = None) -> None:
        """取消会话 = 断开当前 client 并结束运行中的任务。"""
        if self._running:
            await self.stop()
        await self._close_cached_session(session_id, cwd)

    async def set_config_option(
        self,
        config_id: str,
        value: str | bool,
        session_id: str | None = None,
    ) -> None:
        """配置在 spawn 时从 config_store 读取（permission_mode / model / max_turns）；
        运行中修改无原生入口。"""
        return None

    async def reset_options(self, session_id: str | None = None) -> None:
        """无原生 reset；新会话从全局配置重新读取。"""
        return None

    def build_resume_params(self, session_id: str) -> dict:
        return {"session_id": session_id}
