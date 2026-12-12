"""Codex SDK notifications translated into internal ACP-aligned events."""

import asyncio
import logging
from typing import Any

from engines.codex.events import codex_raw_event
from engines.codex.visualize import CodexVisualizeStream
from engines.core.events import (
    InternalEvent,
    agent_message_chunk,
    compacted_event,
    extract_reasoning_text,
    tool_call_event,
    tool_call_update_event,
    usage_update_event,
)
from engines.core.plans import codex_subagent_events, plan_event, subagent_event
from engines.core.tool_inputs import file_change_input


# Events that prove the turn continues, so a buffered unphased message was
# progress narration rather than the answer.
_SDK_NARRATION_BOUNDARY_EVENTS = frozenset({
    "tool_call", "tool_call_update", "agent_thought_chunk",
    "user_message_chunk", "subagent", "interaction_request",
    "async_question", "plan", "plan_update",
})


def _is_codex_sdk_answer_boundary(event: InternalEvent) -> bool:
    """True when a buffered unphased message must close as the answer."""
    if event.type in {"live_message", "error", "usage_update"}:
        return True
    return event.type == "status" and event.data.get("status") in {
        "done", "cancelled", "failed", "running",
    }


class CodexSDKNotificationMapper:
    """Own item phases, tool updates, usage, and raw SDK passthrough."""

    def _subagent_activity(self, root, state):
        child_id = str(getattr(root, "agent_thread_id", "") or "")
        kind = str(self._plain(getattr(root, "kind", "")) or "")
        statuses = {"started": "running", "interacted": "running",
                    "interrupted": "stopped", "completed": "completed"}
        if not child_id or kind not in statuses:
            return None
        seen = state.setdefault("subagent_activity_seen", set())
        key = (getattr(root, "id", ""), child_id, kind)
        if key in seen:
            return []
        seen.add(key)
        frame = subagent_event(
            task_id=child_id, status=statuses[kind], stage=kind,
            description=getattr(root, "agent_path", None),
            agent_path=getattr(root, "agent_path", None),
            agent_name=str(getattr(root, "agent_path", "") or "").rstrip("/").rsplit("/", 1)[-1] or None,
        )
        activities = state.setdefault("subagent_activities", {})
        activities.setdefault(child_id, {}).update(frame.data)
        return [frame]

    async def _read_subagent_result(self, client, child_id, state):
        """Activity items carry no text; read actual child history asynchronously."""
        from openai_codex import AsyncThread

        try:
            response = await asyncio.wait_for(
                AsyncThread(client, child_id).read(include_turns=True), timeout=10,
            )
        except Exception:
            logging.getLogger(__name__).warning(
                "Could not read Codex subagent %s history", child_id, exc_info=True,
            )
            return []
        activity = state.get("subagent_activities", {}).get(child_id, {})
        seen = state.setdefault("subagent_result_seen", set())
        events = []
        for turn in getattr(response.thread, "turns", []):
            for item in getattr(turn, "items", []):
                root = self._root_of(item)
                if getattr(root, "type", "") == "userMessage" and not activity.get("prompt"):
                    texts = []
                    for part in getattr(root, "content", []):
                        part = self._root_of(part)
                        if getattr(part, "type", "") == "text" and getattr(part, "text", ""):
                            texts.append(part.text)
                    if texts:
                        activity["prompt"] = "\n".join(texts)
                        frame = subagent_event(
                            task_id=child_id, status=activity.get("status", "running"), stage="updated",
                            prompt=activity["prompt"], agent_name=activity.get("agent_name"),
                            agent_path=activity.get("agent_path"),
                        )
                        events.append(frame)
                if getattr(root, "type", "") != "agentMessage":
                    continue
                text = getattr(root, "text", "") or ""
                key = (child_id, getattr(root, "id", ""), text)
                if not text or key in seen:
                    continue
                seen.add(key)
                frame = subagent_event(
                    task_id=child_id, status=activity.get("status", "completed"),
                    stage="progress", description=activity.get("description"),
                )
                frame.data["event"] = agent_message_chunk(
                    text, phase=self._plain(getattr(root, "phase", None)),
                    source_item_id=getattr(root, "id", None),
                ).to_dict()
                if self._plain(getattr(root, "phase", None)) == "final_answer":
                    frame.data["result"] = text
                events.append(frame)
        return events

    async def _enqueue_sdk_notification(self, client, notification, state, queue, reads):
        for event in self._map_notification(notification, state):
            await queue.put(event)
            self._schedule_subagent_read(client, event, state, queue, reads)

    def _schedule_subagent_read(self, client, event, state, queue, reads):
        if event.type != "subagent" or event.data.get("stage") not in {"started", "completed"}:
            return
        child_id = event.data["task_id"]

        async def read_result():
            for frame in await self._read_subagent_result(client, child_id, state):
                await queue.put(frame)

        reads.append(asyncio.create_task(read_result()))

    @classmethod
    def _goal_data(cls, goal: Any) -> dict[str, Any]:
        data = {
            "objective": str(getattr(goal, "objective", "") or ""),
            "status": str(cls._plain(getattr(goal, "status", "")) or ""),
        }
        for key in ("tokens_used", "token_budget", "time_used_seconds"):
            value = getattr(goal, key, None)
            if value is not None:
                data[key] = value
        return data

    # --- Notification mapping ---

    @staticmethod
    def _notification_method(notification: Any) -> str:
        return str(getattr(notification, "method", "") or "")

    @staticmethod
    def _visualize_stream(state: dict[str, Any], item_id: str) -> CodexVisualizeStream:
        item_key = item_id or "__default__"
        streams = state.setdefault("visualize_streams", {})
        return streams.setdefault(item_key, CodexVisualizeStream())

    @staticmethod
    def _root_of(item: Any) -> Any:
        return getattr(item, "root", item)

    @staticmethod
    def _plain(value: Any) -> Any:
        if hasattr(value, "model_dump"):
            return value.model_dump(by_alias=True, mode="json")
        if isinstance(value, list):
            return [CodexSDKNotificationMapper._plain(item) for item in value]
        if isinstance(value, dict):
            return {key: CodexSDKNotificationMapper._plain(item) for key, item in value.items()}
        enum_value = getattr(value, "value", None)
        return enum_value if enum_value is not None else value

    @staticmethod
    def _status_value(root: Any) -> str:
        status = getattr(root, "status", "")
        return str(getattr(status, "value", status) or "").lower()

    @classmethod
    def _tool_use_event(cls, root: Any) -> InternalEvent:
        rtype = getattr(root, "type", "")
        if rtype == "commandExecution":
            name = "Bash"
            tool_input = {"command": getattr(root, "command", "") or ""}
            if getattr(root, "cwd", None):
                tool_input["cwd"] = str(root.cwd)
        elif rtype == "mcpToolCall":
            server = getattr(root, "server", "") or ""
            tool = getattr(root, "tool", "") or ""
            name = f"{server}/{tool}" if server else tool
            tool_input = cls._plain(getattr(root, "arguments", {}) or {})
        elif rtype == "fileChange":
            name = "EditFile"
            kind = "edit"
            tool_input = file_change_input(
                cls._plain(getattr(root, "changes", []) or [])
            )
        elif rtype == "webSearch":
            name = "WebSearch"
            tool_input = {"query": getattr(root, "query", "") or ""}
        elif rtype == "collabAgentToolCall":
            name = str(cls._plain(getattr(root, "tool", "Agent")) or "Agent")
            tool_input = {
                "prompt": getattr(root, "prompt", None),
                "model": getattr(root, "model", None),
                "receiver_thread_ids": list(
                    getattr(root, "receiver_thread_ids", []) or []
                ),
            }
        else:
            name = getattr(root, "tool", "") or ""
            tool_input = cls._plain(getattr(root, "arguments", {}) or {})
        if rtype != "fileChange":
            kind = "other"
        return tool_call_event(
            tool_call_id=str(getattr(root, "id", "") or ""),
            title=name,
            kind=kind,
            raw_input=tool_input,
        )

    @classmethod
    def _tool_result_event(cls, root: Any) -> InternalEvent:
        from engines.core.image_output import contains_image
        rtype = getattr(root, "type", "")
        content_parts: list[str] = []
        if rtype == "commandExecution":
            content_parts.append(str(getattr(root, "aggregated_output", "") or ""))
        elif rtype == "mcpToolCall":
            result = getattr(root, "result", None)
            if result is not None:
                content_parts.append(str(cls._plain(result)))
            error = getattr(root, "error", None)
            if error is not None:
                content_parts.append(str(cls._plain(error)))
        elif rtype in {"fileChange", "collabAgentToolCall", "webSearch"}:
            value = (
                getattr(root, "changes", None)
                or getattr(root, "agents_states", None)
                or getattr(root, "query", None)
                or ""
            )
            content_parts.append(str(cls._plain(value)))
        else:
            for content_item in getattr(root, "content_items", None) or []:
                item_root = cls._root_of(content_item)
                text = getattr(item_root, "text", None)
                if text:
                    content_parts.append(str(text))
        exit_code = getattr(root, "exit_code", None)
        is_error = (
            cls._status_value(root) in {"failed", "declined", "error"}
            or getattr(root, "success", True) is False
            or getattr(root, "error", None) is not None
            or (isinstance(exit_code, int) and exit_code != 0)
        )
        structured = (
            cls._plain(getattr(root, "result", None)) if rtype == "mcpToolCall"
            else [cls._plain(cls._root_of(part)) for part in getattr(root, "content_items", None) or []]
        )
        return tool_call_update_event(
            tool_call_id=str(getattr(root, "id", "") or ""),
            status="failed" if bool(is_error) else "completed",
            raw_output=structured if contains_image(structured) else "\n".join(content_parts),
        )

    def _flush_turn_buffer(self, state, phase: str) -> list[InternalEvent]:
        buf = state.pop("turn_buffer", None)
        if buf is None or not buf["text"]:
            return []
        return [agent_message_chunk(
            buf["text"], phase=phase, source_item_id=buf["item_id"] or None,
        )]

    def _offer_unphased_text(self, state, item_id: str, event: InternalEvent) -> list[InternalEvent]:
        """Buffer one unphased message chunk without emitting it.

        Models without native ``phase`` markers (third-party providers) mix
        progress narration into the answer when deltas pass through live.
        Hold the text until the turn shape proves its role, like the CLI
        path and the phase-less transports do.
        """
        text = str((event.data.get("content") or {}).get("text") or "")
        emitted: list[InternalEvent] = []
        buf = state.get("turn_buffer")
        if buf is not None and buf["item_id"] != item_id:
            # A newer message proves the buffered one was progress narration.
            emitted.extend(self._flush_turn_buffer(state, "commentary"))
            buf = None
        if buf is None:
            buf = state["turn_buffer"] = {"item_id": item_id, "text": ""}
        buf["text"] += text
        return emitted

    def _close_turn_buffer(self, state, event: InternalEvent) -> list[InternalEvent]:
        if not state.get("turn_buffer"):
            return []
        if _is_codex_sdk_answer_boundary(event):
            return self._flush_turn_buffer(state, "final_answer")
        if event.type in _SDK_NARRATION_BOUNDARY_EVENTS:
            return self._flush_turn_buffer(state, "commentary")
        return []

    def _map_notification(self, notification, state):
        raw_events = self._map_notification_content(notification, state)
        payload = getattr(notification, "payload", None)

        root = self._root_of(getattr(payload, "item", None))
        if getattr(root, "type", "") == "collabAgentToolCall":
            raw_events.extend(codex_subagent_events({
                "receiver_thread_ids": getattr(root, "receiver_thread_ids", []),
                "agents_states": self._plain(getattr(root, "agents_states", {})),
                "prompt": getattr(root, "prompt", None),
            }))
        events: list[InternalEvent] = []
        for event in raw_events:
            item_id = (
                event.data.get("source_item_id")
                if event.type == "agent_message_chunk" else None
            )
            if item_id and not event.data.get("phase"):
                item = state.get("message_items", {}).get(item_id, {})
                if not item.get("phase_seen"):
                    # The model never reported a phase for this item: buffer it
                    # and classify by turn shape instead of leaking narration
                    # into the answer body.
                    events.extend(self._offer_unphased_text(state, item_id, event))
                    continue
            events.extend(self._close_turn_buffer(state, event))
            events.append(event)
        return events

    def _map_notification_content(
        self,
        notification: Any,
        state: dict[str, Any],
    ) -> list[InternalEvent]:
        """Map one SDK notification to zero or more InternalEvents.

        ``state`` tracks message phases and emitted text per item, and which
        tool IDs already produced a start event. Unidentified text is buffered
        until its item starts; an optional phase must not hold up live text.
        Completed items never duplicate deltas.
        """
        events: list[InternalEvent] = []
        method = self._notification_method(notification)
        payload = getattr(notification, "payload", None)

        if method in {"item/started", "item/completed"}:
            root = self._root_of(getattr(payload, "item", None))
            if getattr(root, "type", "") == "subAgentActivity":
                activity = self._subagent_activity(root, state)
                if activity is not None:
                    return activity

        if method == "turn/started":
            events.append(InternalEvent(type="status", data={"status": "running"}))

        elif method == "item/agentMessage/delta":
            delta = getattr(payload, "delta", None) or ""
            if delta:
                item_id = str(getattr(payload, "item_id", "") or "")
                items = state.setdefault("message_items", {})
                item = items.setdefault(item_id, {"text": "", "pending": ""})
                if item.get("completed"):
                    return events
                if item_id and not item.get("started"):
                    item["pending"] += str(delta)
                else:
                    item["streaming"] = True
                    rendered = self._visualize_stream(state, item_id).feed(str(delta))
                    item["text"] += str(delta)
                    if rendered:
                        state["emitted_text"] = True
                        events.append(agent_message_chunk(
                            rendered, phase=item.get("phase"), source_item_id=item_id,
                        ))

        elif method in ("item/reasoning/textDelta", "item/reasoning/summaryTextDelta"):
            delta = getattr(payload, "delta", None) or ""
            if delta:
                state["emitted_thinking"] = True
                events.append(
                    InternalEvent(
                        type="agent_thought_chunk",
                        data={"content": {"text": str(delta)}},
                    )
                )

        elif method == "item/started":
            root = self._root_of(getattr(payload, "item", None))
            tool_id = getattr(root, "id", None)
            if getattr(root, "type", "") == "agentMessage":
                item_id = str(tool_id or "")
                item = state.setdefault("message_items", {}).setdefault(
                    item_id, {"text": "", "pending": ""},
                )
                phase = getattr(root, "phase", None)
                item["started"] = True
                item["phase"] = getattr(phase, "value", phase)
                if phase is not None:
                    item["phase_seen"] = True
                if item["pending"]:
                    item["streaming"] = True
                    rendered = self._visualize_stream(state, item_id).feed(item["pending"])
                    if rendered:
                        state["emitted_text"] = True
                        events.append(agent_message_chunk(
                            rendered, phase=item["phase"], source_item_id=item_id,
                        ))
                    item["text"] += item["pending"]
                    item["pending"] = ""
            if (
                getattr(root, "type", "") in {
                    "commandExecution", "fileChange", "mcpToolCall",
                    "dynamicToolCall", "collabAgentToolCall", "webSearch",
                }
                and tool_id not in state["tool_emitted"]
            ):
                state["tool_emitted"].add(tool_id)
                events.append(self._tool_use_event(root))
            elif getattr(root, "type", "") not in {
                "agentMessage",
                "commandExecution",
                "fileChange",
                "mcpToolCall",
                "dynamicToolCall",
                "collabAgentToolCall",
                "webSearch",
            }:
                events.append(codex_raw_event(method, {
                    "item": self._plain(root),
                    "item_id": tool_id,
                }))

        elif method == "item/completed":
            root = self._root_of(getattr(payload, "item", None))
            if root is None:
                return events
            rtype = getattr(root, "type", "")
            if rtype == "agentMessage":
                text = getattr(root, "text", None) or ""
                item_id = str(getattr(root, "id", "") or "")
                item = state.setdefault("message_items", {}).setdefault(
                    item_id, {"text": "", "pending": ""},
                )
                if item.get("completed"):
                    return events
                phase = getattr(root, "phase", None)
                item["phase"] = getattr(phase, "value", phase) or item.get("phase")
                if phase is not None:
                    item["phase_seen"] = True
                # Old transports without item IDs retain their legacy deduplication.
                emitted = item["text"]
                remaining = str(text)[len(emitted):] if str(text).startswith(emitted) else ""
                if not text:
                    remaining = item["pending"]
                stream = self._visualize_stream(state, item_id)
                rendered = stream.feed(str(remaining)) if remaining else ""
                rendered += stream.flush()
                if rendered and (item_id or not state.get("emitted_text")):
                    state["emitted_text"] = True
                    message_event = agent_message_chunk(
                        rendered, phase=item.get("phase"), source_item_id=item_id,
                    )
                    events.append(message_event)
                delivery = getattr(root, "delivery", None)
                if self._plain(delivery) == "async":
                    questions = [
                        {
                            "title": str(getattr(question, "title", "") or ""),
                            "options": [str(option) for option in getattr(question, "options", None) or []],
                        }
                        for question in getattr(root, "questions", None) or []
                        if getattr(question, "title", None)
                    ]
                    if questions:
                        events.append(InternalEvent(type="async_question", data={
                            "source_item_id": item_id,
                            "questions": questions,
                        }))
                item.update(text=str(text), pending="", completed=True)
            elif rtype == "reasoning":
                text = extract_reasoning_text(getattr(root, "content", None))
                if not text:
                    text = extract_reasoning_text(getattr(root, "summary", None))
                if text and not state.get("emitted_thinking", False):
                    state["emitted_thinking"] = True
                    events.append(
                        InternalEvent(
                            type="agent_thought_chunk",
                            data={"content": {"text": str(text)}},
                        )
                    )
            elif rtype == "plan":
                text = getattr(root, "text", None)
                plan_id = str(getattr(root, "id", "") or "")
                data: dict[str, Any] = {
                    "id": plan_id,
                    "type": "markdown",
                    "complete": True,
                }
                if text is not None:
                    data["content"] = str(text)
                    state.setdefault("plan_items", {})[plan_id] = str(text)
                events.append(InternalEvent(type="plan_update", data=data))
            elif rtype in {
                "commandExecution", "fileChange", "mcpToolCall",
                "dynamicToolCall", "collabAgentToolCall", "webSearch",
            }:
                status_value = self._status_value(root)
                tool_id = getattr(root, "id", None)
                if status_value in {"inprogress", "pending", "running"}:
                    if tool_id not in state["tool_emitted"]:
                        state["tool_emitted"].add(tool_id)
                        events.append(self._tool_use_event(root))
                else:
                    events.append(self._tool_result_event(root))
            elif rtype == "contextCompaction":
                events.append(compacted_event())
            else:
                events.append(codex_raw_event(method, {
                    "item": self._plain(root),
                    "item_id": getattr(root, "id", None),
                }))

        elif method == "thread/tokenUsage/updated":
            usage = getattr(payload, "token_usage", None)
            source = getattr(usage, "last", None)
            is_context_snapshot = source is not None
            if source is None:
                source = getattr(usage, "total", None)
            if source is not None:
                raw = {
                    "input_tokens": getattr(source, "input_tokens", 0) or 0,
                    "output_tokens": getattr(source, "output_tokens", 0) or 0,
                    "cache_read_input_tokens": getattr(source, "cached_input_tokens", 0) or 0,
                    "total_tokens": getattr(source, "total_tokens", 0) or 0,
                }
                context_window = None
                if is_context_snapshot:
                    context_window = getattr(usage, "model_context_window", None)
                    if context_window is None:
                        context_window = getattr(usage, "modelContextWindow", None)
                usage_event = usage_update_event(raw, size=context_window, context_snapshot=is_context_snapshot)
                reasoning = getattr(source, "reasoning_output_tokens", None)
                if isinstance(reasoning, (int, float)):
                    usage_event.data["reasoning_output_tokens"] = int(reasoning)
                events.append(usage_event)

        elif method == "thread/compacted":
            events.append(compacted_event())

        elif method == "thread/goal/updated":
            goal = getattr(payload, "goal", None)
            events.append(InternalEvent(
                type="goal_update", data=self._goal_data(goal),
            ))

        elif method == "thread/goal/cleared":
            events.append(InternalEvent(type="goal_update", data={"status": "cleared"}))

        elif method == "turn/plan/updated":
            entries = []
            for step in getattr(payload, "plan", None) or []:
                status = getattr(step, "status", "pending")
                entries.append({
                    "step": getattr(step, "step", "") or "",
                    "status": getattr(status, "value", status),
                })
            events.append(plan_event(
                entries,
                explanation=getattr(payload, "explanation", None),
            ))

        elif method == "item/plan/delta":
            delta = getattr(payload, "delta", None)
            item_id = str(getattr(payload, "item_id", "") or "")
            data: dict[str, Any] = {"id": item_id, "type": "markdown"}
            if delta is not None:
                plans = state.setdefault("plan_items", {})
                plans[item_id] = plans.get(item_id, "") + str(delta)
                data["content"] = plans[item_id]
            events.append(InternalEvent(type="plan_update", data=data))

        elif method in (
            "item/commandExecution/outputDelta",
            "item/fileChange/outputDelta",
        ):
            delta = getattr(payload, "delta", None)
            events.append(tool_call_update_event(
                tool_call_id=str(getattr(payload, "item_id", "") or ""),
                status="in_progress",
                raw_output=str(delta) if delta is not None else None,
            ))

        elif method == "item/fileChange/patchUpdated":
            changes = self._plain(getattr(payload, "changes", None) or [])
            events.append(tool_call_update_event(
                tool_call_id=str(getattr(payload, "item_id", "") or ""),
                status="in_progress",
                raw_output=changes,
            ))

        elif method == "item/commandExecution/terminalInteraction":
            stdin = getattr(payload, "stdin", None)
            events.append(tool_call_update_event(
                tool_call_id=str(getattr(payload, "item_id", "") or ""),
                status="in_progress",
                raw_input=(
                    {"stdin": str(stdin), "process_id": getattr(payload, "process_id", None)}
                    if stdin is not None
                    else None
                ),
            ))

        elif method == "item/mcpToolCall/progress":
            message = getattr(payload, "message", None)
            events.append(tool_call_update_event(
                tool_call_id=str(getattr(payload, "item_id", "") or ""),
                status="in_progress",
                raw_output=str(message) if message is not None else None,
            ))

        elif method == "thread/name/updated":
            name = getattr(payload, "thread_name", None)
            events.append(InternalEvent(
                type="session_info_update",
                data={"title": str(name)} if name else {},
            ))

        elif method == "thread/status/changed":
            status = self._plain(getattr(payload, "status", None))
            if isinstance(status, dict):
                status_name = status.get("type") or status.get("status")
            else:
                status_name = status
            data: dict[str, Any] = {}
            if status_name:
                data["thread_status"] = str(status_name)
            if isinstance(status, dict) and status.get("activeFlags") is not None:
                data["active_flags"] = status.get("activeFlags")
            events.append(codex_raw_event(method, {
                "thread_id": getattr(payload, "thread_id", None),
                **data,
                "raw_status": status,
            }))

        elif method == "thread/settings/updated":
            settings = self._plain(getattr(payload, "thread_settings", None))
            data = {"settings": settings} if settings is not None else {}
            thread_id = getattr(payload, "thread_id", None)
            if thread_id:
                data["thread_id"] = str(thread_id)
            events.append(codex_raw_event(method, data))

        elif method in ("hook/started", "hook/completed"):
            run = self._plain(getattr(payload, "run", None))
            data: dict[str, Any] = {"hook_run": run} if run is not None else {}
            for source, target in (
                ("thread_id", "thread_id"),
                ("turn_id", "turn_id"),
            ):
                value = getattr(payload, source, None)
                if value:
                    data[target] = str(value)
            events.append(codex_raw_event(method, data))

        elif method in (
            "item/autoApprovalReview/started",
            "item/autoApprovalReview/completed",
        ):
            data: dict[str, Any] = {}
            for source, target in (
                ("review_id", "review_id"),
                ("target_item_id", "target_item_id"),
                ("thread_id", "thread_id"),
                ("turn_id", "turn_id"),
                ("action", "action"),
                ("decision_source", "decision_source"),
                ("review", "review"),
                ("started_at_ms", "started_at_ms"),
                ("completed_at_ms", "completed_at_ms"),
            ):
                value = getattr(payload, source, None)
                if value is not None:
                    data[target] = self._plain(value)
            events.append(codex_raw_event(method, data))

        elif method == "turn/diff/updated":
            diff = getattr(payload, "diff", None)
            events.append(codex_raw_event(method, {
                "thread_id": getattr(payload, "thread_id", None),
                "turn_id": getattr(payload, "turn_id", None),
                "diff": str(diff) if diff is not None else "",
            }))

        elif method == "model/verification":
            events.append(codex_raw_event(method, {
                "thread_id": getattr(payload, "thread_id", None),
                "turn_id": getattr(payload, "turn_id", None),
                "verifications": self._plain(getattr(payload, "verifications", None) or []),
            }))

        elif method == "model/safetyBuffering/updated":
            events.append(codex_raw_event(method, {
                "thread_id": getattr(payload, "thread_id", None),
                "turn_id": getattr(payload, "turn_id", None),
                "model": getattr(payload, "model", None),
                "faster_model": getattr(payload, "faster_model", None),
                "reasons": self._plain(getattr(payload, "reasons", None) or []),
                "use_cases": self._plain(getattr(payload, "use_cases", None) or []),
                "show_buffering_ui": getattr(payload, "show_buffering_ui", None),
            }))

        elif method in ("process/outputDelta", "command/exec/outputDelta"):
            events.append(codex_raw_event(method, {
                "process_id": (
                    getattr(payload, "process_id", None)
                    or getattr(payload, "process_handle", None)
                ),
                "stream": self._plain(getattr(payload, "stream", None)),
                "delta_base64": getattr(payload, "delta_base64", None),
                "cap_reached": getattr(payload, "cap_reached", None),
            }))

        elif method == "process/exited":
            events.append(codex_raw_event(method, {
                "process_id": getattr(payload, "process_handle", None),
                "exit_code": getattr(payload, "exit_code", None),
                "stdout": getattr(payload, "stdout", None),
                "stderr": getattr(payload, "stderr", None),
                "stdout_cap_reached": getattr(payload, "stdout_cap_reached", None),
                "stderr_cap_reached": getattr(payload, "stderr_cap_reached", None),
            }))

        elif method in (
            "thread/environment/connected",
            "thread/environment/disconnected",
        ):
            events.append(codex_raw_event(method, {
                "thread_id": getattr(payload, "thread_id", None),
                "environment_id": getattr(payload, "environment_id", None),
            }))

        elif method == "skills/changed":
            events.append(codex_raw_event(method, {}))

        elif method in (
            "warning",
            "guardianWarning",
            "configWarning",
            "deprecationNotice",
            "windows/worldWritableWarning",
        ):
            data: dict[str, Any] = {
                key: self._plain(value)
                for key, value in (
                    ("message", getattr(payload, "message", None)),
                    ("summary", getattr(payload, "summary", None)),
                    ("details", getattr(payload, "details", None)),
                    ("path", getattr(payload, "path", None)),
                    ("thread_id", getattr(payload, "thread_id", None)),
                    ("sample_paths", getattr(payload, "sample_paths", None)),
                    ("failed_scan", getattr(payload, "failed_scan", None)),
                )
                if value is not None
            }
            events.append(codex_raw_event(method, data))

        elif method == "model/rerouted":
            actual_model = getattr(payload, "to_model", None)
            events.append(codex_raw_event(
                method,
                {
                    "from_model": getattr(payload, "from_model", None),
                    "to_model": getattr(payload, "to_model", None),
                    "reason": getattr(
                        getattr(payload, "reason", None), "value",
                        getattr(payload, "reason", None),
                    ),
                },
            ))
            if isinstance(actual_model, str) and actual_model.strip():
                state["rerouted_model"] = actual_model.strip()
                events.append(InternalEvent(type="session_info_update", data={"model": actual_model.strip()}))

        elif method == "turn/completed":
            state["turn_completed"] = True
            turn = getattr(payload, "turn", None)
            if turn is None:
                events.append(InternalEvent(type="status", data={"status": "done"}))
                return events
            status = getattr(getattr(turn, "status", None), "value", None)
            if status == "failed":
                error = getattr(turn, "error", None)
                message = getattr(error, "message", None) or "Codex 执行失败"
                events.append(
                    InternalEvent(type="error", data={"message": str(message)})
                )
            else:
                events.append(InternalEvent(type="status", data={"status": "done"}))

        elif method == "error":
            error = getattr(payload, "error", None)
            message = getattr(error, "message", None) or str(error or "Codex SDK 错误")
            # SDK error notifications can describe a transient reconnect while
            # the same turn continues. The final turn result decides success.
            state["notification_error"] = str(message)
            events.append(codex_raw_event(method, {"message": str(message)}))

        else:
            # 未识别的 SDK 原生通知统一透传 acp_raw（不静默丢弃）。
            events.append(codex_raw_event(method or "unknown", payload))

        return events
