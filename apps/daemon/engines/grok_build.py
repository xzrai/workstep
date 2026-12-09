"""Grok Build's official ACP transport and local CLI authentication."""

import asyncio
from contextvars import ContextVar
from dataclasses import replace
import os
from pathlib import Path
import shutil
import subprocess
import sys

from acp.exceptions import RequestError

from engines.core.acp_base import AcpEngineBase
from engines.core.base import EngineCapabilities, EngineConfigField, EngineConfigOption
from engines.core.permissions import EnginePermissionPolicy
from services.config import config_store


_probe_config = ContextVar[dict | None]("grok_build_probe_config", default=None)


class GrokBuildEngine(AcpEngineBase):
    ENGINE_ID = "grok_build"
    COMMAND = ["grok", "--no-auto-update", "agent", "stdio"]
    DROP_REPLAYED_HISTORY_ON_RESUME = True
    SUPPORTS_MANUAL_COMPACTION = False
    supports_plan_mode = True
    PERMISSION_MODES = {
        "default": "按需审批",
        "acceptEdits": "自动批准编辑",
        "auto": "自动审核",
        "dontAsk": "拒绝待审批操作",
        "bypassPermissions": "跳过权限检查",
        "plan": "计划模式",
    }
    SANDBOX_PROFILES = {
        "workspace": "工作区写入", "read-only": "只读", "strict": "严格隔离",
        "devbox": "开发环境", "off": "关闭沙箱",
    }
    PERMISSION_POLICY = EnginePermissionPolicy(
        overrides={"ask": {"permission_mode": "default"}, "auto": {"permission_mode": "auto"}},
        plan_overrides={"permission_mode": "plan"},
        consent_key="permission_mode",
        consent_values={"dontAsk": False, "bypassPermissions": True},
    )

    @staticmethod
    def resolve_binary() -> str | None:
        override = GrokBuildEngine.get_binary_override() or os.environ.get("GROK_BIN")
        if override:
            return shutil.which(os.path.expanduser(override))
        grok_home = Path(os.environ.get("GROK_HOME") or "~/.grok").expanduser()
        return (
            shutil.which("grok")
            or shutil.which(str(grok_home / "bin" / "grok"))
            or shutil.which(str(Path.home() / ".local" / "bin" / "grok"))
        )

    @staticmethod
    def is_installed() -> bool:
        return GrokBuildEngine.resolve_binary() is not None

    @staticmethod
    def get_version() -> str | None:
        binary = GrokBuildEngine.resolve_binary()
        if not binary:
            return None
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
        try:
            result = subprocess.run(
                [binary, "--version"], capture_output=True, text=True, timeout=5, **options,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if result.returncode != 0:
            return None
        return result.stdout.strip() or None

    def get_command(self) -> list[str]:
        binary = self.resolve_binary()
        return [binary, *self.COMMAND[1:]] if binary else []

    @classmethod
    def config_schema(cls) -> list[EngineConfigField]:
        return [
            EngineConfigField(
                key="permission_mode", label="权限模式", type="select", category="mode",
                options=tuple(EngineConfigOption(value, label) for value, label in cls.PERMISSION_MODES.items()),
                confirm_values=("bypassPermissions",),
            ),
            EngineConfigField(
                key="sandbox", label="沙箱", type="select", step_hidden=True,
                options=tuple(EngineConfigOption(value, label) for value, label in cls.SANDBOX_PROFILES.items()),
                confirm_values=("off",), affects_connection=False,
            ),
            EngineConfigField(key="allow_rules", label="工具允许规则", type="textarea", placeholder="每行一条", step_hidden=True, affects_connection=False),
            EngineConfigField(key="deny_rules", label="工具拒绝规则", type="textarea", placeholder="每行一条", step_hidden=True, affects_connection=False),
        ]

    def permission_config_options(self) -> list[dict]:
        options = super().permission_config_options()
        for field in options:
            field["options"] = [option for option in field["options"] if option["value"] != "bypassPermissions"]
        return options

    @classmethod
    def step_config_schema(cls) -> list[EngineConfigField]:
        return [
            replace(field, options=tuple(option for option in field.options or () if option.value != "bypassPermissions"))
            for field in super().step_config_schema()
        ]

    def get_config_values(self) -> dict:
        saved = config_store.get("grok_build_engine", {})
        return {field.key: saved.get(field.key, "") for field in self.config_schema()}

    @staticmethod
    def _validate_field(field: EngineConfigField, value: str) -> None:
        if not isinstance(value, str) or "\0" in value or len(value) > 8192:
            raise ValueError(f"Invalid Grok Build configuration: {field.key}")
        if value and field.options and value not in {option.value for option in field.options}:
            raise ValueError(f"Unsupported Grok Build option: {field.key}")
        # The official 1.0.106 stdio agent accepted --deny but still executed the match.
        if field.key in {"allow_rules", "deny_rules"} and value.strip():
            raise ValueError("Grok Build 的 ACP 会话暂不支持工具规则，请清空工具允许和拒绝规则。")

    async def save_config_values(self, values, clear=None, confirmed=None) -> None:
        def save():
            config = self.get_config_values()
            for field in self.config_schema():
                if (clear or {}).get(field.key):
                    config[field.key] = ""
                elif field.key in values:
                    value = values[field.key]
                    self._validate_field(field, value)
                    if value in field.confirm_values and not (confirmed or {}).get(field.key):
                        raise ValueError(f"Grok Build {field.key} requires explicit confirmation")
                    config[field.key] = value
            config_store.set("grok_build_engine", config)

        await asyncio.to_thread(save)

    async def test_connection(self, cwd, timeout_seconds=30, config_overrides=None, model=None):
        token = _probe_config.set(config_overrides)
        try:
            return await super().test_connection(cwd, timeout_seconds, config_overrides, model)
        finally:
            _probe_config.reset(token)

    def get_turn_command(self, config_overrides, plan_mode) -> list[str]:
        command = self.get_command()
        if not command:
            return []
        saved = self.get_config_values()
        config = self.merge_config_overrides(saved, _probe_config.get())
        if config["sandbox"] == "off" and saved["sandbox"] != "off":
            raise ValueError("Grok Build disabling the sandbox must be confirmed in engine settings")
        live = self.permission_config_overrides(self.runtime_permission_mode() or "")
        turn_config = self.merge_config_overrides({**config, **live}, config_overrides)
        mode = turn_config["permission_mode"]
        if plan_mode:
            mode = "plan"
        if mode == "bypassPermissions" and saved["permission_mode"] != mode:
            raise ValueError("Grok Build bypassPermissions must be confirmed in engine settings")
        config["permission_mode"] = mode
        for field in self.config_schema():
            self._validate_field(field, config[field.key])
        self.configure_interaction_policy(config)
        flags = [f"--{key.replace('_', '-')}={config[key]}" for key in ("permission_mode", "sandbox") if config[key]]
        return [*command[:-2], *flags, *command[-2:]]

    async def _configure_session_mode(self, client, session_id, plan_mode):
        # Grok applies the mode at process launch, including when a session is restored.
        return None

    @property
    def _is_acp_native(self) -> bool:
        return True

    @property
    def capabilities(self) -> EngineCapabilities:
        # This adapter has no native tool-disable policy for coordinator runs.
        return replace(super().capabilities, supports_coordinator=False, supports_tool_disable=False)

    @property
    def supports_session_fork(self) -> bool:
        return False

    @property
    def supports_mcp(self) -> bool:
        return True

    @property
    def supports_vision(self) -> bool:
        return True

    def get_permission_mode(self) -> str:
        return "ask"

    def runtime_permission_decision(self) -> bool | None:
        # Native auto still leaves any escalated ACP request for the user.
        return getattr(self, "_interaction_policy_decision", None)

    async def _send_acp_session_request(
        self, client, operation, cwd, add_dirs, mcp_servers, session_id=None,
    ):
        auth_methods = {
            method.id for method in getattr(self._initialize_response, "auth_methods", None) or []
        }
        # Unified builds load their existing CLI login themselves. Legacy
        # builds require an explicit, noninteractive ACP authentication request.
        method = None
        if "cached_token" in auth_methods:
            method = "cached_token"
        elif "xai.api_key" in auth_methods and os.environ.get("XAI_API_KEY"):
            method = "xai.api_key"
        login_error = "Grok Build authentication failed. Run `grok login` and try again."
        if method:
            try:
                await asyncio.wait_for(client.authenticate(method_id=method, headless=True), timeout=15)
            except Exception:
                raise RuntimeError(login_error) from None
        try:
            return await super()._send_acp_session_request(
                client, operation, cwd, add_dirs, mcp_servers, session_id,
            )
        except RequestError as exc:
            if exc.code != -32000:  # ACP authentication required
                raise
            raise RuntimeError(login_error) from None
