"""Official Antigravity ACP: preserve the host CLI's sign-in and settings.

The CLI owns keyring access. WorkStep neither reads IDE credential databases
nor copies tokens; account models arrive through ACP session configuration.
"""
import os
import json
import shutil
import sqlite3
import sys
import asyncio
import logging
import re
from contextlib import aclosing, suppress
from pathlib import Path
from urllib.parse import quote, urlsplit

import acp
from engines.antigravity.account import (
    ANTIGRAVITY_LOGIN, account_runtime, has_account, supports_isolated_account,
)
from engines.core.acp_base import AcpEngineBase
from engines.core.acp_streaming_client import ACPStreamingClient as _StreamingClient
from engines.core.base import (
    EngineConfigField,
    EngineConfigOption,
    EngineModel,
    resolve_thinking_effort,
)
from engines.core.events import InternalEvent
from engines.core.packages import RuntimePackage
from engines.core.permissions import EnginePermissionPolicy
from engines.core.plans import plan_event, subagent_event
from engines.core.login import EngineLoginSession
from engines.core.process_cleanup import finish_cleanup, terminate_owned_process
from engines.core.quota import QuotaAuthenticationRequired
from engines.core.stream_lines import iter_stream_chunks
from engines.antigravity import runtime as antigravity_runtime
from engines.antigravity.quota import read_quota
from services.config import config_store
from settings import settings

logger = logging.getLogger(__name__)

_THOUGHT_LEVEL_LABELS = {
    "low": "低",
    "medium": "中",
    "high": "高",
    "xhigh": "极高",
}
_STEP_STATUS_MAP = {
    "pending": "pending",
    "in_progress": "in_progress",
    "inprogress": "in_progress",
    "done": "completed",
    "completed": "completed",
    "skipped": "completed",
    "failed": "completed",
}
_ANTIGRAVITY_WARNING_BANNER_RE = re.compile(r"^\n?⚠\ufe0f?[ \t]+([^\r\n]+)\n?$")
_ANTIGRAVITY_VERIFICATION_ERROR_RE = re.compile(
    r"\b(?:verification\s+required|verify\s+your\s+account)\b",
    re.IGNORECASE,
)
_ANTIGRAVITY_INLINE_ERROR_RE = re.compile(
    r"(?:"
    r"\b(?:quota|rate\s+limit|usage\s+limit)\s+(?:reached|exceeded)\b"
    r"|\bplease\s+upgrade\s+your\s+subscription\b"
    r"|\byou(?:'ve|\s+have)\s+(?:reached|exceeded)\s+(?:your\s+)?(?:[\w-]+\s+)*(?:quota|limit)\b"
    r"|\b(?:model|service|server)\s+(?:is\s+)?(?:currently\s+)?(?:overloaded|at\s+capacity|unavailable)\b"
    r"|\bverification\s+required\b"
    r"|\bverify\s+your\s+account\b"
    r")",
    re.IGNORECASE,
)
_ANTIGRAVITY_NON_RETRYABLE_ERROR_RE = re.compile(
    r"(?:"
    r"\b(?:quota|usage\s+limit)\s+(?:reached|exceeded)\b"
    r"|\bplease\s+upgrade\s+your\s+subscription\b"
    r"|\bverification\s+required\b"
    r"|\bverify\s+your\s+account\b"
    r")",
    re.IGNORECASE,
)
_AGY_ERROR_STEP_TYPE = 17
_VERIFICATION_PAYLOAD_HINTS = (b"validation_url", b"appeal_url", b"google.rpc.Help")


def _antigravity_inline_error_message(text: str) -> str | None:
    match = _ANTIGRAVITY_WARNING_BANNER_RE.fullmatch(text)
    if match is None:
        return None
    message = match.group(1).strip()
    if not message or _ANTIGRAVITY_INLINE_ERROR_RE.search(message) is None:
        return None
    return message


def _safe_google_verification_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    url = value.strip()
    if not url:
        return None
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in (None, 443)
        or not (host == "google.com" or host.endswith(".google.com"))
    ):
        return None
    return url


