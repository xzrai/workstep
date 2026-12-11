"""CodexEngine — direct CLI mode (codex exec)."""

import asyncio
import json
import logging
import os
import platform
import shutil
import time
import uuid
from contextlib import suppress
from typing import AsyncIterator

from engines.codex.cli_events import CodexCLIEventMapper, _is_codex_terminal_event
from engines.codex.cli_rollout import last_denied_item
from engines.codex.compaction import compact_codex_thread
from engines.codex.runtime_model import rollout_size, runtime_compaction_event, runtime_model_event
from engines.core.base import EngineSkillPolicy
from engines.core.permissions import EnginePermissionPolicy
from engines.core.acp_base import AcpEngineBase
from engines.core.base import (
    EngineInstallResult,
    EngineModel,
    ProviderRuntimeConfig,
    WIRE_API_BY_PROTOCOL,
    install_with_command,
)

from engines.core.events import (
    InternalEvent,
    UnphasedMessageClassifier,
    compacted_event,
)
from engines.core.input_items import workstep_input_commands
from engines.core.packages import RuntimePackage
from engines.core.plans import codex_subagent_events
from engines.core.schema import EngineConfigField, EngineConfigOption, EngineImage
from engines.core.stream_lines import ChunkedLineReader
from engines.codex.account import (
    CODEX_LOGIN,
    codex_account_runtime,
    codex_api_home,
    read_cli_account_quota,
)
from services import providers as provider_service
from services.config import config_store
from engines.codex.config import (
    codex_hosted_web_search_override,
    codex_model_efforts,
    resolve_codex_thinking_effort,
    CODEX_APPROVAL_LABELS,
    CODEX_REASONING_EFFORTS,
    CODEX_REASONING_EFFORT_LABELS,
    CODEX_SANDBOX_LABELS,
    normalize_codex_custom_config,
    parse_codex_custom_config,
)

logger = logging.getLogger(__name__)


_SANDBOX_ESCALATION = {
    "read-only": "workspace-write",
    "workspace-write": "danger-full-access",
    "danger-full-access": "danger-full-access",
}


def _escalate_sandbox(mode: str) -> str:
    """用户批准被拒命令后，把当前沙箱提升一档供重启会话使用。"""
    return _SANDBOX_ESCALATION.get(mode, mode)


