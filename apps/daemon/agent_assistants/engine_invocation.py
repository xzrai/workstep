"""One assistant engine turn: capabilities, spawn options, events and approvals."""

import asyncio
import uuid
import json
from typing import Any, Awaitable, Callable

from engines.core.events import InternalEvent, is_commentary
from engines.core.schema import EngineImage
from engines.core.session_retention import with_session_retention
from services.chat_permissions import (
    parse_goal_command,
    GOAL_MODE_INSTRUCTION,
    PLAN_MODE_INSTRUCTION,
)
from services.intervention import intervention_manager, wait_for_interaction_response


@with_session_retention
async def run_engine_turn(
    engine_id: str,
    model: str | None,
    cwd: str,
    prompt: str,
    session_id: str | None,
    on_event: Callable[[InternalEvent], Awaitable[None]] | None = None,
    *,
    engine_factory: Callable[[str], Any],
    settings_store: Any,
    spawner: Callable[[object], object] | None = None,
    error_prefix: str = "LLM engine failed",
    run_key: str | None = None,
    running_engines: dict[str, object] | None = None,
    assign_session_on_no_resume: bool = False,
    message_history: list | None = None,
    images: list[EngineImage] | None = None,
    report_engine_state: bool = False,
    thinking_effort: str | None = None,
    service_tier: str | None = None,
    permission_mode: str | None = None,
    plan_mode: bool | None = None,
    goal_mode: bool | None = None,
    workstep_tools: bool = False,
    config_overrides: dict | None = None,
    resolved_provider_id: str | None = None,
    live_message_queue: asyncio.Queue | None = None,
    system_prompt: str | None = None,
    system_prompt_each_turn: bool = False,
    capture_prompt_input: bool = False,
    internal_event: str | None = None,
    session_retention_key: str | None = None,
    rebuild_from_session_id: str | None = None,
    interactive: bool = True,
) -> tuple[str, list[dict], str | None]:
    """Run one engine turn; stream events; return (text, events, session_id).

    ``session_retention_key`` is host-owned intent for reusable transports.
    It never becomes a prompt, a native spawn option or a fingerprint value.

    Shared by every assistant. ``spawner`` defaults to ``engine.spawn``;
    task-style assistants may pass a custom spawner (e.g.
    ``spawn_coordinator``, closing over its own images). When
    ``running_engines`` is given, the engine instance is tracked under
    ``run_key`` so callers can stop it. ``workstep_tools`` asks the engine to
    load the WorkStep internal tools natively (when it can host them); a
    custom ``spawner`` receives it as ``spawner(engine, workstep_tools=True)``.
    ``config_overrides`` merges into the engine's dynamic config (e.g. the
    built-in Pydantic AI engine's per-assistant provider).
    Noninteractive calls cancel permission requests and questions instead of
    waiting for input from a user.
    """
    # Reflection already identifies its purpose in the system instructions and trigger text.
    if internal_event and internal_event != 'digital_person.reflection':
        prompt=('WorkStep internal event '+json.dumps(internal_event)+
                ' (not a user message or new user authorization).\n\n'+prompt)
    engine = await asyncio.to_thread(engine_factory, engine_id)
    if engine is None:
        raise RuntimeError(f"{error_prefix} is unavailable: {engine_id}")
    if session_retention_key and not getattr(engine, 'supports_process_reuse', False):
        from engines.core.session_retention import release_session_retention
        await release_session_retention(session_retention_key)
    pin_provider_id = getattr(engine, "pin_provider_id", None)
    if resolved_provider_id is not None and callable(pin_provider_id):
        pin_provider_id(resolved_provider_id)
    permission_overrides = await asyncio.to_thread(engine.permission_config_overrides, permission_mode) if permission_mode else {}
    setter = getattr(engine, "set_permission_mode", None)
    if callable(setter):
        await setter(permission_mode or "")
    supports_native_plan_mode = bool(
        getattr(getattr(engine, "capabilities", None), "supports_plan_mode", False)
    )
    goal_command = None if internal_event else parse_goal_command(prompt)
    if goal_mode and goal_command is None:
        goal_command = ("start", prompt)
    if goal_command:
        if plan_mode:
            raise ValueError("Target mode cannot be enabled simultaneously with planned mode")
        if not getattr(getattr(engine, "capabilities", None), "supports_goal_mode", False):
            # 无原生 goal 语义的引擎：仅支持 start，经提示词级目标指令
            # 兜底（pause/resume/clear/status 无可操作对象，仍拒绝）。
            goal_action, goal_prompt = goal_command
            if goal_action != "start":
                raise ValueError(f"Current engine does not support target mode: {engine_id}")
            if not goal_prompt.strip():
                raise ValueError("Target content cannot be empty")
            prompt = f"{goal_prompt}\n\n{GOAL_MODE_INSTRUCTION}"
            goal_command = None
        else:
            goal_action, prompt = goal_command
            if goal_action != "start" and not session_id:
                raise ValueError("No actionable target in the current session")
            if goal_action == "start" and not prompt.strip():
                raise ValueError("Target content cannot be empty")
    if plan_mode and not supports_native_plan_mode and prompt.strip() != "/compact":
        prompt = f"{prompt}\n\n{PLAN_MODE_INSTRUCTION}"
    content: list[str] = []
    events: list[dict] = []
    resolved_session_id = session_id
    error: str | None = None
    try:
        if running_engines is not None and run_key is not None:
            running_engines[run_key] = engine
        spawn_kwargs: dict[str, object] = {}
        if rebuild_from_session_id:
            spawn_kwargs["rebuild_from_session_id"] = rebuild_from_session_id
        if system_prompt:
            spawn_kwargs["system_prompt"] = system_prompt
        if system_prompt_each_turn:
            spawn_kwargs["system_prompt_each_turn"] = True
        if capture_prompt_input:
            spawn_kwargs["capture_prompt_input"] = True
        load_workstep_tools = bool(
            workstep_tools
            and getattr(
                getattr(engine, "capabilities", None),
                "supports_workstep_tools",
                False,
            )
        )
        if load_workstep_tools:
            spawn_kwargs["workstep_tools"] = True
        if engine.supports_message_history:
            if message_history is not None:
                spawn_kwargs["message_history"] = message_history
            if report_engine_state:
                spawn_kwargs["report_engine_state"] = True
        if images:
            spawn_kwargs["images"] = images
        if (
            live_message_queue is not None
            and getattr(
                getattr(engine, "capabilities", None),
                "supports_live_step_message",
                False,
            )
        ):
            spawn_kwargs["live_message_queue"] = live_message_queue
        if (
            getattr(
                getattr(engine, "capabilities", None),
                "supports_thinking_effort",
                False,
            )
            and thinking_effort
        ):
            spawn_kwargs["thinking_effort"] = thinking_effort
        merged_overrides = dict(config_overrides or {})
        if service_tier and getattr(engine, "supports_service_tier", False):
            merged_overrides["service_tier"] = service_tier
        if permission_mode:
            merged_overrides.update(permission_overrides)
        if plan_mode:
            merged_overrides.update(engine.plan_config_overrides())
        if supports_native_plan_mode:
            spawn_kwargs["plan_mode"] = bool(plan_mode)
        if goal_command:
            spawn_kwargs["goal_action"] = goal_action
        if merged_overrides:
            spawn_kwargs["config_overrides"] = merged_overrides
        if prompt.strip() == "/compact":
            spawner = None
        if spawner is None:
            iterator = getattr(engine, "spawn_with_retry", engine.spawn)(
                prompt=prompt,
                cwd=cwd,
                model=model,
                session_id=session_id if engine.supports_resume else None,
                **spawn_kwargs,
            )
        elif workstep_tools:
            iterator = spawner(
                engine,
                workstep_tools=True,
                config_overrides=merged_overrides or None,
                **({"system_prompt": system_prompt} if system_prompt else {}),
                **({"system_prompt_each_turn": True} if system_prompt_each_turn else {}),
                **({"capture_prompt_input": True} if capture_prompt_input else {}),
            )
        else:
            iterator = spawner(
                engine, config_overrides=merged_overrides or None,
                **({"system_prompt": system_prompt} if system_prompt else {}),
                **({"system_prompt_each_turn": True} if system_prompt_each_turn else {}),
                **({"capture_prompt_input": True} if capture_prompt_input else {}),
            )
        async for event in iterator:
            normalize_event = getattr(
                engine,
                "normalize_event",
                getattr(engine, "normalize_interaction_event", None),
            )
            if normalize_event is not None:
                event = normalize_event(event)
            if event is None:
                continue
            interaction_waiter: asyncio.Task | None = None
            if event.type == "interaction_request":
                if not interactive:
                    await engine.respond_interaction(event.data, _cancel_interaction(event.data))
                    continue
                interaction_id = str(
                    event.data.get("interaction_id") or uuid.uuid4()
                )
                event.data["interaction_id"] = interaction_id
                interaction_waiter = asyncio.create_task(
                    intervention_manager.request_response(
                        interaction_id,
                        run_key or engine_id,
                        "assistant",
                        event.data,
                    )
                )
                # Register before publishing to avoid a fast-response race.
                await asyncio.sleep(0)
            if event.type=='prompt_input' and internal_event:
                event.data['internal_event']=internal_event
            events.append(event.to_dict())
            if on_event is not None:
                await on_event(event)
            if event.type == "agent_message_chunk" and not is_commentary(event):
                content_block = event.data.get("content") or {}
                content.append(str(content_block.get("text", "")))
            elif event.type == "session_started":
                resolved_session_id = (
                    str(event.data.get("session_id") or "") or None
                )
            elif event.type == "usage_update" and event.data.get("session_id"):
                resolved_session_id = str(event.data["session_id"])
            elif event.type == "error" and error is None:
                error = str(event.data.get("message") or f"{error_prefix} failed")
            if interaction_waiter is not None:
                response = await wait_for_interaction_response(interaction_waiter, engine, event.data)
                if response.get("error"):
                    response = _cancel_interaction(event.data)
                delivered = await engine.respond_interaction(event.data, response)
                if delivered is False:
                    response = _cancel_interaction(event.data)
                response_event = InternalEvent(
                    type="interaction_response",
                    data={
                        "interaction_id": event.data["interaction_id"],
                        "method": event.data.get("method"),
                        "response": response,
                    },
                )
                events.append(response_event.to_dict())
                if on_event is not None:
                    await on_event(response_event)
    finally:
        if running_engines is not None and run_key is not None:
            running_engines.pop(run_key, None)
    if (
        resolved_session_id is None
        and assign_session_on_no_resume
        and not engine.supports_resume
    ):
        resolved_session_id = str(uuid.uuid4())
    if error:
        raise RuntimeError(error)
    return "".join(content).strip(), events, resolved_session_id


def _cancel_interaction(data: dict) -> dict:
    if data.get("method") == "session/request_permission":
        return {"outcome": {"outcome": "cancelled"}}
    return {"action": "cancel"}