def _collect_verification_fields(
    obj: object,
    found: dict[str, str | None],
) -> None:
    if isinstance(obj, list):
        for item in obj:
            _collect_verification_fields(item, found)
        return
    if not isinstance(obj, dict):
        return

    meta = obj.get("metadata")
    if isinstance(meta, dict):
        if found["validation_url"] is None:
            found["validation_url"] = _safe_google_verification_url(meta.get("validation_url"))
        if found["appeal_url"] is None:
            found["appeal_url"] = _safe_google_verification_url(meta.get("appeal_url"))
        if found["detail_message"] is None:
            for key in ("validation_error_message", "uiMessage"):
                msg = meta.get(key)
                if isinstance(msg, str) and msg.strip():
                    found["detail_message"] = msg.strip()
                    break

    if obj.get("@type") == "type.googleapis.com/google.rpc.Help" and isinstance(obj.get("links"), list):
        for link in obj["links"]:
            if not isinstance(link, dict):
                continue
            url = _safe_google_verification_url(link.get("url"))
            if url is None:
                continue
            host = (urlsplit(url).hostname or "").lower()
            desc = str(link.get("description") or "").lower()
            if found["help_url"] is None and (
                host != "support.google.com" or "verify" in desc or "appeal" in desc
            ):
                found["help_url"] = url

    for key in ("error", "details"):
        child = obj.get(key)
        if isinstance(child, (dict, list)):
            _collect_verification_fields(child, found)


def _extract_verification_detail_from_payload(payload: bytes) -> tuple[str | None, str | None]:
    if not payload or not any(hint in payload for hint in _VERIFICATION_PAYLOAD_HINTS):
        return None, None
    text = payload.decode("utf-8", errors="replace")
    decoder = json.JSONDecoder()
    found: dict[str, str | None] = {
        "validation_url": None,
        "appeal_url": None,
        "help_url": None,
        "detail_message": None,
    }
    pos = 0
    length = len(text)
    while pos < length:
        start = text.find("{", pos)
        if start == -1:
            break
        try:
            obj, end = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            pos = start + 1
            continue
        _collect_verification_fields(obj, found)
        if found["validation_url"] and found["detail_message"]:
            break
        pos = end
    best_url = found["validation_url"] or found["appeal_url"] or found["help_url"]
    return best_url, (found["detail_message"] if best_url else None)


def _cli_flag_value(cmd: list[str] | tuple[str, ...], *names: str) -> str | None:
    for idx, arg in enumerate(cmd):
        for name in names:
            if arg == name and idx + 1 < len(cmd):
                return cmd[idx + 1]
            prefix = f"{name}="
            if arg.startswith(prefix):
                return arg[len(prefix):]
    return None


def _antigravity_conversation_db_path(
    session_id: str,
    cmd: list[str] | tuple[str, ...],
    env: dict[str, str],
) -> Path | None:
    sid = str(session_id or "").strip()
    if not sid or "/" in sid or "\\" in sid or ".." in sid:
        return None
    raw_gemini = _cli_flag_value(cmd, "--gemini-dir", "--gemini_dir")
    gemini_dir: Path | None = None
    if raw_gemini:
        candidate = Path(raw_gemini)
        if candidate.is_absolute():
            gemini_dir = candidate
    if gemini_dir is None:
        env_gemini = str(env.get("GEMINI_HOME") or "").strip()
        if env_gemini:
            gemini_dir = Path(env_gemini)
        else:
            env_home = str(env.get("HOME") or "").strip()
            gemini_dir = (Path(env_home) if env_home else Path.home()) / ".gemini"
    raw_app_data = _cli_flag_value(cmd, "--app-data-dir", "--app_data_dir") or "antigravity-cli"
    app_data_path = Path(raw_app_data)
    if not app_data_path.is_absolute():
        app_data_path = gemini_dir / app_data_path
    return app_data_path / "conversations" / f"{sid}.db"


def _read_antigravity_verification_detail(db_path: Path | None) -> tuple[str | None, str | None]:
    if db_path is None or not db_path.is_file():
        return None, None
    uri = f"file:{quote(str(db_path))}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=1.0)
        try:
            row = conn.execute(
                "SELECT step_payload FROM steps WHERE step_type = ? ORDER BY idx DESC LIMIT 1",
                (_AGY_ERROR_STEP_TYPE,),
            ).fetchone()
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return None, None
    if not row or not isinstance(row[0], (bytes, bytearray)):
        return None, None
    return _extract_verification_detail_from_payload(bytes(row[0]))


def _enrich_verification_message(
    message: str,
    url: str | None,
    detail_message: str | None,
) -> str:
    if not url or "https://" in message:
        return message
    if detail_message and detail_message.lower() not in message.lower():
        return f"{message}: {detail_message}\n{url}"
    return f"{message}\n{url}"


