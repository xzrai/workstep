"""AcpEngineBase — base class for ACP-protocol engines using Python SDK."""

from contextlib import aclosing, contextmanager
from engines.core.session_pool import exclusive_engine_run
import asyncio
import base64
import json
import logging
import os
import time
from inspect import isawaitable
from contextlib import suppress
from typing import Any, AsyncIterator

import acp
from acp import schema
from settings import settings

from engines.core.acp_event_mapper import ACPEventMapper
from engines.core.acp_sessions import ACPSessionProtocol
from engines.core.acp_streaming_client import ACPStreamingClient as _StreamingClient
from engines.core.base import (
    BaseLLMEngine,
    EngineModel,
    EngineTestResult,
    resolve_thinking_effort,
)
from engines.core.schema import EngineImage
from engines.core.events import (
    NON_REPLAYABLE_EVENT_TYPES,
    InternalEvent,
    compacted_event,
    normalize_token_usage,
    tool_call_event,
    tool_call_update_event,
)
from engines.core.interactions import (
    claude_ask_user_request,
    interaction_from_tool_use,
    permission_request,
    permission_signature,
)
from engines.core.plans import NativePlanTracker
from engines.core.interaction_policy import automatic_response, mode_decision

logger = logging.getLogger(__name__)


#: 完整 ACP 事件词汇：所有引擎（ACP 原生或非 ACP 适配）对外统一产出的内部事件。
#: 非 ACP 引擎声明自己的 ``acp_events`` 子集；未知来源事件不合成。
ACP_EVENTS: frozenset[str] = frozenset({
    "agent_message_chunk",
    "agent_thought_chunk",
    "user_message_chunk",
    "tool_call",
    "tool_call_update",
    "plan",
    "plan_update",
    "plan_removed",
    "usage_update",
    "session_info_update",
    "available_commands_update",
    "config_option_update",
    "current_mode_update",
    "mcp_message",
    "elicitation_completed",
    "interaction_request",
    "interaction_response",
    "status",
    "session_started",
    "live_message",
    "engine_state",
    "compacted",
    "subagent",
    "error",
    "acp_raw",
})


class ACPSessionRestoreError(RuntimeError):
    def __init__(self, session_id: str, reason: Exception):
        super().__init__(f"Unable to restore ACP session {session_id}: {reason}")
        self.session_id = session_id

    def as_event(self) -> InternalEvent:
        return InternalEvent(type="error", data={
            "message": str(self), "session_id": self.session_id,
        })


