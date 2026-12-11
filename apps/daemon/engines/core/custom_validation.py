"""Public engine acceptance suite distributed with WorkStep (no pytest needed)."""
import asyncio
from contextlib import suppress
import io
import json
import math
import tempfile
import unittest

from engines.core.agui import AGUIContext, to_agui_events
from engines.core.events import InternalEvent
from engines.core.custom_package import declared_events
from services.config import config_store

CONTENT_KEYS = {
    "agent_message_chunk": "content", "agent_thought_chunk": "content", "user_message_chunk": "content",
    "tool_call": "tool_call_id", "tool_call_update": "tool_call_id",
    "interaction_request": "interaction_id", "session_started": "session_id", "error": "message",
}


def check_event(event, declared):
    if not isinstance(event, InternalEvent) or event.type not in declared or not isinstance(event.data, dict):
        raise AssertionError("Event type or declaration mismatch")
    key = CONTENT_KEYS.get(event.type)
    if key and key not in event.data:
        raise AssertionError(f"Event missing field: {event.type}.{key}")
    if event.type in {"agent_message_chunk", "agent_thought_chunk", "user_message_chunk"}:
        if not isinstance(event.data["content"], dict) or not isinstance(event.data["content"].get("text"), str):
            raise AssertionError("Text events must include content.text")
    if event.type == "tool_call_update" and event.data.get("status") not in {"pending", "in_progress", "completed", "failed"}:
        raise AssertionError("Invalid tool event status")
    if event.type == "usage_update":
        usage = event.data
        for name in ("input_tokens", "output_tokens", "total_tokens",
                     "cache_read_input_tokens", "cache_creation_input_tokens"):
            if name not in usage:
                continue
            value = usage[name]
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or value < 0 or (isinstance(value, float) and not math.isfinite(value))):
                raise AssertionError("Invalid usage field")
        included = usage.get("cache_input_included")
        if "cache_input_included" in usage and not isinstance(included, bool):
            raise AssertionError("Invalid usage cache_input_included")
        cache = usage.get("cache_read_input_tokens", 0) + usage.get("cache_creation_input_tokens", 0)
        if cache > 0:
            if not isinstance(included, bool) or "input_tokens" not in usage:
                raise AssertionError("Cached usage requires explicit input semantics")
            input_tokens = usage["input_tokens"]
            if included and cache > input_tokens:
                raise AssertionError("Cached usage exceeds inclusive input")
            all_input = input_tokens if included else input_tokens + cache
            if ("total_tokens" in usage
                    and usage["total_tokens"] < all_input + usage.get("output_tokens", 0)):
                raise AssertionError("Invalid usage total for cached input")
    payload = {**event.to_dict(), "engine": "custom_validation", "task_id": "validation",
               "session_id": "validation", "message_id": "validation", "channel": "validation"}
    list(to_agui_events(payload, AGUIContext.from_event(payload)))
    json.dumps(payload, allow_nan=False)