def _extract_thought_levels(config_options) -> tuple[bool, list[str]]:
    option = next(
        (item for item in (config_options or []) if getattr(item, "id", None) == "thought_level"),
        None,
    )
    if option is None:
        return False, []
    values: list[str] = []
    for choice in getattr(option, "options", None) or []:
        nested = getattr(choice, "options", None)
        items = nested if nested is not None else [choice]
        for item in items:
            value = str(getattr(item, "value", "") or "").strip().lower()
            if value and value not in values:
                values.append(value)
    return True, values


def _map_antigravity_thought_level(effort: str, supported: list[str] | tuple[str, ...]) -> str | None:
    if effort in supported:
        return effort
    if effort == "minimal" and "low" in supported:
        return "low"
    if effort == "xhigh" and "high" in supported:
        return "high"
    return None


def _antigravity_prompt(raw_input: object) -> str | None:
    if not isinstance(raw_input, dict):
        return None
    for key in ("Prompt", "prompt", "Message", "message"):
        value = raw_input.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _is_antigravity_subagent_tool(title: str | None, raw_input: object) -> bool:
    normalized = "".join(ch for ch in str(title or "").lower() if ch.isalnum())
    if normalized in {"invokesubagent", "runinvokesubagent"}:
        return True
    if isinstance(raw_input, dict) and {"TypeName", "Role", "Prompt"} <= set(raw_input):
        return True
    return False


def _antigravity_plan_event(title: str | None, raw_input: object) -> InternalEvent | None:
    normalized = "".join(ch for ch in str(title or "").lower() if ch.isalnum())
    if normalized not in {"updatesteps", "runupdatesteps"} or not isinstance(raw_input, dict):
        return None
    steps = raw_input.get("steps")
    if not isinstance(steps, list):
        return None
    entries = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        content = str(step.get("title") or step.get("content") or "").strip()
        if not content:
            continue
        raw_status = str(step.get("status") or "pending").replace("-", "_").lower()
        entries.append({
            "content": content,
            "priority": str(step.get("priority") or "medium"),
            "status": _STEP_STATUS_MAP.get(raw_status, "pending"),
        })
    return plan_event(entries)


def _tool_output_text(data: dict) -> str:
    raw_output = data.get("raw_output")
    if isinstance(raw_output, str) and raw_output.strip():
        return raw_output.strip()
    if isinstance(raw_output, dict):
        for key in ("text", "output", "result", "summary", "message"):
            value = raw_output.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    content = data.get("content")
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if not isinstance(item, dict):
                continue
            block = item.get("content") if isinstance(item.get("content"), dict) else item
            text = block.get("text") if isinstance(block, dict) else None
            if isinstance(text, str) and text.strip():
                parts.append(text.strip())
        if parts:
            return "\n".join(parts)
    if raw_output not in (None, ""):
        return str(raw_output)
    return ""