class AcpEngineBase(ACPSessionProtocol, ACPEventMapper, BaseLLMEngine):
    # WorkStep extension, not an ACP wire field. Native adapters preserve their
    # base instructions; other engines receive a first-session text fallback.
    SYSTEM_PROMPT_MODE = "body"
    EXECUTION_MAX_ATTEMPTS = 2
    ACP_COMMAND_DISCOVERY_TIMEOUT = 0.5
    ACP_COMMAND_CACHE_TTL = 30.0
    _acp_command_cache: dict[tuple[str, str], tuple[float, list[dict[str, str]]]] = {}
    """ACP 协议基类 — 所有引擎统一继承。

    协议侧（spawn / stop / session / interaction / approval / 协调器）在本类实现：
    ACP 原生引擎（提供 ``get_command()``，如 Hermes）直接使用 ACP 客户端实现；
    非 ACP 引擎用自己的传输覆盖 ``spawn``，仍产出 ACP 词汇事件。自定义函数
    （安装 / 版本 / 配置 / 能力声明）来自 ``BaseLLMEngine``。
    """

    # Subclasses must override these
    COMMAND: list[str] = []
    ENGINE_ID: str = ""
    REQUIRES_PERMISSION_MODE = False
    ACP_MODEL_CONFIG_ID = "model"
    ACP_EFFORT_CONFIG_ID = "reasoning_effort"
    #: Opt-in mid-run live message interrupt: when True, a live message triggers
    #: ``session/cancel`` on the active prompt and replays in the same session.
    #: Default False keeps conservative wait-for-end-of-turn delivery.
    LIVE_INTERRUPT_ON_MESSAGE: bool = False
    #: Optional cooldown (seconds) after ``session/cancel`` finishes before
    #: sending the replacement prompt (e.g. to clear CLI cancel barriers).
    LIVE_CANCEL_COOLDOWN_SECONDS: float = 0.0

    def __init__(self):
        self._process = None
        self._running = False
        self._handler: _StreamingClient | None = None
        self._last_cwd: str | None = None
        self._retry_wait_task: asyncio.Task | None = None
        # tool_call_id → 待审批的 interaction_request 事件（非 ACP 引擎的
        # request_permission 在 request_interaction 中登记，approve_tool*
        # 据此把决定写回挂起的 Future）。
        self._pending_approvals: dict[str, InternalEvent] = {}
        self._initialize_response = None

    def get_command(self) -> list[str]:
        """Return the command to spawn the ACP agent process."""
        return self.COMMAND

    def get_turn_command(self, config_overrides: dict | None, plan_mode: bool | None) -> list[str]:
        """Resolve startup arguments for this turn before leasing a process."""
        return self.get_command()

    def get_permission_mode(self) -> str | None:
        return None

    async def set_permission_mode(self, mode: str) -> None:
        await super().set_permission_mode(mode)
        if self._handler is not None:
            self._handler.permission_mode = mode or self.get_permission_mode()

    def runtime_permission_decision(self) -> bool | None:
        """Resolve modes that WorkStep can enforce at its approval bridge."""
        configured = getattr(self, "_interaction_policy_decision", None)
        if configured is False:
            return False
        mode = self.runtime_permission_mode()
        from engines.core.permissions import decode_permission_selection
        if decode_permission_selection(mode or "") is not None:
            return configured
        if mode:
            return mode_decision(mode)
        return configured

    def configure_interaction_policy(self, effective_config: dict) -> None:
        """Receive the same merged config passed to this engine invocation."""
        self._interaction_effective_config = dict(effective_config)
        self._interaction_policy_decision = self.configured_permission_decision(effective_config)

    def _execution_retry_delays(self, message: str) -> tuple[float, ...]:
        """Delays before each retry; adapters may specialize transient failures."""
        return (0,) * (self.EXECUTION_MAX_ATTEMPTS - 1)

    async def _stream_with_retry(
        self,
        spawn_method,
        *,
        system_prompt: str | None = None,
        system_prompt_each_turn: bool = False,
        capture_prompt_input: bool = False,
        _with_connectors: bool = False,
        **kwargs,
    ) -> AsyncIterator[InternalEvent]:
        """Run one engine stream with the adapter's bounded failure policy.

        The retry resumes the session announced by the failed attempt when the
        adapter supports resume.  Events emitted before the failure remain
        visible to preserve streaming; the first terminal error itself is
        replaced by a ``retrying`` status until the retry budget is exhausted.
        Codex may announce a new thread before its rollout exists on disk;
        restart such a thread if it failed before producing any turn events.
        """
        if _with_connectors:
            from services.connectors.runtime import prepare
            kwargs = await prepare(self, kwargs)
        cwd = kwargs.get("cwd")
        image_output = None
        if cwd:
            from engines.core.image_output import ImageOutputNormalizer
            from services.project_storage import data_directory
            from pathlib import Path
            storage_root = await asyncio.to_thread(data_directory, cwd)
            image_output = ImageOutputNormalizer(storage_root, cwd)
            code_root = Path(cwd)
            if not storage_root.is_relative_to(code_root):
                kwargs["add_dirs"] = list(dict.fromkeys([*(kwargs.get("add_dirs") or []), str(storage_root)]))
        retry_session_id = kwargs.get("session_id")
        fresh_session_retry = (
            self.RETRY_FRESH_SESSION_ON_ERROR and not retry_session_id
        )
        has_turn_events = False
        replay_allowed = True
        attempt_index = 0
        while True:
            attempt_kwargs = dict(kwargs)
            if self.supports_resume:
                attempt_kwargs["session_id"] = retry_session_id
            attempt_kwargs = await self._prepare_prompt_input(
                attempt_kwargs, system_prompt, each_turn=system_prompt_each_turn,
            )
            if capture_prompt_input or system_prompt_each_turn:
                # Snapshot the real adapter arguments after fallback and retry
                # selection. This is not the provider's hidden conversation.
                yield self._prompt_input_event(
                    attempt_kwargs, attempt_index + 1,
                    instruction_in_body=(
                        self.SYSTEM_PROMPT_MODE == "body"
                        and attempt_kwargs.get("prompt") != kwargs.get("prompt")
                    ),
                )
            failed_event: InternalEvent | None = None
            failure_exception: Exception | None = None
            try:
                iterator = spawn_method(**attempt_kwargs)
                async for event in iterator:
                    if event.type in NON_REPLAYABLE_EVENT_TYPES:
                        replay_allowed = False
                    if event.type not in {"session_started", "status", "prompt_input", "error"}:
                        has_turn_events = True
                    if event.type == "session_started":
                        announced_session_id = str(
                            event.data.get("session_id") or ""
                        ).strip()
                        if announced_session_id:
                            retry_session_id = announced_session_id
                    if event.type == "error":
                        failed_event = event
                        with suppress(Exception):
                            await iterator.aclose()
                        break
                    if image_output is None:
                        yield event
                    else:
                        for output_event in await image_output.normalize(event):
                            yield output_event
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                failure_exception = exc
                failure_message = str(exc) or exc.__class__.__name__
            else:
                if failed_event is None:
                    return
                failure_message = str(
                    failed_event.data.get("message")
                    or failed_event.data.get("error")
                    or "引擎执行失败"
                )

            retry_delays = self._execution_retry_delays(failure_message) if replay_allowed else ()
            if attempt_index >= len(retry_delays):
                if failure_exception is not None:
                    raise failure_exception
                yield failed_event
                return
            delay = retry_delays[attempt_index]
            if fresh_session_retry and not has_turn_events:
                # A session id alone does not prove a resumable rollout exists.
                # Keep the original prompt and rules when retrying from scratch.
                retry_session_id = None
            retry_wait = asyncio.create_task(asyncio.sleep(delay)) if delay else None
            self._retry_wait_task = retry_wait
            try:
                yield InternalEvent(
                    type="status",
                    data={
                        "status": "retrying",
                        "attempt": attempt_index + 2,
                        "max_attempts": len(retry_delays) + 1,
                        "message": failure_message,
                        **({"retry_after_seconds": delay} if delay else {}),
                    },
                )
                if retry_wait is not None:
                    await retry_wait
            finally:
                if retry_wait is not None:
                    retry_wait.cancel()
                self._retry_wait_task = None
            attempt_index += 1

    def _prompt_input_event(
        self, kwargs: dict, attempt: int = 1, *, instruction_in_body: bool = False,
    ) -> InternalEvent:
        return InternalEvent(type="prompt_input", data={
            "engine": self.ENGINE_ID,
            "attempt": attempt,
            "session_id": kwargs.get("session_id"),
            "instruction_transport": self.SYSTEM_PROMPT_MODE,
            "prompt": kwargs.get("prompt") or "",
            "system_prompt": kwargs.get("system_prompt"),
            "system_prompt_in_body": instruction_in_body,
            "images": [
                "[内联图片]" if image.reference.startswith("data:") else image.reference
                for image in kwargs.get("images") or []
            ],
            "message_history": kwargs.get("message_history"),
        })

    def _prepare_system_prompt(self, kwargs: dict, system_prompt: str | None, *, each_turn: bool = False) -> dict:
        kwargs = dict(kwargs)
        instruction = system_prompt or ""
        if not instruction.strip() or str(kwargs.get("prompt") or "").strip() == "/compact":
            return kwargs
        if self.SYSTEM_PROMPT_MODE != "body":
            kwargs["system_prompt"] = instruction
        elif each_turn or not (kwargs.get("session_id") and self.supports_resume):
            separator = "\n" if instruction.endswith("\n") else "\n\n"
            kwargs["prompt"] = f"{instruction}{separator}{kwargs.get('prompt') or ''}"
        return kwargs

    async def _prepare_prompt_input(self, kwargs: dict, system_prompt: str | None, *, each_turn: bool = False) -> dict:
        """Let an adapter resolve persisted instructions before input capture."""
        return self._prepare_system_prompt(kwargs, system_prompt, each_turn=each_turn)

    async def spawn_with_retry(
        self, *, system_prompt: str | None = None, system_prompt_each_turn: bool = False,
        capture_prompt_input: bool = False, **kwargs,
    ) -> AsyncIterator[InternalEvent]:
        """Run normal execution with the adapter's failure retry policy."""
        if str(kwargs.get("prompt") or "").strip() == "/compact":
            if not self.supports_manual_compaction:
                yield InternalEvent(type="error", data={
                    "message": f"{self.ENGINE_ID} Manual session compression is not currently supported",
                })
                return
            if not kwargs.get("session_id"):
                yield InternalEvent(type="error", data={
                    "message": "No compressible engine session",
                })
                return
            # Compaction changes the current session. Never retry it blindly.
            if capture_prompt_input or system_prompt_each_turn:
                yield self._prompt_input_event(kwargs)
            confirmed = False
            failed = False
            async with aclosing(self.spawn(**kwargs)) as _owned_stream:
                async for event in _owned_stream:
                    confirmed |= event.type == "compacted"
                    failed |= event.type == "error"
                    yield event
            if not confirmed and not failed:
                yield InternalEvent(type="error", data={
                    "message": "Engine did not return a compression completion event; unable to confirm that the context has been compressed",
                })
            return
        async for event in self._stream_with_retry(
            self.spawn, _with_connectors=True, system_prompt=system_prompt,
            system_prompt_each_turn=system_prompt_each_turn,
            capture_prompt_input=capture_prompt_input, **kwargs,
        ):
            yield event

    async def spawn_coordinator_once(self, *, prompt: str, system_prompt: str, **kwargs) -> AsyncIterator[InternalEvent]:
        """Run one externally budgeted coordinator call with its current role and stage."""
        prepared = await self._prepare_prompt_input(
            dict(kwargs, prompt=prompt, _coordinator_prepared=True), system_prompt, each_turn=True,
        )
        yield self._prompt_input_event(
            prepared, instruction_in_body=self.SYSTEM_PROMPT_MODE == "body" and prepared["prompt"] != prompt,
        )
        async with aclosing(self.spawn_coordinator(**prepared)) as stream:
            async for event in stream:
                yield event

    async def spawn_coordinator_with_retry(
        self,
        system_prompt: str | None = None,
        system_prompt_each_turn: bool = False,
        capture_prompt_input: bool = False,
        **kwargs,
    ) -> AsyncIterator[InternalEvent]:
        """Run coordinator execution with the adapter's failure retry policy."""
        if capture_prompt_input:
            # Assistant-owned rules are already supplied; do not add a second role.
            kwargs["_coordinator_prepared"] = True
        async for event in self._stream_with_retry(
            self.spawn_coordinator,
            system_prompt=system_prompt,
            system_prompt_each_turn=system_prompt_each_turn,
            capture_prompt_input=capture_prompt_input,
            **kwargs,
        ):
            yield event

    async def inspect_capabilities(
        self,
        project_root: str | None = None,
    ) -> dict | None:
        result = await super().inspect_capabilities(project_root)
        if result is None or not self._is_acp_native or not project_root:
            return result
        # ACP slash commands are authoritative only when advertised by the
        # agent. The shared placeholder must not shadow its native /compact.
        result["input_items"] = [
            item for item in result["input_items"]
            if item["name"] != "compact"
        ]
        commands = await self._inspect_acp_commands(str(project_root))
        existing_names = {item["name"] for item in result["input_items"]}
        result["input_items"] = result["input_items"] + [
            item
            for item in commands
            if item["name"] not in existing_names
        ]
        return result

    async def _inspect_acp_commands(self, cwd: str) -> list[dict[str, str]]:
        cache_key = (self.ENGINE_ID, str(os.path.realpath(cwd)))
        cached = self._acp_command_cache.get(cache_key)
        now = time.monotonic()
        if cached is not None and now - cached[0] < self.ACP_COMMAND_CACHE_TTL:
            return [dict(item) for item in cached[1]]

        commands: list[dict[str, str]] = []
        session_id: str | None = None
        handler = _StreamingClient(await asyncio.to_thread(self.get_permission_mode), permission_decision=self.runtime_permission_decision)
        skill_env = await asyncio.to_thread(self.project_skill_env, cwd)
        cmd = await asyncio.to_thread(self.get_command)
        try:
            process_env = dict(os.environ)
            process_env.update(skill_env)
            async with acp.spawn_agent_process(
                handler,
                cmd[0],
                *cmd[1:],
                cwd=cwd,
                env=process_env,
            ) as (client, process):
                self._process = process
                self._running = True
                self._initialize_response = await client.initialize(
                    protocol_version=acp.PROTOCOL_VERSION,
                    client_capabilities=self._client_capabilities(),
                    client_info={"name": "WorkStep", "version": settings.version},
                )
                session = await self._send_acp_session_request(client, "new", cwd, [], [])
                session_id = session.session_id
                deadline = time.monotonic() + self.ACP_COMMAND_DISCOVERY_TIMEOUT
                while time.monotonic() < deadline:
                    remaining = deadline - time.monotonic()
                    try:
                        update = await asyncio.wait_for(
                            handler.updates.get(),
                            timeout=remaining,
                        )
                    except asyncio.TimeoutError:
                        break
                    if isinstance(update, schema.AvailableCommandsUpdate):
                        commands = [
                            self._acp_command_input_item(command)
                            for command in update.available_commands
                        ]
                        break
                if session_id:
                    with suppress(Exception):
                        await client.close_session(session_id=session_id)
        except Exception as exc:
            logger.info("ACP command discovery failed for %s: %s", self.ENGINE_ID, exc)
        finally:
            self._running = False
            self._process = None

        self._acp_command_cache[cache_key] = (now, commands)
        return [dict(item) for item in commands]

    @staticmethod
    def _acp_command_input_item(command) -> dict[str, str]:
        item = {
            "kind": "command",
            "name": command.name,
            "description": command.description,
            "insert_text": f"/{command.name} ",
            "action": "prompt",
        }
        command_input = getattr(command, "input", None)
        command_input = getattr(command_input, "root", command_input)
        hint = getattr(command_input, "hint", None)
        if hint:
            item["input_hint"] = hint
        return item

    @property
    def _is_acp_native(self) -> bool:
        """Whether this engine drives an ACP agent process (has a command).

        非 ACP 引擎继承 AcpEngineBase 但用自己的传输实现 ``spawn``，
        不声明会话 / 审批 / 直播消息能力，会话方法保持安全默认。
        """
        return bool(self.get_command())

    @property
    def supports_session_fork(self) -> bool:
        """Native ACP agents negotiate fork support during initialization."""
        return self._is_acp_native

    def _pending_approvals_dict(self) -> dict[str, InternalEvent]:
        """Lazily create the pending-approval registry (subclasses may skip
        ``super().__init__``)."""
        pending = getattr(self, "_pending_approvals", None)
        if pending is None:
            pending = {}
            self._pending_approvals = pending
        return pending

    @staticmethod
    def _client_capabilities():
        return schema.ClientCapabilities(
            elicitation=schema.ElicitationCapabilities(
                form=schema.ElicitationFormCapabilities(),
                url=schema.ElicitationUrlCapabilities(),
            ),
            plan=schema.PlanCapabilities(),
            session=schema.ClientSessionCapabilities(
                configOptions=schema.SessionConfigOptionsCapabilities(
                    boolean=schema.BooleanConfigOptionCapabilities(),
                ),
            ),
        )

    @staticmethod
    def _agent_capability(response, name: str, nested: str | None = None):
        """Read a negotiated agent capability; ``None`` means unsupported.

        Test doubles and older agents may return no initialize response.  In
        that case capability support is unknown and callers retain the legacy
        request behavior for backwards compatibility.
        """
        if response is None:
            return True
        capabilities = getattr(response, "agent_capabilities", None)
        if capabilities is None:
            return None
        value = getattr(capabilities, name, None)
        if nested is not None:
            value = getattr(value, nested, None) if value is not None else None
        return value

    @staticmethod
    def _acp_prompt_blocks(prompt: str, images: list[EngineImage] | None = None):
        """Build ACP prompt blocks without dropping image attachments."""
        blocks: list[Any] = [acp.text_block(prompt)]
        for image in images or []:
            data_url = image.to_data_url()
            if not data_url.startswith("data:") or ";base64," not in data_url:
                raise ValueError("ACP image must be a local file or base64 data URL")
            header, encoded = data_url.split(",", 1)
            mime_type = header[5:].split(";", 1)[0] or "application/octet-stream"
            # Validate before handing malformed media to an ACP agent.
            base64.b64decode(encoded, validate=True)
            blocks.append(schema.ImageContentBlock(
                type="image",
                data=encoded,
                mimeType=mime_type,
                uri=image.reference or None,
            ))
        return blocks

    @classmethod
    def _validate_session_inputs(
        cls,
        initialize_response,
        additional_directories: list[str],
        mcp_servers: list,
    ) -> None:
        """Reject session inputs the agent did not advertise support for."""
        if initialize_response is None:
            return
        if additional_directories and not cls._agent_capability(
            initialize_response, "session_capabilities", "additional_directories"
        ):
            raise RuntimeError("ACP Agent does not declare support for additionalDirectories")
        capabilities = getattr(
            getattr(initialize_response, "agent_capabilities", None),
            "mcp_capabilities",
            None,
        )
        if capabilities is None:
            if mcp_servers:
                raise RuntimeError("ACP Agent does not declare MCP support")
            return
        for server in mcp_servers:
            server_type = (
                str(server.get("type") or "")
                if isinstance(server, dict)
                else str(getattr(server, "type", "") or "")
            )
            if (
                isinstance(server, schema.HttpMcpServer) or server_type == "http"
            ) and not capabilities.http:
                raise RuntimeError("ACP Agent does not declare HTTP MCP support")
            if (
                isinstance(server, schema.SseMcpServer) or server_type == "sse"
            ) and not capabilities.sse:
                raise RuntimeError("ACP Agent does not declare SSE MCP support")
            if (
                isinstance(server, schema.AcpMcpServer) or server_type == "acp"
            ) and not capabilities.acp:
                raise RuntimeError("ACP Agent does not declare support for ACP MCP transport")

    async def list_models(self, cwd: str) -> list[EngineModel]:
        """Read the ACP session's model configuration options."""
        skill_env = await asyncio.to_thread(self.project_skill_env, cwd)
        cmd = await asyncio.to_thread(self.get_command)
        if not cmd:
            return []

        handler = _StreamingClient()
        async with acp.spawn_agent_process(
            handler,
            cmd[0],
            *cmd[1:],
            cwd=cwd,
            env=os.environ,
        ) as (client, process):
            self._process = process
            self._running = True
            try:
                self._initialize_response = await client.initialize(
                    protocol_version=acp.PROTOCOL_VERSION,
                    client_capabilities=self._client_capabilities(),
                    client_info={"name": "WorkStep", "version": settings.version},
                )
                session = await self._send_acp_session_request(client, "new", cwd, [], [])
                model_option = next(
                    (
                        option
                        for option in (session.config_options or [])
                        if getattr(option, "id", None) == self.ACP_MODEL_CONFIG_ID
                    ),
                    None,
                )
                if model_option is None:
                    return []

                models: list[EngineModel] = []
                for option in model_option.options:
                    nested = getattr(option, "options", None)
                    choices = nested if nested is not None else [option]
                    for choice in choices:
                        models.append(
                            EngineModel(
                                id=choice.value,
                                label=choice.name,
                                description=choice.description,
                            )
                        )
                return models
            finally:
                self._running = False
                self._process = None

    async def _with_agent(self, cwd: str, action):
        """Open a short-lived ACP connection, run ``action(client)``, close it."""
        cmd = await asyncio.to_thread(self.get_command)
        if not cmd:
            raise RuntimeError(f"{self.ENGINE_ID}: no command configured")
        handler = _StreamingClient(await asyncio.to_thread(self.get_permission_mode), permission_decision=self.runtime_permission_decision)
        async with acp.spawn_agent_process(
            handler,
            cmd[0],
            *cmd[1:],
            cwd=cwd,
            env=os.environ,
        ) as (client, process):
            self._process = process
            self._running = True
            try:
                self._initialize_response = await client.initialize(
                    protocol_version=acp.PROTOCOL_VERSION,
                    client_capabilities=self._client_capabilities(),
                    client_info={"name": "WorkStep", "version": settings.version},
                )
                return await action(client)
            finally:
                self._running = False
                self._process = None

    async def approve_tool(self, tool_use_id: str, approved: bool = True) -> None:
        """tool_approve — accept or reject a pending tool_call (request_permission)."""
        event = self._pending_approvals_dict().get(tool_use_id)
        if event is not None:
            # 非 ACP 引擎：审批请求经 request_interaction 挂起，
            # 按选项 kind 选择 allow/reject 语义后写回 Future。
            kind_prefix = "allow" if approved else "reject"
            option_id = next(
                (
                    str(option.get("option_id") or "")
                    for option in (event.data.get("options") or [])
                    if str(option.get("kind") or "").startswith(kind_prefix)
                ),
                None,
            )
            await self.approve_tool_option(tool_use_id, option_id)
            return None
        if not self._is_acp_native:
            return None
        handler = self._handler
        if handler is None:
            logger.warning("ACP approve_tool: no active session to approve")
            return None
        if not handler.resolve_approval(tool_use_id, approved):
            logger.warning("ACP approve_tool: no pending request for %s", tool_use_id)
        return None

    async def approve_tool_option(
        self,
        tool_use_id: str,
        option_id: str | None,
    ) -> None:
        event = self._pending_approvals_dict().get(tool_use_id)
        if event is not None:
            interaction_id = str(event.data.get("interaction_id") or "")
            pending = getattr(self, "_pending_interaction_responses", {})
            future = pending.get(interaction_id)
            if future is not None and not future.done():
                future.set_result({
                    "outcome": {"outcome": "selected", "option_id": option_id},
                })
                return None
            logger.warning(
                "approve_tool_option: no pending interaction for %s", tool_use_id
            )
            return None
        if not self._is_acp_native:
            return None
        handler = self._handler
        if handler is None:
            logger.warning("ACP approve_tool_option: no active session")
            return None
        if not handler.resolve_permission(tool_use_id, option_id):
            logger.warning("ACP approve_tool_option: no pending request for %s", tool_use_id)
        return None

    async def respond_interaction(
        self,
        request: dict[str, Any],
        response: dict[str, Any],
    ) -> bool:
        """Return a UI response to the adapter using ACP response semantics."""
        if request.get("method") == "elicitation/create":
            handler = getattr(self, "_handler", None)
            if handler is not None:
                interaction_id = str(request.get("interaction_id") or "")
                if handler.resolve_elicitation(interaction_id, response):
                    return True
        interaction_id = str(request.get("interaction_id") or "")
        pending = getattr(self, "_pending_interaction_responses", {})
        future = pending.get(interaction_id)
        if future is not None and not future.done():
            future.set_result(response)
            return True

        method = str(request.get("method") or "")
        if method == "session/request_permission":
            tool_call = request.get("tool_call") or {}
            tool_use_id = str(
                tool_call.get("tool_call_id")
                or tool_call.get("id")
                or request.get("interaction_id")
                or ""
            )
            outcome = response.get("outcome") or {}
            option_id = (
                str(outcome.get("option_id"))
                if outcome.get("outcome") == "selected" and outcome.get("option_id")
                else None
            )
            selected_option = next(
                (
                    option for option in (request.get("options") or [])
                    if str(option.get("option_id") or "") == option_id
                ),
                None,
            )
            if selected_option and str(selected_option.get("kind") or "").startswith(
                "reject"
            ):
                option_id = None
            await self.approve_tool_option(tool_use_id, option_id)
            return True

        if method == "elicitation/create":
            tool_use_id = str(
                request.get("tool_call_id")
                or request.get("interaction_id")
                or ""
            )
            if response.get("action") == "accept":
                content = response.get("content") or {}
            else:
                content = {"action": response.get("action") or "cancel"}
            await self.inject_response(
                tool_use_id,
                json.dumps(content, ensure_ascii=False),
            )
            return True
        return False

    async def _configure_session_mode(self, client, session_id, plan_mode):
        """Configure the adapter's native mode before every prompt, including reuse."""
        if plan_mode is not None and self.supports_plan_mode:
            try:
                await client.set_config_option(
                    config_id="mode", session_id=session_id,
                    value="plan" if plan_mode else "build",
                )
            except Exception:
                logger.warning("Failed to set plan_mode %s", plan_mode)

    async def _configure_acp_model(self, client, session_id: str, model: str | None):
        if not model:
            return None
        try:
            return await client.set_config_option(
                config_id=self.ACP_MODEL_CONFIG_ID, session_id=session_id, value=model,
            )
        except Exception:
            logger.warning("Failed to set model %s", model)
            return None

    def _current_acp_model(self, opened) -> str | None:
        """Read the model the agent itself selected for this ACP session."""
        for option in getattr(opened, "config_options", None) or []:
            if getattr(option, "id", None) != self.ACP_MODEL_CONFIG_ID:
                continue
            current = getattr(option, "current_value", None)
            if isinstance(current, str) and current.strip():
                return current.strip()
        return None

    async def _configure_acp_effort(self, client, session_id: str, thinking_effort: str | None):
        effort = resolve_thinking_effort(thinking_effort)
        if not effort:
            return
        try:
            await client.set_config_option(
                config_id=self.ACP_EFFORT_CONFIG_ID, session_id=session_id, value=effort,
            )
        except Exception:
            logger.warning("ACP agent does not accept %s=%s", self.ACP_EFFORT_CONFIG_ID, effort)

    async def _open_acp_turn_session(self, client, cwd, session_id, add_dirs, config_overrides):
        """Negotiate inputs and open a turn on a new or existing native session."""
        from services.connectors.runtime import acp_servers

        response = await client.initialize(
            protocol_version=acp.PROTOCOL_VERSION,
            client_capabilities=self._client_capabilities(),
            client_info={"name": "WorkStep", "version": settings.version},
        )
        self._initialize_response = response
        logger.info("ACP initialized: %s", response)
        version = getattr(response, "protocol_version", acp.PROTOCOL_VERSION)
        if version != acp.PROTOCOL_VERSION:
            raise RuntimeError(
                f"Incompatible ACP protocol version: client={acp.PROTOCOL_VERSION}, agent={version}"
            )

        directories = add_dirs or []
        servers = acp_servers(list((config_overrides or {}).get("mcp_servers") or []))
        self._validate_session_inputs(response, directories, servers)
        if not session_id:
            opened = await self._send_acp_session_request(client, "new", cwd, directories, servers)
            return opened.session_id, opened, response

        try:
            for method in self.ACP_RESTORE_METHODS:
                if self._can_restore_acp_session(response, method):
                    opened = await self._send_acp_session_request(
                        client, method, cwd, directories, servers, session_id,
                    )
                    return session_id, opened, response
            raise RuntimeError("ACP Agent does not declare support for a configured restore method")
        except Exception as exc:
            raise ACPSessionRestoreError(session_id, exc) from exc

    def _acp_spawn_command(self, provider_runtime, config_overrides: dict | None, plan_mode: bool | None) -> list[str]:
        """Build the final command list for an ACP turn."""
        return self.get_turn_command(config_overrides, plan_mode)

    async def _configure_acp_session(
        self,
        client,
        session_id: str,
        opened,
        original_session_id: str | None,
        model: str | None,
        plan_mode: bool | None,
        thinking_effort: str | None,
    ) -> None:
        """Apply model, permission mode, and effort options after opening a session."""
        await self._configure_acp_model(client, session_id, model)
        await self._configure_session_mode(client, session_id, plan_mode)
        await self._configure_acp_effort(client, session_id, thinking_effort)

    async def _finalize_acp_turn_error(
        self,
        error_event: InternalEvent,
        session_id: str,
        cmd: list[str],
        process_env: dict[str, str],
    ) -> InternalEvent:
        """Hook for adapters to enrich an inline turn error before yielding."""
        return error_event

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
        thinking_effort: str | None = None,
        plan_mode: bool | None = None,
        goal_action: str | None = None,
    ) -> AsyncIterator[InternalEvent]:
        if goal_action and not self.supports_goal_mode:
            yield InternalEvent(type="error", data={
                "message": f"Current engine does not support target mode: {self.ENGINE_ID}",
            })
            return
        if prompt.strip() == "/compact":
            if not session_id:
                yield InternalEvent(type="error", data={
                    "message": "No compressible ACP session",
                })
                return
            commands = await self._inspect_acp_commands(cwd)
            if not any(command["name"] == "compact" for command in commands):
                yield InternalEvent(type="error", data={
                    "message": "ACP engine does not declare the /compact command",
                })
                return

        def prepare_spawn():
            provider_runtime = self.resolve_provider_runtime(
                provider_id=str((config_overrides or {}).get("provider_id") or ""),
                model=model,
            )
            return (
                provider_runtime,
                self.project_skill_env(cwd),
                self._acp_spawn_command(provider_runtime, config_overrides, plan_mode),
                self.get_permission_mode(),
            )

        provider_runtime, skill_env, cmd, permission_mode = await asyncio.to_thread(
            prepare_spawn
        )
        model = provider_runtime.model
        if not cmd:
            yield InternalEvent(type="error", data={"message": f"{self.ENGINE_ID}: no command configured"})
            return

        if self.REQUIRES_PERMISSION_MODE and not permission_mode:
            yield InternalEvent(type="error", data={
                "message": "Claude Code permission mode is not yet confirmed. Please select a permission mode in settings first.",
            })
            return

        logger.info("ACP spawn: %s (cwd=%s)", " ".join(cmd), cwd)
        yield InternalEvent(type="status", data={"status": "initializing"})

        handler = _StreamingClient(self.runtime_permission_mode() or permission_mode, permission_decision=self.runtime_permission_decision)
        self._handler = handler
        self._last_cwd = cwd
        try:
            process_env = (
                provider_runtime.child_env()
                if provider_runtime.provider_id or provider_runtime.has_execution_context or provider_runtime.env
                else dict(os.environ)
            )
            process_env.update(skill_env)
            from engines.core.acp_reuse import pooled_acp_process
            async with pooled_acp_process(
                self, handler, cmd, cwd=cwd, env=process_env, session_id=session_id,
                settings=(add_dirs, config_overrides, permission_mode),
            ) as (client, process):
                handler = self._handler
                self._process = process
                self._running = True

                active_session_id, opened, init_resp = await self._open_acp_turn_session(
                    client, cwd, session_id, add_dirs, config_overrides,
                )

                actual_model = model or self._current_acp_model(opened)
                started_data: dict[str, Any] = {"session_id": active_session_id}
                if actual_model:
                    started_data["model"] = actual_model
                yield InternalEvent(
                    type="session_started",
                    data=started_data,
                )

                await self._configure_acp_session(
                    client, active_session_id, opened, session_id,
                    model, plan_mode, thinking_effort,
                )

                yield InternalEvent(type="status", data={"status": "running"})
                if images and not self._agent_capability(
                    init_resp, "prompt_capabilities", "image"
                ):
                    raise RuntimeError("ACP Agent does not declare support for image prompts")
                prompt_blocks = await asyncio.to_thread(
                    self._acp_prompt_blocks, prompt, images
                )

                interrupt_state: dict[str, Any] = {
                    "requested": False,
                    "cancel_sent": False,
                    "cancelled_at": None,
                }

                async def _drain_prompt(
                    task: asyncio.Task,
                    error_holder: list[InternalEvent],
                ) -> AsyncIterator[InternalEvent]:
                    while not task.done() or not handler.updates.empty():
                        if (
                            self.LIVE_INTERRUPT_ON_MESSAGE
                            and live_message_queue is not None
                            and not interrupt_state["requested"]
                            and not task.done()
                            and not live_message_queue.empty()
                        ):
                            interrupt_state["requested"] = True
                            try:
                                await client.cancel(session_id=active_session_id)
                                interrupt_state["cancel_sent"] = True
                                logger.info("%s prompt interrupted by live message", self.ENGINE_ID)
                            except Exception:
                                logger.warning(
                                    "%s session/cancel failed, waiting for current turn to finish",
                                    self.ENGINE_ID,
                                    exc_info=True,
                                )
                        try:
                            update = await asyncio.wait_for(
                                handler.updates.get(),
                                timeout=0.1,
                            )
                        except asyncio.TimeoutError:
                            continue
                        event = self._map_notification(update)
                        if event:
                            if event.type == "error":
                                if not error_holder:
                                    error_holder.append(event)
                                continue
                            yield event

                async def _finish_prompt_turn(
                    prompt_task: asyncio.Task,
                    turn_errors: list[InternalEvent],
                ) -> tuple[list[InternalEvent], bool]:
                    """Emit usage/terminal events for one prompt turn; return (events, should_stop)."""
                    out: list[InternalEvent] = []
                    prompt_response = await prompt_task
                    usage_event = self._map_prompt_response_usage(prompt_response)
                    if usage_event:
                        out.append(usage_event)
                    if turn_errors:
                        if hasattr(client, "success"):
                            client.success = False
                        out.append(await self._finalize_acp_turn_error(
                            turn_errors[0], active_session_id, cmd, process_env,
                        ))
                        return out, True
                    stop_reason = str(
                        getattr(prompt_response, "stop_reason", "end_turn")
                        or "end_turn"
                    )
                    if interrupt_state["cancel_sent"]:
                        interrupt_state["cancelled_at"] = time.monotonic()
                    if stop_reason == "cancelled":
                        if (
                            self.LIVE_INTERRUPT_ON_MESSAGE
                            and interrupt_state["requested"]
                            and live_message_queue is not None
                            and not live_message_queue.empty()
                        ):
                            logger.info("%s prompt cancelled, re-prompting", self.ENGINE_ID)
                        else:
                            out.append(InternalEvent(type="status", data={"status": "stopped"}))
                            return out, True
                    if stop_reason in {"max_tokens", "max_turn_requests", "refusal"}:
                        out.append(InternalEvent(type="error", data={
                            "message": f"ACP Agent stopped prematurely: {stop_reason}",
                            "stop_reason": stop_reason,
                        }))
                        return out, True
                    return out, False

                prompt_task = asyncio.create_task(
                    client.prompt(
                        session_id=active_session_id,
                        prompt=prompt_blocks,
                    )
                )
                turn_errors: list[InternalEvent] = []
                async for event in _drain_prompt(prompt_task, turn_errors):
                    yield event
                terminal_events, should_stop = await _finish_prompt_turn(prompt_task, turn_errors)
                for event in terminal_events:
                    yield event
                if should_stop:
                    return
                if prompt.strip() == "/compact":
                    # The advertised ACP command has finished successfully.
                    yield compacted_event()
                    yield InternalEvent(type="status", data={"status": "done"})
                    return

                if live_message_queue is not None:
                    while True:
                        if live_message_queue.empty():
                            # 插入队列已空：回复即收尾，不等待未来消息。
                            break
                        cancelled_at = interrupt_state["cancelled_at"]
                        if cancelled_at is not None and self.LIVE_CANCEL_COOLDOWN_SECONDS > 0:
                            remaining = self.LIVE_CANCEL_COOLDOWN_SECONDS - (
                                time.monotonic() - cancelled_at
                            )
                            if remaining > 0:
                                await asyncio.sleep(remaining)
                        live_items: list[tuple[str, str]] = []
                        while not live_message_queue.empty():
                            live_items.append(live_message_queue.get_nowait())
                        if not live_items:
                            break
                        injected = "\n\n".join(
                            content for _, content in live_items
                        )
                        # 会话层收到 delivered 才封口旧回复并创建新回复，必须在发新 prompt 前发射。
                        for message_id, _ in live_items:
                            yield InternalEvent(type="live_message", data={
                                "message_id": message_id,
                                "status": "delivered",
                                "detail": "",
                            })
                        interrupt_state["requested"] = False
                        interrupt_state["cancel_sent"] = False
                        interrupt_state["cancelled_at"] = None
                        prompt_task = asyncio.create_task(
                            client.prompt(
                                session_id=active_session_id,
                                prompt=[acp.text_block(injected)],
                            )
                        )
                        turn_errors = []
                        async for event in _drain_prompt(prompt_task, turn_errors):
                            yield event
                        terminal_events, should_stop = await _finish_prompt_turn(
                            prompt_task, turn_errors,
                        )
                        for event in terminal_events:
                            yield event
                        if should_stop:
                            return

                yield InternalEvent(type="status", data={"status": "done"})

        except ACPSessionRestoreError as exc:
            logger.warning("%s", exc)
            yield exc.as_event()
        except Exception as e:
            logger.exception("ACP session error")
            yield InternalEvent(type="error", data={"message": str(e)})
        finally:
            self._running = False
            self._process = None
            self._handler = None

    #: 完整 ACP 事件词汇（capability 元数据）。ACP 原生引擎继承即声明全集；
    #: 非 ACP 引擎在自己的适配器中覆盖声明实际产出的事件集合（有原生来源才产出）。
    acp_events: set[str] = ACP_EVENTS

    # --- 连接测试（协议验证工具） ---

    async def test_connection(
        self,
        cwd: str,
        timeout_seconds: float = 30,
        config_overrides: dict | None = None,
        model: str | None = None,
    ) -> EngineTestResult:
        """Run a harmless minimal conversation through this engine.

        Adapters with a cheaper native health check may override this method.
        """
        started = time.monotonic()
        text_parts: list[str] = []
        errors: list[str] = []
        completed = False

        async def collect_events():
            nonlocal completed
            async for event in self.spawn_with_retry(
                prompt=(
                    "Reply with WORKSTEP_ENGINE_OK only. "
                    "Do not use tools and do not modify files."
                ),
                cwd=cwd,
                model=model,
                config_overrides=config_overrides,
            ):
                if event.type == "agent_message_chunk":
                    content = event.data.get("content") or {}
                    text_parts.append(str(content.get("text", event.data.get("text", ""))))
                elif event.type == "status" and event.data.get("status") == "done":
                    completed = True
                elif event.type == "error" or (event.type == "done" and event.data.get("error")):
                    errors.append(
                        str(
                            event.data.get("message")
                            or event.data.get("error")
                            or "引擎返回错误"
                        )
                    )

        collect_task = asyncio.create_task(collect_events())
        done, _ = await asyncio.wait({collect_task}, timeout=timeout_seconds)
        if not done:
            collect_task.cancel()
            with suppress(BaseException):
                await collect_task
            with suppress(Exception):
                await self.stop()
            return EngineTestResult(
                success=False,
                message=f"Connection test timed out after {timeout_seconds:g} seconds",
                duration_ms=round((time.monotonic() - started) * 1000),
            )
        try:
            await collect_task
        except Exception as exc:
            with suppress(Exception):
                await self.stop()
            return EngineTestResult(
                success=False,
                message=str(exc) or "引擎启动失败",
                duration_ms=round((time.monotonic() - started) * 1000),
            )

        duration_ms = round((time.monotonic() - started) * 1000)
        if errors:
            return EngineTestResult(False, errors[0], duration_ms)
        if not completed and not "".join(text_parts).strip():
            return EngineTestResult(False, "引擎未返回文本", duration_ms)
        return EngineTestResult(True, "连接和对话测试通过", duration_ms)

    # --- 协调器（ACP 风格入口：无工具时只读，启用内部工具时可调用） ---

    def _coordinator_prompt(
        self,
        prompt: str,
        *,
        workstep_tools: bool = False,
    ) -> str:
        """Apply the coordinator guard.

        The read-only guard applies only when the assistant layer did not
        enable WorkStep internal tools (loading is driven by the assistant
        config, not this seam). With tools enabled the seam keeps the
        propose-don't-execute discipline but allows ``workstep_call``.
        """
        if workstep_tools:
            return self.coordinator_tools_guard(prompt)
        return self.coordinator_guard(prompt)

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
        """Run a no-tools coordinator turn through this adapter seam."""
        guarded_prompt = (
            prompt if _coordinator_prepared or (session_id and self.supports_resume)
            else self._coordinator_prompt(prompt, workstep_tools=workstep_tools)
        )
        spawn_kwargs = self._prepare_system_prompt(
            {"prompt": guarded_prompt, "session_id": session_id}, system_prompt,
        )
        guarded_prompt = spawn_kwargs.pop("prompt")
        spawn_kwargs.pop("session_id")
        if workstep_tools and self.capabilities.supports_workstep_tools:
            spawn_kwargs["workstep_tools"] = True
        if self.supports_message_history:
            if message_history is not None:
                spawn_kwargs["message_history"] = message_history
            if report_engine_state:
                spawn_kwargs["report_engine_state"] = True
        if self.capabilities.supports_thinking_effort and thinking_effort:
            spawn_kwargs["thinking_effort"] = thinking_effort
        if config_overrides:
            spawn_kwargs["config_overrides"] = config_overrides
        if live_message_queue is not None:
            spawn_kwargs["live_message_queue"] = live_message_queue
        async with aclosing(self.spawn(
            prompt=guarded_prompt,
            cwd=cwd,
            model=model,
            session_id=session_id,
            images=images,
            **spawn_kwargs,
        )) as _owned_stream:
            async for event in _owned_stream:
                yield event

    @staticmethod
    def coordinator_guard(prompt: str) -> str:
        """Wrap a user prompt with the read-only coordinator instruction."""
        return (
            "You are a read-only task coordinator. Do not call tools, execute "
            "commands, or modify files. Return only the requested JSON.\n\n"
            f"{prompt}"
        )

    @staticmethod
    def coordinator_tools_guard(prompt: str) -> str:
        """Wrap a user prompt with the tool-enabled coordinator instruction."""
        return (
            "You are a task coordinator. You may call the WorkStep internal "
            "tools to inspect projects and tasks — natively via workstep_call "
            "when available, otherwise through the workstep CLI. Mutating "
            "operations require explicit user authorization. Never execute "
            "workflow actions directly — return them in the requested JSON "
            "instead.\n\n"
            f"{prompt}"
        )

    # --- Interaction（ACP 语义） ---

    def normalize_event(self, event: InternalEvent) -> InternalEvent | None:
        """Normalize provider-native interaction and plan events at the ACP seam."""
        from engines.core.subagents import SubagentTracker

        subagents = getattr(self, "_subagent_tracker", None)
        if subagents is None:
            subagents = self._subagent_tracker = SubagentTracker()
        event = subagents.observe(event)
        interaction = self.normalize_interaction_event(event)
        if interaction is not event:
            return interaction
        tracker = getattr(self, "_native_plan_tracker", None)
        if tracker is None:
            tracker = NativePlanTracker()
            setattr(self, "_native_plan_tracker", tracker)
        return tracker.observe(event) or event

    def normalize_interaction_event(self, event: InternalEvent) -> InternalEvent:
        """Map native ask-user tool aliases to ACP form elicitation."""
        if event.type != "tool_use":
            return event
        interaction = interaction_from_tool_use(
            str(event.data.get("id") or event.data.get("tool_use_id") or ""),
            str(event.data.get("name") or ""),
            event.data.get("input") if isinstance(event.data.get("input"), dict) else {},
        )
        return interaction or event

    async def request_interaction(self, event: InternalEvent, publish) -> dict[str, Any]:
        """Publish and await an interaction from an in-process engine tool.

        CLI/SDK adapters can expose their native pause. In-process engines use
        this broker so their tool coroutine blocks until ``respond_interaction``.
        """
        response = automatic_response(event.data, self.runtime_permission_decision())
        if response is not None:
            return response
        with self.pending_interaction(event) as future:
            published = publish(event)
            if isawaitable(published):
                await published
            return await future

    @contextmanager
    def pending_interaction(self, event: InternalEvent):
        """Register before publishing so an inline consumer can respond immediately."""
        interaction_id = str(event.data.get("interaction_id") or "")
        if not interaction_id:
            raise ValueError("interaction_request missing interaction_id")
        pending = getattr(self, "_pending_interaction_responses", None)
        if pending is None:
            pending = {}
            setattr(self, "_pending_interaction_responses", pending)
        if interaction_id in pending:
            raise RuntimeError(f"Duplicate interaction request: {interaction_id}")
        future = asyncio.get_running_loop().create_future()
        pending[interaction_id] = future
        approval_key = ""
        if (
            event.type == "interaction_request"
            and event.data.get("method") == "session/request_permission"
        ):
            tool_call = event.data.get("tool_call") or {}
            approval_key = str(
                tool_call.get("tool_call_id")
                or tool_call.get("id")
                or interaction_id
            )
            self._pending_approvals_dict()[approval_key] = event
        try:
            yield future
        finally:
            pending.pop(interaction_id, None)
            if approval_key:
                self._pending_approvals_dict().pop(approval_key, None)

    async def handle_tool_permission(
        self,
        publish,
        *,
        tool_name: str,
        tool_input: dict[str, Any],
        tool_use_id: str,
        title: str = "",
        session_id: str = "",
    ) -> tuple[bool, dict[str, Any] | None]:
        """Bridge SDK permission callbacks to ACP interaction semantics."""
        if "".join(character for character in tool_name.lower() if character.isalnum()) in {
            "askuser", "askuserquestion", "requestuserinput", "userinput",
        }:
            event = claude_ask_user_request(tool_use_id, tool_input)
            response = await self.request_interaction(event, publish)
            if response.get("action") != "accept":
                return False, None
            content = response.get("content")
            answers: dict[str, Any] = {}
            if isinstance(content, dict):
                for index, question in enumerate(tool_input.get("questions") or []):
                    if not isinstance(question, dict):
                        continue
                    question_text = str(question.get("question") or f"question_{index}")
                    if f"question_{index}" in content:
                        answers[question_text] = content[f"question_{index}"]
            return True, {
                "questions": tool_input.get("questions") or [],
                "answers": answers,
            }

        decision = self.runtime_permission_decision()
        if decision is not None:
            return decision, tool_input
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
            return True, tool_input
        if signature and signature in session_reject:
            return False, tool_input

        event = permission_request(
            interaction_id=tool_use_id,
            session_id=session_id,
            tool_call={
                "tool_call_id": tool_use_id,
                "title": title or tool_name,
                "name": tool_name,
                "raw_input": tool_input,
            },
            options=[
                {"option_id": "allow_once", "name": "允许一次", "kind": "allow_once"},
                {"option_id": "allow_for_session", "name": "允许本次运行", "kind": "allow_for_session"},
                {"option_id": "reject_once", "name": "拒绝", "kind": "reject_once"},
                {"option_id": "reject_for_session", "name": "拒绝本次运行", "kind": "reject_for_session"},
            ],
        )
        response = await self.request_interaction(event, publish)
        outcome = response.get("outcome") or {}
        option_id = str(outcome.get("option_id") or "")
        if option_id == "allow_for_session" and signature:
            session_allow.add(signature)
        elif option_id == "reject_for_session" and signature:
            session_reject.add(signature)
        return option_id in {"allow_once", "allow_for_session"}, tool_input

    async def send_live_step_message(self, content: str) -> bool:
        """Send a plain user message into a running step execution.

        Return True when the message was accepted by the engine, False when the
        adapter cannot deliver ordinary messages mid-run (permission responses
        go through inject_response instead). Adapters that implement this must
        also advertise ``supports_live_step_message`` in their capabilities.
        """
        return False

    async def stop(self) -> None:
        from engines.core.process_cleanup import close_subprocess, finish_cleanup
        self._running = False
        lease = getattr(self, '_transport_lease', None)
        if lease is not None:
            from engines.core.session_pool import get_session_pool
            await get_session_pool(self.ENGINE_ID).discard(lease)
            self._transport_lease = None
            return
        if self._process:
            await finish_cleanup(close_subprocess(self._process))

    async def inject_response(self, tool_use_id: str, content: str) -> None:
        logger.info("ACP inject_response: tool_use_id=%s", tool_use_id)

    @property
    def supports_resume(self) -> bool:
        return True

    @property
    def supports_process_reuse(self) -> bool:
        """Whether a native session can keep its transport between turns."""
        return self._is_acp_native and self.supports_resume

    @property
    def session_pool_id(self) -> str:
        return self.ENGINE_ID

    @property
    def supports_interactive(self) -> bool:
        return True

    @property
    def supports_live_step_message(self) -> bool:
        """Whether ordinary messages can be injected mid-run (ACP native only)."""
        return self._is_acp_native

    def build_resume_params(self, session_id: str) -> dict:
        return {"session_id": session_id}