class CodexEngine(CodexCLIEventMapper, AcpEngineBase):
    ENGINE_ID = "codex"
    DISPLAY_ORDER = 4
    ENGINE_ICON = "codex"
    ENGINE_COLOR = "#2563eb"
    CARD_DISPLAY_NAME = "Codex"
    RETRY_FRESH_SESSION_ON_ERROR = True
    SUPPORTS_SERVICE_TIER = True
    SKILL_POLICY = EngineSkillPolicy.CODEX_CONFIG
    PERMISSION_POLICY = EnginePermissionPolicy(
        overrides={
            'read-only': {'sandbox_mode': 'read-only'},
            'workspace-write': {'sandbox_mode': 'workspace-write'},
            'danger-full-access': {'sandbox_mode': 'danger-full-access'},
            'auto': {'approval_policy': 'full-auto'},
            'ask': {'approval_policy': 'on-request'},
        },
        plan_overrides={'sandbox_mode': 'read-only'},
        consent_key='approval_policy',
        consent_values={'full-auto': None, 'never': False},
        full_access={'sandbox_mode': 'danger-full-access'},
    )
    supports_mcp = True
    RUNTIME_PACKAGE = RuntimePackage('@openai/codex', 'npm')

    SUPPORTS_LOGIN = True
    SUPPORTS_QUOTA = True
    PROVIDER_AUTH = (CODEX_LOGIN,)

    def create_login_session(self, provider=None):
        from engines.codex.login import CodexLogin
        binary = self.resolve_binary()
        if not binary:
            raise ValueError('Codex is not installed')
        runtime = codex_account_runtime(provider) if provider else None
        return CodexLogin(binary, runtime=runtime) if runtime else CodexLogin(binary)

    async def get_quota(self, cwd=""):
        binary = await asyncio.to_thread(self.resolve_binary)
        return await read_cli_account_quota(binary, cwd) if binary else None

    async def get_provider_quota(self, cwd, provider):
        binary = await asyncio.to_thread(self.resolve_binary)
        if not binary:
            return None
        runtime = await asyncio.to_thread(codex_account_runtime, provider)
        return await read_cli_account_quota(binary, runtime.env["CODEX_HOME"], runtime)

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

    """Codex CLI engine using direct subprocess.

    Spawns `codex exec --json` and parses JSONL stdout.
    """

    def __init__(self):
        super().__init__()
        self._process: asyncio.subprocess.Process | None = None
        self._running = False
        self._stderr: list[bytes] = []
        self._thread_id: str | None = None
        self._stdout_reader: ChunkedLineReader | None = None
        self._escalate_sandbox = False
        # interaction_id → 命令签名（「拒绝本次运行」跨调用记忆用）。
        self._permission_signatures: dict[str, str] = {}
        # 本运行内记住的「拒绝本次运行」命令签名。
        self._session_reject: set[str] = set()

    @staticmethod
    def is_installed() -> bool:
        return CodexEngine.get_version() is not None

    @staticmethod
    def get_version() -> str | None:
        binary = CodexEngine.resolve_binary()
        if not binary:
            return None
        try:
            import subprocess
            out = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=5)
            return out.stdout.strip() if out.returncode == 0 else None
        except Exception:
            return None

    @staticmethod
    def resolve_binary() -> str | None:
        override = CodexEngine.get_binary_override()
        if override is not None:
            return override if os.path.isfile(override) else None
        env_bin = os.environ.get("CODEX_BIN")
        if env_bin and os.path.isfile(env_bin):
            return env_bin
        return shutil.which("codex")

    @staticmethod
    def _default_sandbox() -> str:
        """Default sandbox mode based on platform."""
        system = platform.system()
        if system in ("Darwin", "Linux"):
            return "workspace-write"
        return "danger-full-access"  # Windows

    @staticmethod
    def install_command() -> str:
        return "npm install -g @openai/codex"

    async def install(self) -> EngineInstallResult:
        """Install Codex CLI via npm global install."""
        return await install_with_command(
            ["npm", "install", "-g", "@openai/codex"],
            display="Codex CLI",
        )

    async def _model_catalog(
        self, binary: str, cwd: str, *, env: dict[str, str] | None = None, config=(),
    ) -> list[dict]:
        process = await asyncio.create_subprocess_exec(
            binary,
            *(arg for item in config for arg in ("-c", item)),
            "debug",
            "models",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
            limit=1024 * 256,
            env=env,
        )
        try:
            stdout, stderr = await process.communicate()
        except asyncio.CancelledError:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
            raise
        if process.returncode != 0:
            detail = stderr.decode(errors="replace").strip()
            raise RuntimeError(detail or "Codex CLI failed to read the model list")

        try:
            payload = json.loads(stdout)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("Codex CLI returned an invalid model list") from exc

        models = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(models, list):
            raise RuntimeError("Codex CLI returned an invalid model list")

        return [row for row in models if isinstance(row, dict) and row.get("slug")]

    async def list_models(self, cwd: str, provider=None) -> list[EngineModel]:
        """Read the selectable model catalog from the installed Codex CLI."""
        binary = await asyncio.to_thread(self.resolve_binary)
        if not binary:
            return []
        if provider is None:
            models = await self._model_catalog(binary, cwd)
        else:
            runtime = await asyncio.to_thread(codex_account_runtime, provider)
            models = await self._model_catalog(binary, cwd, env=runtime.child_env(), config=runtime.engine_config)
        return [
            EngineModel(
                id=str(model["slug"]),
                label=str(model.get("display_name") or model["slug"]),
                description=str(model.get("description") or ""),
                supported_reasoning_efforts=codex_model_efforts(model),
            )
            for model in models
            if model.get("visibility") == "list"
        ]

    # --- Config schema (backend-driven settings form) ---

    @classmethod
    def config_schema(cls) -> list[EngineConfigField]:
        return [
            EngineConfigField(
                key="sandbox_mode",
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
                help="模型生成的 shell 命令在此沙箱策略下执行。",
            ),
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
                help="等价于 config.toml 的 model_reasoning_effort。",
            ),
            EngineConfigField(
                key="approval_policy",
                category="mode",
                label="审批策略",
                label_key="approval",
                chat_menu_visible=False,
                type="select",
                options=tuple(
                    EngineConfigOption(
                        policy,
                        label,
                        label_key={
                            "never": "noAsk",
                            "on-failure": "onFailure",
                            "on-request": "standard",
                            "full-auto": "autoReview",
                        }.get(policy, ""),
                    )
                    for policy, label in CODEX_APPROVAL_LABELS.items()
                ),
                placeholder="默认不覆盖",
                help="等价于 config.toml 的 approval_policy，控制自动审批级别。",
            ),
            EngineConfigField(
                key="custom_config",
                label="自定义配置覆盖",
                type="textarea",
                step_hidden=True,
                placeholder="model_context_window = 128000\nmodel_max_output_tokens = 8192",
                help=(
                    "每行一条 key=value，透传给 codex -c（等价 config.toml 覆盖）。"
                    "# 开头为注释。已由 WorkStep / 供应商设置的键优先，此处只补充。"
                ),
            ),
        ]

    def get_config_values(self) -> dict:
        return config_store.get_codex_config()

    async def save_config_values(
        self,
        values: dict,
        clear: dict[str, bool] | None = None,
        confirmed: dict[str, bool] | None = None,
    ) -> None:
        await asyncio.to_thread(
            config_store.set_codex_config,
            sandbox_mode=str(values.get("sandbox_mode") or ""),
            model_reasoning_effort=str(values.get("model_reasoning_effort") or ""),
            approval_policy=str(values.get("approval_policy") or ""),
            custom_config=str(values.get("custom_config") or ""),
        )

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
        config_overrides: dict | None = None,
    ) -> AsyncIterator[InternalEvent]:
        """Run ``codex exec``, restarting with ``resume`` on live messages.

        codex exec 没有执行中注入协议。当 ``live_message_queue`` 中出现插入
        消息时，终止当前进程，并用该消息作为提示词经 ``codex exec resume
        <session_id> <消息>`` 重启同一会话，从而延续完整上下文继续作答。

        ``config_overrides`` 覆盖 sandbox_mode / model_reasoning_effort /
        approval_policy（空值回退全局配置）。
        """
        binary = await asyncio.to_thread(self.resolve_binary)
        if not binary:
            yield InternalEvent(type="error", data={"message": "codex binary not found"})
            return

        codex_config = self.merge_config_overrides(
            await asyncio.to_thread(config_store.get_codex_config), config_overrides
        )
        self.configure_interaction_policy(codex_config)
        compaction_args = self._compaction_config_args(codex_config)
        provider_runtime = await asyncio.to_thread(
            self.resolve_provider_runtime,
            provider_id=str((config_overrides or {}).get("provider_id") or ""),
            model=model,
        )
        model = provider_runtime.model
        from services.skill_runtime import prepare_codex_skills

        skill_override = await asyncio.to_thread(
            lambda: prepare_codex_skills(self.project_skills(cwd))[1]
        )
        if prompt.strip() == "/compact":
            if not session_id:
                yield InternalEvent(type="error", data={
                    "message": "No compressible Codex session",
                })
                return
            try:
                from openai_codex import AsyncCodex, CodexConfig

                client = AsyncCodex(config=CodexConfig(
                    codex_bin=binary,
                    cwd=cwd,
                    config_overrides=provider_runtime.engine_config + (skill_override,),
                    env=(provider_runtime.child_env() if provider_runtime.provider_id or provider_runtime.has_execution_context else None),
                ))
                try:
                    thread = await client.thread_resume(session_id, cwd=cwd, model=model)
                    yield InternalEvent(type="session_started", data={
                        "session_id": str(thread.id),
                    })
                    yield InternalEvent(type="status", data={"status": "running"})
                    await compact_codex_thread(client, thread)
                    yield compacted_event()
                finally:
                    await client.close()
            except Exception as exc:
                yield InternalEvent(type="error", data={
                    "message": f"Codex compression failed: {exc}",
                })
            return
        if any(not image.path for image in images or []):
            yield InternalEvent(type="error", data={
                "message": "Codex CLI native image input only supports local image paths",
            })
            return
        if codex_config.get("service_tier") == "ultrafast" and model:
            env = (
                provider_runtime.child_env()
                if provider_runtime.provider_id or provider_runtime.has_execution_context else None
            )
            catalog = await self._model_catalog(binary, cwd, env=env)
            selected = next((row for row in catalog if row["slug"] == model), {})
            tiers = selected.get("service_tiers")
            if isinstance(tiers, list) and not any(
                isinstance(tier, dict) and tier.get("id") == "ultrafast" for tier in tiers
            ):
                yield InternalEvent(type="error", data={
                    "message": f"Codex CLI model {model} does not support the ultrafast service tier.",
                })
                return
        image_paths = [image.path for image in images or []]
        interactive_sandbox = (
            codex_config["approval_policy"] == "on-request"
            and codex_config["sandbox_mode"] != "danger-full-access"
            and self.runtime_permission_decision() is None
        )
        run_prompt = prompt
        if interactive_sandbox:
            from services.prompt_sections import prompt_section
            run_prompt += "\n\n" + prompt_section(
                "codex_shell_results",
                "In code mode, forward shell results with text(JSON.stringify(result)), where result "
                "is the unmodified return value of a direct tools.exec_command call. On a filesystem "
                "permission denial, stop using tools for this turn so WorkStep can request approval.",
            )
        resume_session = session_id or None
        self._escalate_sandbox = False
        self._permission_signatures.clear()
        self._session_reject.clear()
        escalated_mode: str | None = None

        while True:
            if self._escalate_sandbox:
                # 用户批准被拒命令：提升沙箱一档，重启会话让模型重试。
                escalated_mode = _escalate_sandbox(codex_config["sandbox_mode"])
                codex_config["sandbox_mode"] = escalated_mode
                self._escalate_sandbox = False
            cmd = [binary, "exec", "--json", "--skip-git-repo-check"]
            if resume_session:
                # `codex exec resume <session_id> <prompt>` 恢复上次会话，复用完整
                # 上下文；会话已记录 cwd，恢复时沿用原工作目录。
                cmd.extend(["resume", resume_session, run_prompt])
                if escalated_mode:
                    # resume 复用会话记录的沙箱，需显式覆盖才能提权重试。
                    cmd.extend(["-c", f"sandbox_mode={escalated_mode}"])
                    escalated_mode = None
            else:
                cmd.extend([
                    "--sandbox",
                    codex_config["sandbox_mode"] or self._default_sandbox(),
                    "-C", cwd,
                ])

            if add_dirs:
                # Config works for both exec and exec resume.
                cmd.extend(["-c", "sandbox_workspace_write.writable_roots=" + json.dumps(add_dirs)])
            for image_path in image_paths:
                cmd.extend(["--image", image_path])

            if model:
                cmd.extend(["--model", model])

            reasoning_effort = resolve_codex_thinking_effort(
                thinking_effort, codex_config["model_reasoning_effort"],
            )
            if reasoning_effort:
                cmd.extend(
                    ["-c", f"model_reasoning_effort={reasoning_effort}"]
                )
            if codex_config.get("service_tier"):
                cmd.extend(["-c", "service_tier=" + json.dumps(codex_config["service_tier"])])
                if codex_config["service_tier"] in {"priority", "fast", "ultrafast"}:
                    cmd.extend(["-c", "features.fast_mode=true"])
                if codex_config["service_tier"] == "ultrafast":
                    cmd.extend(["-c", "features.ultrafast_mode=true"])
            cmd.extend([
                "-c", 'model_reasoning_summary="detailed"',
                "-c", "model_supports_reasoning_summaries=true",
            ])
            cmd.extend(compaction_args)
            if codex_config["approval_policy"]:
                policy = codex_config["approval_policy"]
                if policy == "full-auto":
                    # Historical WorkStep alias, not a native approval_policy value.
                    policy = "on-request"
                    cmd.extend(["-c", "approvals_reviewer=auto_review"])
                cmd.extend(["-c", f"approval_policy={policy}"])
            for item in provider_runtime.engine_config:
                cmd.extend(["-c", item])
            cmd.extend(["-c", skill_override])

            # 自定义覆盖只补充：WorkStep / 供应商已设置的键优先，不重复注入。
            managed_keys = {
                cmd[index + 1].split("=", 1)[0].strip()
                for index, token in enumerate(cmd[:-1])
                if token == "-c"
            }
            for key, value in parse_codex_custom_config(
                codex_config.get("custom_config")
            ):
                if key in managed_keys:
                    continue
                managed_keys.add(key)
                cmd.extend(["-c", f"{key}={value}"])

            from services.connectors.runtime import codex_settings
            for setting in codex_settings(config_overrides):
                cmd.extend(["-c", setting])
            logger.info("Spawning: %s", " ".join(cmd))

            process_kwargs = {
                "stdin": asyncio.subprocess.PIPE,
                "stdout": asyncio.subprocess.PIPE,
                "stderr": asyncio.subprocess.PIPE,
                "cwd": cwd,
                "limit": 1024 * 256,
            }
            if provider_runtime.provider_id or provider_runtime.has_execution_context:
                process_kwargs["env"] = provider_runtime.child_env()
            model_since = time.time()
            child_env = process_kwargs.get("env", os.environ)
            codex_home = child_env.get("CODEX_HOME") or (
                os.path.join(child_env["HOME"], ".codex") if child_env.get("HOME") else None
            )
            compaction_offset = await rollout_size(resume_session, codex_home) if resume_session else 0
            self._process = await asyncio.create_subprocess_exec(*cmd, **process_kwargs)
            self._running = True
            self._stderr = []
            stderr_task = asyncio.create_task(self._drain_stderr())

            if resume_session is None:
                # 新会话：codex exec 无位置参数时把 stdin 当作提示词读取。
                self._process.stdin.write(run_prompt.encode())
                await self._process.stdin.drain()
            self._process.stdin.close()

            yield InternalEvent(type="status", data={"status": "running"})

            restart_content: str | None = None
            produced_output = False
            saw_compacted = False
            async for event in self._parse_stdout(
                live_message_queue, model_since=model_since, codex_home=codex_home,
                rollout_offset=compaction_offset,
                approval_cwd=cwd if interactive_sandbox and codex_config["sandbox_mode"] != "danger-full-access" else None,
            ):
                yield event
                if event.type == "compacted":
                    saw_compacted = True
                if event.type == "live_message":
                    # 收到插入消息：终止当前进程，稍后用新消息 resume 重启。
                    restart_content = str(event.data.get("content") or "")
                elif event.type != "status":
                    produced_output = True

            if not self._running:
                await stderr_task
                return

            if restart_content is None and live_message_queue is not None:
                # 进程已结束但队列中仍有插入消息（执行刚完成即插入）：
                # 同样以该消息作为提示词恢复会话。
                try:
                    message_id, content = live_message_queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                else:
                    yield InternalEvent(type="live_message", data={
                        "message_id": message_id,
                        "content": content,
                        "status": "delivered",
                        "session_id": self._thread_id,
                    })
                    restart_content = content

            if restart_content is not None:
                stderr_task.cancel()
                with suppress(asyncio.CancelledError):
                    await stderr_task
                await self.stop()
                if self._thread_id:
                    resume_session = self._thread_id
                    run_prompt = restart_content
                    image_paths = []
                elif resume_session:
                    run_prompt = restart_content
                    image_paths = []
                else:
                    # 会话尚未建立（thread.started 未到达）：无法 resume，
                    # 用「原提示词 + 插入消息」重启新会话，避免丢失上下文。
                    from services.prompt_sections import prompt_section
                    run_prompt = f"{run_prompt}\n\n" + prompt_section("inserted_user_message", restart_content)
                continue

            exit_code = await self._process.wait()
            await stderr_task
            if not self._running:
                return
            self._running = False
            active_thread_id = self._thread_id or resume_session or ""
            model_event = await runtime_model_event(active_thread_id, model_since, codex_home)
            if model_event:
                yield model_event
            if not saw_compacted and active_thread_id:
                compact_event = await runtime_compaction_event(
                    active_thread_id, codex_home, after_offset=compaction_offset,
                )
                if compact_event:
                    yield compact_event
            stderr_text = b"".join(self._stderr).decode(errors="replace").strip()

            if stderr_text:
                logger.debug("codex stderr: %s", stderr_text[-2000:])

            if exit_code != 0:
                yield InternalEvent(type="error", data={
                    "message": f"Process exited with code {exit_code}",
                    "stderr": stderr_text,
                })
            elif not produced_output and stderr_text:
                yield InternalEvent(type="error", data={
                    "message": "codex did not produce any output",
                    "stderr": stderr_text[-2000:],
                })
            else:
                yield InternalEvent(type="status", data={"status": "done"})
            return

    @staticmethod
    def _compaction_config_args(config: dict) -> list[str]:
        """Build hidden test-only Codex compaction overrides.

        These keys intentionally are not part of the user-facing engine
        schema; when absent, Codex keeps its own automatic policy.
        """
        limit = config.get("model_auto_compact_token_limit")
        scope = config.get("model_auto_compact_token_limit_scope")
        if limit in (None, "") and scope in (None, ""):
            return []
        try:
            limit_value = int(limit)
        except (TypeError, ValueError) as exc:
            raise ValueError("model_auto_compact_token_limit must be an integer") from exc
        if limit_value <= 0:
            raise ValueError("model_auto_compact_token_limit must be positive")
        scope_value = str(scope or "total")
        if scope_value not in {"total", "body_after_prefix"}:
            raise ValueError(
                "model_auto_compact_token_limit_scope must be total or body_after_prefix"
            )
        return [
            "-c",
            f"model_auto_compact_token_limit={limit_value}",
            "-c",
            f'model_auto_compact_token_limit_scope="{scope_value}"',
        ]

    async def send_live_step_message(self, content: str) -> bool:
        """Direct mid-run injection is not possible for ``codex exec``.

        Live step messages are instead handled inside ``spawn``: the running
        process is stopped and restarted via ``codex exec resume`` with the
        inserted message as the new prompt, preserving the session context.
        """
        return False

    async def _drain_stderr(self) -> None:
        """Keep reading stderr so a chatty process cannot fill its pipe."""
        assert self._process is not None
        try:
            while True:
                chunk = await self._process.stderr.read(4096)
                if not chunk:
                    break
                self._stderr.append(chunk)
        except Exception:
            logger.exception("Failed to drain codex stderr")

    async def _parse_stdout(
        self,
        live_message_queue: asyncio.Queue | None = None,
        *, model_since: float | None = None, codex_home: str | None = None,
        rollout_offset: int = 0, approval_cwd: str | None = None,
    ) -> AsyncIterator[InternalEvent]:
        """Parse Codex JSONL stdout, polling the live message queue.

        codex exec 无执行中注入协议，插入消息无法实时写入进程；队列中的消息
        以 ``live_message`` 事件上报，由 ``spawn`` 负责终止进程并用该消息
        resume 重启会话。
        """
        assert self._process is not None
        unphased = UnphasedMessageClassifier()
        model_attempts = 0
        rollout_thread = None
        while True:
            if live_message_queue is not None and not live_message_queue.empty():
                message_id, content = live_message_queue.get_nowait()
                live_event = InternalEvent(type="live_message", data={
                    "message_id": message_id,
                    "content": content,
                    "status": "delivered",
                    "session_id": self._thread_id,
                })
                for event in unphased.offer(live_event, split=True):
                    yield event
                for event in unphased.flush():
                    yield event
                return
            try:
                # 分块读取：codex 单条 JSONL（大 tool 输出 / 长消息）可能超过
                # StreamReader 默认 64KiB limit，readline 会抛
                # "Separator is not found, and chunk exceed the limit" 并清空缓冲。
                # 超时只作用于等待新数据，已缓冲的不完整行会保留继续拼接。
                if (
                    self._stdout_reader is None
                    or self._stdout_reader.stream is not self._process.stdout
                ):
                    self._stdout_reader = ChunkedLineReader(self._process.stdout)
                line = await self._stdout_reader.readline(timeout=0.25)
            except asyncio.TimeoutError:
                continue
            except (RuntimeError, OSError):
                break
            if not line:
                break
            line = line.decode(errors="replace").strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue

            if obj.get("type") == "thread.started":
                # codex exec JSONL 在 thread.started 携带真实 thread_id，
                # 作为本次运行的会话标识（重跑可经 `codex exec resume` 复用）。
                rollout_thread = str(obj.get("thread_id") or "")
                self._thread_id = rollout_thread or str(uuid.uuid4())
                yield InternalEvent(
                    type="session_started",
                    data={"session_id": self._thread_id},
                )

            if model_since is not None and model_attempts < 2 and obj.get("type") in {"turn.started", "item.started"}:
                model_attempts += 1
                model_event = await runtime_model_event(self._thread_id or "", model_since, codex_home)
                if model_event:
                    model_attempts = 2
                    yield model_event

            item = obj.get("item") or {}
            if item.get("type") == "collab_agent_tool_call":
                for child_event in codex_subagent_events(item):
                    for event in unphased.offer(child_event, split=True):
                        yield event
            recovered_denial = False
            if obj.get("type") == "turn.completed" and approval_cwd and rollout_thread:
                denied = await asyncio.to_thread(
                    last_denied_item, rollout_thread, codex_home, rollout_offset, approval_cwd,
                )
                if denied:
                    usage = self._map_event(obj)
                    if usage:
                        yield usage
                    recovered_denial = True
                    obj = {"type": "item.completed", "item": denied}
            event = self._map_event(obj)
            if event is None:
                continue
            classified = unphased.offer(
                event,
                terminal=_is_codex_terminal_event(event),
                split=True,
            )
            for item_event in classified:
                if item_event is not event:
                    yield item_event
            if (
                event.type == "interaction_request"
                and event.data.get("method") == "session/request_permission"
            ):
                # 沙箱/策略拒绝 → 弹窗等待用户决定；批准则提升沙箱，
                # 之后以 live_message 触发 spawn 的「终止 + resume 重启」流程。
                tool_call = event.data.get("tool_call") or {}
                raw_input = tool_call.get("raw_input") or {}
                command = str(raw_input.get("command") or "")
                tool_use_id = str(tool_call.get("tool_call_id") or "")
                interaction_id = str(event.data.get("interaction_id") or "")
                signature = self._permission_signatures.pop(interaction_id, "")
                runtime_decision = self.runtime_permission_decision()
                if recovered_denial and runtime_decision is not None:
                    continue
                if runtime_decision is not None:
                    if runtime_decision:
                        self._escalate_sandbox = True
                        content = (
                            "权限模式已允许该命令，沙箱权限已提升，请重新尝试："
                            f"{command}"
                        )
                    else:
                        content = f"当前只读权限拒绝了该命令：{command}"
                    yield InternalEvent(type="live_message", data={
                        "message_id": f"approval:{tool_use_id or 'unknown'}",
                        "content": content,
                        "status": "delivered",
                        "session_id": self._thread_id,
                    })
                    return
                if signature and signature in self._session_reject:
                    # 本运行内已记住「拒绝本次运行」：不再弹窗，直接注入决定。
                    live_event = InternalEvent(type="live_message", data={
                        "message_id": f"approval:{tool_use_id or 'unknown'}",
                        "content": (
                            f"The user rejected this command: {command}. Skip this operation and continue with the remaining work. "
                            f"The same command will be rejected automatically for this run."
                        ),
                        "status": "delivered",
                        "session_id": self._thread_id,
                    })
                    for item_event in unphased.offer(live_event, split=True):
                        yield item_event
                    for item_event in unphased.flush():
                        yield item_event
                    return
                with self.pending_interaction(event) as decision:
                    yield event
                    response = await decision
                if not self._running or (response.get("outcome") or {}).get("outcome") == "cancelled":
                    return
                outcome = response.get("outcome") or {}
                option_id = str(outcome.get("option_id") or "")
                if option_id == "allow_once":
                    self._escalate_sandbox = True
                    content = (
                        f"The user approved the previously rejected command; sandbox permissions were raised. "
                        f"请重新尝试该命令：{command}"
                    )
                else:
                    if option_id == "reject_for_session" and signature:
                        self._session_reject.add(signature)
                        content = (
                            f"The user rejected this command: {command}. Skip this operation and continue with the remaining work. "
                            f"The same command will be rejected automatically for this run."
                        )
                    else:
                        content = f"The user rejected this command: {command}. Skip this operation and continue with the remaining work."
                live_event = InternalEvent(type="live_message", data={
                    "message_id": f"approval:{tool_use_id or 'unknown'}",
                    "content": content,
                    "status": "delivered",
                    "session_id": self._thread_id,
                })
                for item_event in unphased.offer(live_event, split=True):
                    yield item_event
                for item_event in unphased.flush():
                    yield item_event
                return
            for item_event in classified:
                if item_event is event:
                    yield item_event
        for event in unphased.flush():
            yield event

    async def stop(self) -> None:
        for decision in getattr(self, "_pending_interaction_responses", {}).values():
            if not decision.done():
                decision.set_result({"outcome": {"outcome": "cancelled"}})
        await super().stop()

    async def inject_response(self, tool_use_id: str, content: str) -> None:
        logger.warning("inject_response not supported for Codex")

    @property
    def supports_vision(self) -> bool:
        return True

    @property
    def supports_resume(self) -> bool:
        return True

    @property
    def supports_interactive(self) -> bool:
        return False  # codex exec 非交互模式无执行中注入协议

    @property
    def supports_live_step_message(self) -> bool:
        """插入消息以「终止当前进程 + 新消息 resume 重启」的方式支持。"""
        return True

    @property
    def supports_thinking_effort(self) -> bool:
        """``-c model_reasoning_effort=...`` supports a per-turn override."""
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
        """codex exec 按 thread_id 原生支持 resume，会话随首次 spawn 建立。"""
        return True

    @property
    def supports_tool_approval(self) -> bool:
        """沙箱拒绝 → permission 弹窗 → 批准后提权重试，原生审批语义。"""
        return True

    async def create_session(
        self,
        cwd: str,
        add_dirs: list[str] | None = None,
        mcp_servers: list | None = None,
    ) -> str | None:
        """无法脱离提示词创建空会话；会话在首次 spawn（thread.started）时建立。"""
        logger.info("Codex create_session: not supported without a prompt")
        return None

    async def resume_session(
        self,
        session_id: str,
        cwd: str,
        add_dirs: list[str] | None = None,
        mcp_servers: list | None = None,
    ) -> bool:
        """codex exec resume <thread_id> 原生恢复；spawn(session_id=...) 时实际恢复。"""
        return bool(session_id)

    async def close_session(self, session_id: str, cwd: str | None = None) -> None:
        """关闭会话 = 结束当前运行中的 codex 进程。"""
        if self._running:
            await self.stop()

    async def cancel_session(self, session_id: str, cwd: str | None = None) -> None:
        """取消会话 = 终止当前运行中的 codex 进程。"""
        if self._running:
            await self.stop()

    async def set_config_option(
        self,
        config_id: str,
        value: str | bool,
        session_id: str | None = None,
    ) -> None:
        """配置在 spawn 时从 config_store 读取（-c / --sandbox）；运行中修改无原生入口。"""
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
        return workstep_input_commands()