class AntigravityEngine(AcpEngineBase):
    ENGINE_ID = "antigravity"
    ENGINE_ICON = "antigravity"
    ENGINE_COLOR = "#4285f4"
    PROVIDER_AUTH = (ANTIGRAVITY_LOGIN,)
    SUPPORTS_QUOTA = True
    SUPPORTS_LOGIN = True
    SUPPORTS_MANUAL_COMPACTION = True
    LOGIN_TIMEOUT_SECONDS = 300
    LOGIN_STATUS_TIMEOUT_SECONDS = 12
    _login_revision = 0
    PERMISSION_MODES = {"default", "auto", "accept-edits", "plan", "bypassPermissions"}
    THINKING_EFFORTS = ("low", "medium", "high", "xhigh")
    COMMAND = ["agy", "acp"]
    RUNTIME_PACKAGE = RuntimePackage("antigravity-cli", "native")

    @classmethod
    def native_runtime_handler(cls):
        return antigravity_runtime.native_runtime_handler()
    PERMISSION_POLICY = EnginePermissionPolicy(
        overrides={"ask": {"permission_mode": "default"},
                   "danger-full-access": {"permission_mode": "bypassPermissions"}},
        plan_overrides={"permission_mode": "plan"},
        consent_key="permission_mode", consent_default="default",
        consent_values={"default": None, "bypassPermissions": True},
    )
    # session/load replays historical content; WorkStep already owns that history.
    DROP_REPLAYED_HISTORY_ON_RESUME = True
    LIVE_INTERRUPT_ON_MESSAGE = True
    QUOTA_TIMEOUT_SECONDS = 12

    @staticmethod
    def _map_prompt_response_usage(response) -> InternalEvent | None:
        event = AcpEngineBase._map_prompt_response_usage(response)
        if event is not None:
            # agy reports uncached input separately from cache reads and writes.
            event.data["cache_input_included"] = False
        return event

    @classmethod
    def available_provider_auth(cls):
        return cls.PROVIDER_AUTH if supports_isolated_account(cls.resolve_binary()) else ()

    def build_provider_runtime(self, provider, model, protocol=None):
        if provider.get('auth_kind') == ANTIGRAVITY_LOGIN.kind:
            return account_runtime(self.resolve_binary(), provider, model)
        return super().build_provider_runtime(provider, model, protocol)

    def create_login_session(self, provider=None):
        binary = self.resolve_binary()
        if not binary:
            raise ValueError('Antigravity is not installed')
        runtime = account_runtime(binary, provider, require_login=False) if provider else None
        return _AntigravityLogin(
            binary, self.LOGIN_TIMEOUT_SECONDS, self._login_completed, runtime,
            status_timeout=self.LOGIN_STATUS_TIMEOUT_SECONDS,
        )

    @staticmethod
    def _login_completed():
        from services import engine_quota as engine_quota_service
        config_store.clear_engine_models('antigravity')
        config_store.set_engine_verified('antigravity', False)
        AntigravityEngine._login_revision += 1
        engine_quota_service.unified_quota_service.invalidate()

    def project_skill_env(self, cwd):
        return {**super().project_skill_env(cwd),
                'WORKSTEP_ENGINE_LOGIN_REVISION': str(self._login_revision)}

    async def get_quota(self, cwd=""):
        from engines.antigravity.quota import read_quota
        from engines.core.quota import QuotaUnavailable
        binary = await asyncio.to_thread(self.resolve_binary)
        if not binary:
            raise QuotaUnavailable('command_failed')
        return await read_quota(binary, cwd, self.QUOTA_TIMEOUT_SECONDS)

    async def get_provider_quota(self, cwd, provider):
        from engines.antigravity.quota import read_quota

        binary = await asyncio.to_thread(self.resolve_binary)
        runtime = await asyncio.to_thread(account_runtime, binary, provider)
        return await read_quota(binary, runtime.env["HOME"], self.QUOTA_TIMEOUT_SECONDS,
                                env=runtime.child_env(), account=True)

    @classmethod
    def get_binary_override(cls):
        return super().get_binary_override() or os.getenv("ANTIGRAVITY_BIN") or None

    @staticmethod
    def resolve_binary():
        override = AntigravityEngine.get_binary_override()
        if override is not None:
            return override if os.path.isfile(override) else None
        managed = antigravity_runtime.managed_binary()
        if managed.is_file():
            return str(managed)
        binary = shutil.which("agy")
        if binary:
            return binary
        candidates = [Path.home() / ".local" / "bin" / "agy"]
        if sys.platform == "win32":
            candidates.insert(0, Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "agy" / "bin" / "agy.exe")
        return next((str(path) for path in candidates if path.is_file()), None)

    @staticmethod
    def is_installed():
        return AntigravityEngine.resolve_binary() is not None

    @staticmethod
    def is_configured():
        # Cached OAuth/keyring/API/enterprise credentials belong to the CLI.
        # The normal connection test verifies that authentication actually works.
        return AntigravityEngine.is_installed()

    @staticmethod
    def get_version():
        binary = AntigravityEngine.resolve_binary()
        if not binary:
            return None
        return antigravity_runtime.binary_version(Path(binary))

    def get_command(self):
        binary = self.resolve_binary()
        if not binary:
            return []
        command = [binary, "acp"]
        if self.get_permission_mode() == "auto":
            command.append("--dangerously-skip-permissions")
        return command

    def get_permission_mode(self):
        config = getattr(self, "_active_permission_config", None)
        if config is None:
            config = self._permission_config()
        return "auto" if config["permission_mode"] == "bypassPermissions" else "ask"

    def runtime_permission_decision(self):
        config = getattr(self, "_active_permission_config", None)
        if config is not None:
            return self.configured_permission_decision(config)
        return super().runtime_permission_decision()

    @classmethod
    def config_schema(cls):
        return [
            EngineConfigField(
                key="permission_mode", label="权限模式", type="select", category="mode",
                label_key="approval",
                settings_hidden_values=("plan",),
                chat_menu_hidden_values=("plan",),
                options=(EngineConfigOption("default", "跟随 Antigravity 规则", label_key="engineDefault"),
                         EngineConfigOption("auto", "自动审核", label_key="autoReview"),
                         EngineConfigOption("accept-edits", "自动编辑", label_key="autoEdit"),
                         EngineConfigOption("plan", "计划模式", label_key="plan"),
                         EngineConfigOption("bypassPermissions", "全权限（免审批）", label_key="bypass")),
                default="default", required=True, confirm_values=("bypassPermissions",),
                help="自动审核由引擎判断安全操作；自动编辑仅放行工作区编辑；计划模式由聊天计划开关控制；全权限免审批。",
            ),
            EngineConfigField(
                key="thinking_effort",
                model_capability="supported_reasoning_efforts",
                label="思考强度",
                type="select",
                options=tuple(
                    EngineConfigOption(level, _THOUGHT_LEVEL_LABELS[level])
                    for level in cls.THINKING_EFFORTS
                ),
                placeholder="默认不覆盖",
                affects_connection=False,
                help="默认思考深度（thought_level）；未选择时跟随模型默认。",
            ),
        ]

    def get_config_values(self):
        mode = config_store.get("antigravity_permission_mode", "default")
        raw_engine = config_store.get("antigravity_engine", {})
        effort = str(raw_engine.get("thinking_effort") or "").strip().lower() if isinstance(raw_engine, dict) else ""
        return {
            "permission_mode": mode if mode in self.PERMISSION_MODES else "default",
            "thinking_effort": effort if effort in self.THINKING_EFFORTS else "",
        }

    async def save_config_values(self, values, clear=None, confirmed=None):
        clear = clear or {}
        confirmed = confirmed or {}
        if "permission_mode" in values or clear.get("permission_mode"):
            mode = "default" if clear.get("permission_mode") else values["permission_mode"]
            if mode not in self.PERMISSION_MODES:
                raise ValueError("Unsupported Antigravity permission mode")
            if mode == "bypassPermissions" and not confirmed.get("permission_mode"):
                raise ValueError("Full access requires explicit risk confirmation")
            await asyncio.to_thread(config_store.set, "antigravity_permission_mode", mode)
            self.configure_interaction_policy({"permission_mode": mode})
        if "thinking_effort" in values or clear.get("thinking_effort"):
            effort = "" if clear.get("thinking_effort") else str(values.get("thinking_effort") or "").strip().lower()
            if effort == "auto":
                effort = ""
            if effort and effort not in self.THINKING_EFFORTS:
                raise ValueError("Unsupported Antigravity thinking effort")
            def save_effort():
                existing = config_store.get("antigravity_engine", {})
                updated = dict(existing) if isinstance(existing, dict) else {}
                updated["thinking_effort"] = effort
                config_store.set("antigravity_engine", updated)
            await asyncio.to_thread(save_effort)

    async def list_models(self, cwd: str, provider=None) -> list[EngineModel]:
        """Read account models and each model's supported thought_level options."""
        cmd = await asyncio.to_thread(self.get_command)
        if not cmd:
            return []
        runtime = await asyncio.to_thread(account_runtime, cmd[0], provider) if provider else None
        if runtime:
            cmd = [*cmd, *runtime.engine_config]
        handler = _StreamingClient()
        async with acp.spawn_agent_process(
            handler,
            cmd[0],
            *cmd[1:],
            cwd=cwd,
            env=runtime.child_env() if runtime else os.environ,
        ) as (client, process):
            self._process = process
            self._running = True
            try:
                self._initialize_response = await client.initialize(
                    protocol_version=acp.PROTOCOL_VERSION,
                    client_capabilities=self._client_capabilities(),
                    client_info={"name": "WorkStep", "version": settings.version},
                )
                session = await client.new_session(
                    cwd=cwd,
                    additional_directories=[],
                    mcp_servers=[],
                )
                session_id = getattr(session, "session_id", None)
                session_options = getattr(session, "config_options", None) or []
                model_option = next(
                    (option for option in session_options if getattr(option, "id", None) == "model"),
                    None,
                )
                if model_option is None:
                    return []
                has_initial_tl, initial_levels = _extract_thought_levels(session_options)
                can_probe_model = bool(session_id and callable(getattr(client, "set_config_option", None)))
                models: list[EngineModel] = []
                for option in model_option.options:
                    nested = getattr(option, "options", None)
                    choices = nested if nested is not None else [option]
                    for choice in choices:
                        supported = initial_levels if has_initial_tl and initial_levels else None
                        if can_probe_model:
                            try:
                                resp = await client.set_config_option(
                                    config_id="model",
                                    session_id=session_id,
                                    value=choice.value,
                                )
                                has_tl, levels = _extract_thought_levels(getattr(resp, "config_options", None))
                                supported = levels if has_tl and levels else None
                            except Exception:
                                logger.debug("Failed to probe thought_level for model %s", choice.value)
                        models.append(
                            EngineModel(
                                id=choice.value,
                                label=choice.name,
                                description=choice.description,
                                supported_reasoning_efforts=supported,
                            )
                        )
                if session_id and callable(getattr(client, "close_session", None)):
                    with suppress(Exception):
                        await client.close_session(session_id=session_id)
                return models
            finally:
                self._running = False
                self._process = None

    def _permission_config(self, overrides=None):
        config = self.get_config_values()
        config.update(self.permission_config_overrides(self.runtime_permission_mode() or ""))
        config = self.merge_config_overrides(config, overrides)
        if config["permission_mode"] not in self.PERMISSION_MODES:
            raise ValueError("Unsupported Antigravity permission mode")
        effort = str(config.get("thinking_effort") or "").strip().lower()
        if effort == "auto":
            effort = ""
        if effort and effort not in self.THINKING_EFFORTS:
            raise ValueError("Unsupported Antigravity thinking effort")
        config["thinking_effort"] = effort
        return config

    async def spawn(self, *args, config_overrides=None, plan_mode=None, **kwargs):
        # Resolve disk-backed defaults off-loop. Step > session > engine default.
        config = await asyncio.to_thread(self._permission_config, config_overrides)
        if plan_mode is True:
            config["permission_mode"] = "plan"
        elif plan_mode is False and config["permission_mode"] == "plan":
            config["permission_mode"] = "default"
        if getattr(self, "_engine_run_active", False):
            raise RuntimeError("A same engine instance is already running")
        previous = getattr(self, "_active_permission_config", None)
        previous_decision = getattr(self, "_interaction_policy_decision", None)
        previous_interaction = getattr(self, "_interaction_effective_config", None)
        previous_subagents = getattr(self, "_subagent_calls", None)
        self._active_permission_config = config
        self._subagent_calls = {}
        self.configure_interaction_policy(config)
        try:
            async with aclosing(
                super().spawn(
                    *args,
                    config_overrides=config_overrides,
                    plan_mode=plan_mode,
                    **kwargs,
                )
            ) as stream:
                async for event in stream:
                    yield event
        finally:
            self._active_permission_config = previous
            self._interaction_policy_decision = previous_decision
            self._interaction_effective_config = previous_interaction
            self._subagent_calls = previous_subagents

    def _acp_spawn_command(self, provider_runtime, config_overrides, plan_mode) -> list[str]:
        return [*self.get_command(), *provider_runtime.engine_config]

    async def _configure_acp_session(
        self, client, session_id, opened, original_session_id, model, plan_mode, thinking_effort,
    ) -> None:
        session_options_cache = getattr(self, "_session_config_options", None)
        if session_options_cache is None:
            session_options_cache = self._session_config_options = {}
        session_config_options = getattr(opened, "config_options", None)
        if original_session_id and not session_config_options:
            session_config_options = session_options_cache.get(session_id)
        if session_config_options is not None:
            session_options_cache[session_id] = session_config_options

        model_response = await self._configure_acp_model(client, session_id, model)
        updated_options = getattr(model_response, "config_options", None)
        if updated_options is not None:
            session_config_options = updated_options
            session_options_cache[session_id] = updated_options

        await self._configure_session_mode(client, session_id, plan_mode)
        await self._configure_session_thinking_effort(
            client, session_id, thinking_effort, session_config_options,
        )

    async def _finalize_acp_turn_error(self, error_event, session_id, cmd, process_env):
        return await self._enrich_turn_error(error_event, session_id, cmd, process_env)

    async def _configure_session_mode(self, client, session_id, plan_mode):
        mode = self._active_permission_config["permission_mode"]
        # ACP ignores the CLI's global --mode. Set the native session option on
        # every turn, so reused/restored sessions cannot retain a previous plan.
        # Fail visibly if the agent rejects the mode; never run with stale policy.
        await client.set_config_option(
            config_id="mode", session_id=session_id,
            value="default" if mode == "bypassPermissions" else mode,
        )

    async def _configure_session_thinking_effort(
        self,
        client,
        session_id: str,
        thinking_effort: str | None,
        config_options=None,
    ) -> None:
        config = getattr(self, "_active_permission_config", None) or {}
        effort = resolve_thinking_effort(thinking_effort, config.get("thinking_effort"))
        if not effort:
            return
        known_options = list(config_options) if config_options else []
        if known_options:
            has_tl, supported = _extract_thought_levels(known_options)
            if not has_tl or not supported:
                return
            mapped = _map_antigravity_thought_level(effort, supported)
            if not mapped:
                return
            await client.set_config_option(
                config_id="thought_level",
                session_id=session_id,
                value=mapped,
            )
            return
        mapped = _map_antigravity_thought_level(effort, self.THINKING_EFFORTS)
        if not mapped:
            return
        try:
            await client.set_config_option(
                config_id="thought_level",
                session_id=session_id,
                value=mapped,
            )
        except Exception:
            if mapped == "xhigh":
                try:
                    await client.set_config_option(
                        config_id="thought_level",
                        session_id=session_id,
                        value="high",
                    )
                    return
                except Exception:
                    pass
            logger.warning("Antigravity session rejected thought_level=%s", mapped)

    async def _enrich_turn_error(
        self,
        error_event: InternalEvent,
        session_id: str | None,
        cmd: list[str] | tuple[str, ...],
        env: dict[str, str],
    ) -> InternalEvent:
        message = str(error_event.data.get("message") or "")
        if not session_id or "https://" in message or _ANTIGRAVITY_VERIFICATION_ERROR_RE.search(message) is None:
            return error_event
        db_path = _antigravity_conversation_db_path(session_id, cmd, env)
        url, detail_message = await asyncio.to_thread(_read_antigravity_verification_detail, db_path)
        if not url:
            return error_event
        enriched_data = dict(error_event.data)
        enriched_data["message"] = _enrich_verification_message(message, url, detail_message)
        enriched_data["verification_url"] = url
        return InternalEvent(type="error", data=enriched_data)

    def _execution_retry_delays(self, message: str) -> tuple[float, ...]:
        if _ANTIGRAVITY_NON_RETRYABLE_ERROR_RE.search(message or ""):
            return ()
        return super()._execution_retry_delays(message)

    def _map_notification(self, update) -> InternalEvent | None:
        event = super()._map_notification(update)
        if event is None:
            return None
        if event.type == "agent_message_chunk":
            content = event.data.get("content")
            text = content.get("text") if isinstance(content, dict) else None
            if isinstance(text, str):
                inline_error = _antigravity_inline_error_message(text)
                if inline_error is not None:
                    return InternalEvent(type="error", data={"message": inline_error})
        calls = getattr(self, "_subagent_calls", None)
        if calls is None:
            calls = self._subagent_calls = {}
        if event.type == "tool_call":
            data = event.data
            raw_input = data.get("raw_input")
            mapped_plan = _antigravity_plan_event(data.get("title"), raw_input)
            if mapped_plan is not None:
                return mapped_plan
            if _is_antigravity_subagent_tool(data.get("title"), raw_input):
                tool_call_id = str(data.get("tool_call_id") or "")
                input_dict = raw_input if isinstance(raw_input, dict) else {}
                role = str(input_dict.get("Role") or input_dict.get("role") or "").strip() or None
                type_name = str(input_dict.get("TypeName") or input_dict.get("type_name") or "").strip() or None
                prompt = _antigravity_prompt(input_dict)
                description = role or type_name or str(data.get("title") or "subagent")
                meta = {
                    "description": description,
                    "agent_name": role or type_name,
                    "task_type": type_name,
                    "prompt": prompt,
                }
                if tool_call_id:
                    calls[tool_call_id] = meta
                frame = subagent_event(
                    task_id=tool_call_id or description,
                    status="running",
                    stage="started",
                    description=description,
                    tool_use_id=tool_call_id or None,
                    task_type=type_name,
                    agent_name=role or type_name,
                    prompt=prompt,
                )
                frame.data["event"] = event.to_dict()
                return frame
        elif event.type == "tool_call_update":
            data = event.data
            tool_call_id = str(data.get("tool_call_id") or "")
            raw_input = data.get("raw_input")
            meta = calls.get(tool_call_id)
            if meta is not None or _is_antigravity_subagent_tool(data.get("title"), raw_input):
                input_dict = raw_input if isinstance(raw_input, dict) else {}
                role = (meta or {}).get("agent_name") or str(input_dict.get("Role") or input_dict.get("role") or "").strip() or None
                type_name = (meta or {}).get("task_type") or str(input_dict.get("TypeName") or input_dict.get("type_name") or "").strip() or None
                prompt = (meta or {}).get("prompt") or _antigravity_prompt(input_dict)
                description = (meta or {}).get("description") or role or type_name or str(data.get("title") or "subagent")
                raw_status = str(data.get("status") or "").lower()
                terminal_map = {
                    "completed": "completed",
                    "failed": "failed",
                    "error": "failed",
                    "cancelled": "stopped",
                    "canceled": "stopped",
                }
                terminal = terminal_map.get(raw_status)
                output_text = _tool_output_text(data)
                if terminal and tool_call_id:
                    calls.pop(tool_call_id, None)
                frame = subagent_event(
                    task_id=tool_call_id or description,
                    status=terminal or "running",
                    stage="notification" if terminal else "progress",
                    description=description,
                    tool_use_id=tool_call_id or None,
                    task_type=type_name,
                    agent_name=role or type_name,
                    prompt=prompt,
                    summary=output_text[:500] if terminal and output_text else None,
                    result=output_text if terminal and output_text else None,
                )
                frame.data["event"] = event.to_dict()
                return frame
        return event

    @property
    def supports_thinking_effort(self):
        return True

    @property
    def supports_vision(self):
        return self._is_acp_native

    @property
    def supports_tool_approval(self):
        return self._is_acp_native

    @property
    def supports_plan_mode(self):
        return True

    @property
    def supports_session_fork(self):
        return False