async def validate_adapter(engine, root, manifest):
    results = []
    observed = set()
    session_ids = []
    caps = engine.capabilities

    async def check(name, action, *, applicable=True):
        if not applicable:
            results.append({"name": name, "status": "not_applicable"})
            return
        try:
            await asyncio.wait_for(action(), 120)
            results.append({"name": name, "status": "passed"})
        except Exception as exc:
            # Arbitrary adapter errors/output are deliberately not persisted.
            results.append({"name": name, "status": "failed", "error": type(exc).__name__})

    async def turn(prompt, cwd, *, coordinator=False, **kwargs):
        chunks = []
        function = engine.spawn_coordinator if coordinator else engine.spawn
        kwargs.setdefault("model", config_store.get_engine_default_model(engine.ENGINE_ID) or None)
        provider = config_store.get_engine_provider(engine.ENGINE_ID)
        kwargs.setdefault("config_overrides", {"provider_id": provider} if provider else {})
        async for event in function(prompt=prompt, cwd=cwd, **kwargs):
            check_event(event, declared_events(engine))
            observed.add(event.type)
            if event.type == "error":
                raise AssertionError("Engine returned an error")
            if event.type == "interaction_request":
                # Acceptance prompts prohibit tools; do not approve unknown work.
                await engine.respond_interaction(event.data, {"outcome": {"outcome": "cancelled"}})
                raise AssertionError("Toolless detection should not request approval")
            if coordinator and event.type in {"tool_call", "tool_call_update"}:
                raise AssertionError("Read-only coordination test generates tool call")
            if event.type == "session_started":
                session_ids.append(event.data["session_id"])
            if event.type == "agent_message_chunk":
                chunks.append(event.data["content"]["text"])
        text = "".join(chunks)
        if not text.strip():
            raise AssertionError("No actual text reply")
        return text

    with tempfile.TemporaryDirectory(prefix="workstep-engine-validation-") as temporary:
        cwd = temporary

        async def environment():
            assert engine.is_installed(), "依赖未安装"
            assert engine.is_configured(), "配置未完成"
            assert not manifest["id"] in {"codex", "claude", "pydantic_ai", "hermes"}

        async def idle_methods():
            # All methods must be safely callable with no active process.
            await engine.stop()
            await engine.stop()
            await engine.close_session("validation-inactive", cwd)
            await engine.cancel_session("validation-inactive", cwd)
            await engine.approve_tool("validation-inactive", False)
            await engine.approve_tool_option("validation-inactive", None)
            if not caps.supports_sessions:
                assert await engine.create_session(cwd) is None
                assert await engine.resume_session("validation-inactive", cwd) is False
                await engine.set_config_option("model", "validation", None)
                await engine.reset_options(None)

        async def conversation():
            await turn("Reply with WORKSTEP_ENGINE_OK only. Do not use tools or modify files.", cwd)

        async def coordinator():
            await turn("Reply with WORKSTEP_ENGINE_OK only.", cwd, coordinator=True)

        async def workflow():
            # Use the adapter's common seam for execute → downstream → review,
            # and verify every emitted event through the public translator.
            first = await turn("Return a short plan without tools or file changes.", cwd)
            second = await turn(f"Summarize this upstream result without tools: {first}", cwd)
            await turn(f"Review this result without tools: {second}", cwd,
                       coordinator=caps.supports_coordinator)

        async def resume():
            assert session_ids, "未返回会话 ID"
            sid = session_ids[-1]
            assert await engine.resume_session(sid, cwd) is True
            await turn("Reply with WORKSTEP_ENGINE_OK only. Do not use tools.", cwd, session_id=sid)

        async def sessions():
            sid = await engine.create_session(cwd)
            # Some transports create sessions only on the first prompt.
            if sid is None:
                assert session_ids
                sid = session_ids[-1]
            assert isinstance(sid, str) and sid
            await engine.cancel_session(sid, cwd)
            await engine.close_session(sid, cwd)

        async def fork():
            assert session_ids
            sid = session_ids[-1]
            forked = await engine.fork_session(sid, cwd)
            assert isinstance(forked, str) and forked and forked != sid
            await engine.close_session(forked, cwd)

        async def cancellation():
            # Start a real stream, then stop from another coroutine; transport
            # cleanup is also tested by the daemon's process-tree canaries.
            task = asyncio.create_task(turn("WORKSTEP_STOP_PROBE: Produce a long numbered list until stopped. Do not use tools or modify files.", cwd))
            try:
                await asyncio.sleep(.1)
                await asyncio.wait_for(engine.stop(), 5)
                with suppress(asyncio.CancelledError):
                    await asyncio.wait_for(asyncio.shield(task), 5)
                await engine.stop()
            finally:
                if not task.done():
                    task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task

        async def dedicated_tests():
            def run():
                suite = unittest.defaultTestLoader.discover(str(root / "tests"), pattern="test_*.py")
                if suite.countTestCases() == 0:
                    raise AssertionError("Engine-specific testing required")
                output = io.StringIO()
                result = unittest.TextTestRunner(stream=output).run(suite)
                assert result.wasSuccessful()
            await asyncio.to_thread(run)

        async def capability_scenarios():
            # Optional features require real scenarios, not a boolean declaration.
            required = {
                "supports_tool_approval": "interaction_request", "supports_vision": "agent_message_chunk",
                "supports_live_step_message": "live_message", "supports_native_schema": "agent_message_chunk",
                "supports_workstep_tools": "tool_call", "supports_thinking_effort": "agent_message_chunk",
                "supports_plan_mode": "plan", "supports_goal_mode": "goal_update",
            }
            active = {name: event for name, event in required.items() if getattr(caps, name, False)}
            if not active:
                return
            file = root / "tests" / "scenarios.json"
            if not file.is_file():
                raise AssertionError("Declared optional capabilities require tests/scenarios.json")
            scenarios = await asyncio.to_thread(lambda: json.loads(file.read_text()))
            for capability, expected in active.items():
                scenario = scenarios.get(capability)
                if not isinstance(scenario, dict) or not scenario.get("prompt"):
                    raise AssertionError("Missing real detection of declared capabilities")
                kwargs = dict(scenario.get("kwargs") or {})
                seen = set()
                expected_live_ids: list[str] = []
                if capability == "supports_live_step_message":
                    raw_live = scenario.get("live_messages")
                    if not isinstance(raw_live, list) or not raw_live:
                        raise AssertionError("supports_live_step_message requires non-empty live_messages")
                    queue = asyncio.Queue()
                    for item in raw_live:
                        if (
                            not isinstance(item, (list, tuple))
                            or len(item) != 2
                            or not isinstance(item[0], str)
                            or not item[0].strip()
                            or not isinstance(item[1], str)
                            or not item[1].strip()
                        ):
                            raise AssertionError("live_messages entries must be non-empty [message_id, content] pairs")
                        expected_live_ids.append(item[0])
                        await queue.put((item[0], item[1]))
                    kwargs["live_message_queue"] = queue
                elif "live_messages" in scenario:
                    queue = asyncio.Queue()
                    for item in scenario["live_messages"]:
                        await queue.put(item)
                    kwargs["live_message_queue"] = queue
                if "images" in kwargs:
                    from engines.core.schema import EngineImage
                    from engines.core.custom_package import safe_file
                    kwargs["images"] = [EngineImage(path=str(safe_file(root, item))) for item in kwargs["images"]]
                chunks = []
                delivered_live_ids: list[str] = []
                chunks_after_delivered: list[str] = []
                stopped = False
                async for event in engine.spawn(prompt=scenario["prompt"], cwd=cwd, **kwargs):
                    check_event(event, declared_events(engine))
                    observed.add(event.type)
                    seen.add(event.type)
                    if event.type == "error":
                        raise AssertionError("Capability detection failed")
                    if event.type == "status" and (event.data or {}).get("status") == "stopped":
                        stopped = True
                    if event.type == "live_message":
                        data = event.data or {}
                        if data.get("status") == "delivered" and data.get("message_id"):
                            delivered_live_ids.append(str(data["message_id"]))
                            chunks_after_delivered.clear()
                    if event.type == "interaction_request":
                        await engine.respond_interaction(event.data, {"outcome": {"outcome": "cancelled"}})
                    if event.type == "agent_message_chunk":
                        text = str((event.data.get("content") or {}).get("text") or "")
                        chunks.append(text)
                        if delivered_live_ids:
                            chunks_after_delivered.append(text)
                assert expected in seen
                if capability == "supports_live_step_message":
                    assert not stopped, "Live message scenario ended in stopped state"
                    assert set(expected_live_ids).issubset(delivered_live_ids), (
                        "Every injected live message must emit live_message(status='delivered')"
                    )
                    assert "".join(chunks_after_delivered).strip(), (
                        "live_message(delivered) must precede non-empty replacement reply chunks"
                    )
                if capability == "supports_native_schema":
                    assert isinstance(json.loads("".join(chunks)), dict)

        async def mcp_connector():
            from engines.core.mcp_validation import validate_mcp_connector
            def observe(event):
                check_event(event, declared_events(engine))
                observed.add(event.type)
            await validate_mcp_connector(engine, cwd, observe)

        async def session_transport_reuse():
            # Exercise the actual isolated proxy across distinct request objects,
            # not just a user adapter's in-process boolean claim.
            from engines.core.custom_transport import CustomWorkerClient
            from engines.core.custom_proxy import make_custom_engine
            from engines.core.session_pool import get_session_pool
            inspector = CustomWorkerClient(root)
            try:
                metadata = await inspector.call('describe')
            finally:
                await inspector.close()
            cls = make_custom_engine(root, metadata)
            pool = get_session_pool('custom:' + engine.ENGINE_ID)
            first = cls()
            sid = None
            other_sid = None
            try:
                async for event in first.spawn('Reply WORKSTEP_ENGINE_OK only. Do not use tools.', cwd):
                    check_event(event, declared_events(first))
                    assert event.type != 'error'
                    if event.type == 'session_started':
                        sid = event.data['session_id']
                assert sid, '复用必须返回原生 session ID'
                entry = pool._entries[(cwd, sid)]
                pid = entry.client.process.pid
                second = cls()
                async for event in second.spawn('Reply WORKSTEP_ENGINE_OK only. Do not use tools.', cwd, session_id=sid):
                    check_event(event, declared_events(second))
                    assert event.type != 'error'
                    if event.type == 'session_started':
                        assert event.data['session_id'] == sid
                assert pool._entries[(cwd, sid)] is entry
                assert entry.client.process.pid == pid and entry.client.process.returncode is None
                independent = cls()
                async for event in independent.spawn('Reply WORKSTEP_ENGINE_OK only. Do not use tools.', cwd):
                    check_event(event, declared_events(independent))
                    assert event.type != 'error'
                    if event.type == 'session_started':
                        other_sid = event.data['session_id']
                assert other_sid and other_sid != sid
                other = pool._entries[(cwd, other_sid)]
                assert other.client.process.pid != pid
                await independent.close_session(other_sid, cwd)
                assert other.client.process.returncode is not None
                assert entry.client.process.returncode is None
                await second.close_session(sid, cwd)
                assert entry.client.process.returncode is not None
            finally:
                if sid:
                    await pool.close_session(sid, cwd)
                if other_sid:
                    await pool.close_session(other_sid, cwd)

        await check("environment", environment)
        await check("idle_lifecycle_and_fallback", idle_methods)
        await check("adapter_unit_tests", dedicated_tests)
        await check("real_connection_and_event_translation", conversation)
        await check("coordinator_no_tools", coordinator, applicable=caps.supports_coordinator)
        await check("execute_downstream_review", workflow)
        await check("resume", resume, applicable=caps.supports_resume)
        await check("session_transport_reuse", session_transport_reuse,
                    applicable=engine.supports_process_reuse)
        await check("sessions", sessions, applicable=caps.supports_sessions)
        await check("fork", fork, applicable=caps.supports_session_fork)
        await check("mcp_connector_roundtrip", mcp_connector, applicable=caps.supports_mcp)
        await check("declared_capability_scenarios", capability_scenarios)
        await check("stop_and_idempotency", cancellation)
    await engine.stop()
    return {"ok": all(item["status"] in {"passed", "not_applicable"} for item in results),
            "checks": results, "observed_events": sorted(observed),
            "declared_events": sorted(declared_events(engine)), "api_version": 1}