class _AntigravityLogin(EngineLoginSession):
    """Keep the official code-paste process in the daemon's own environment.

    In a desktop sandbox the daemon and this child already run in the container;
    HOME is its persistent mount. Never export host keychain tokens or change HOME.
    """
    MAX_OUTPUT_BYTES = 256 * 1024

    def __init__(self, binary, timeout, on_success, runtime=None, *, status_timeout=12):
        super().__init__()
        self.binary = binary
        self.timeout = timeout
        self.on_success = on_success
        self.runtime = runtime
        self.status_timeout = status_timeout
        self.process = None
        self.task = None

    async def start(self):
        self.task = asyncio.create_task(self._run())

    def is_authenticated(self):
        if self.runtime:
            return has_account(self.runtime)
        try:
            asyncio.run(read_quota(
                self.binary, '', self.status_timeout, account=True,
            ))
        except QuotaAuthenticationRequired:
            return False
        return True

    async def _launch(self):
        args = self.runtime.engine_config if self.runtime else ()
        options = {'env': self.runtime.child_env()} if self.runtime else {}
        self.process = await asyncio.create_subprocess_exec(
            self.binary, 'acp', *args, '--login',
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, **options,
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
                # Prompts need not end with a newline. Read bounded chunks rather
                # than readline(), retaining only temporary, private CLI output.
                async for chunk in iter_stream_chunks(self.process.stdout, 4096):
                    output.extend(chunk)
                    if len(output) > self.MAX_OUTPUT_BYTES:
                        error = 'login_output_limit'
                        break
                    if self.state.phase != 'starting':
                        continue
                    text = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', output.decode(errors='replace'))
                    for match in re.finditer(r'https://[^\s<>]+(?=\s)', text):
                        url = match.group()
                        parsed = urlsplit(url)
                        if (parsed.hostname == 'accounts.google.com'
                                and parsed.username is None and parsed.password is None
                                and parsed.port in (None, 443)
                                and parsed.path in ('/o/oauth2/auth', '/o/oauth2/v2/auth')):
                            self.state.authorization_url = url
                    if (self.state.authorization_url and 'paste' in text.lower()
                            and 'authorization code' in text.lower()):
                        self.state.phase = 'waiting_code'
                else:
                    if await self.process.wait() == 0:
                        phase, error = 'succeeded', None
        except TimeoutError:
            error = 'login_timeout'
        except asyncio.CancelledError:
            phase, error = 'cancelled', None
        except Exception:
            # Native errors can contain tokens and account details. Expose only
            # stable error codes; never log raw output or submitted credentials.
            pass
        finally:
            try:
                if self.process:
                    await finish_cleanup(terminate_owned_process(self.process))
                if phase == 'succeeded':
                    if self.runtime and not await asyncio.to_thread(has_account, self.runtime):
                        raise ValueError('Antigravity did not save isolated credentials')
                    await asyncio.to_thread(self.on_success)
            except Exception:
                phase, error = 'failed', 'login_failed'
            finally:
                self.state.phase = phase
                self.state.error = error
                self.state.authorization_url = None

    async def submit(self, code):
        code = code.strip()
        if not code or len(code) > 8192 or any(ord(c) < 32 or ord(c) == 127 for c in code):
            raise ValueError('Enter a single authorization code or callback URL')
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

