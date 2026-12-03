"""Tests for FastAPI skeleton: health, WebSocket, EventBus."""

import asyncio
from datetime import datetime, timezone
import pytest
from fastapi.encoders import jsonable_encoder
from httpx import AsyncClient, ASGITransport
from main import app, event_bus


@pytest.fixture
async def client():
    """Async HTTP client for FastAPI."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.mark.anyio
async def test_health(client):
    resp = await client.get("/api/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert "version" in data


@pytest.mark.anyio
async def test_event_bus_pubsub():
    """EventBus: one publish, one subscriber receives."""
    q = event_bus.subscribe()
    try:
        await event_bus.publish({"type": "test", "data": "hello"})
        event = await asyncio.wait_for(q.get(), timeout=1)
        assert event["type"] == "test"
        assert event["data"] == "hello"
    finally:
        event_bus.unsubscribe(q)


def test_websocket_events_encode_datetime_values():
    """WebSocket events remain JSON-safe after timestamp fields became datetime."""
    encoded = jsonable_encoder({
        "type": "action_proposal",
        "created_at": datetime(2026, 8, 4, 10, 29, tzinfo=timezone.utc),
        "data": {
            "updated_at": datetime(2026, 8, 4, 10, 30, tzinfo=timezone.utc),
        },
    })

    assert encoded == {
        "type": "action_proposal",
        "created_at": "2026-08-04T10:29:00+00:00",
        "data": {"updated_at": "2026-08-04T10:30:00+00:00"},
    }


@pytest.mark.anyio
async def test_event_bus_multiple_subscribers():
    """EventBus: publish fans out to all subscribers."""
    q1 = event_bus.subscribe()
    q2 = event_bus.subscribe()
    try:
        await event_bus.publish({"type": "multi", "n": 42})
        e1 = await asyncio.wait_for(q1.get(), timeout=1)
        e2 = await asyncio.wait_for(q2.get(), timeout=1)
        assert e1 == e2 == {"type": "multi", "n": 42}
    finally:
        event_bus.unsubscribe(q1)
        event_bus.unsubscribe(q2)


@pytest.mark.anyio
async def test_event_bus_predicate_filter():
    """EventBus: a filtered subscriber only receives matching events."""
    filtered = event_bus.subscribe(lambda e: e.get("task_id") == "t1")
    unfiltered = event_bus.subscribe()
    try:
        await event_bus.publish({"type": "x", "task_id": "t1", "n": 1})
        await event_bus.publish({"type": "x", "task_id": "t2", "n": 2})
        received = []
        while not filtered.empty():
            received.append(await filtered.get())
        assert received == [{"type": "x", "task_id": "t1", "n": 1}]
        assert unfiltered.qsize() == 2
    finally:
        event_bus.unsubscribe(filtered)
        event_bus.unsubscribe(unfiltered)


@pytest.mark.anyio
async def test_event_bus_set_filter_updates_live():
    """EventBus: set_filter replaces the predicate of a subscriber."""
    q = event_bus.subscribe()
    try:
        event_bus.set_filter(q, lambda e: e.get("task_id") == "t1")
        await event_bus.publish({"type": "x", "task_id": "t2"})
        assert q.empty()
        event_bus.set_filter(q, None)
        await event_bus.publish({"type": "y", "task_id": "t2"})
        assert (await asyncio.wait_for(q.get(), timeout=1))["type"] == "y"
    finally:
        event_bus.unsubscribe(q)


@pytest.mark.anyio
async def test_event_bus_unsubscribe():
    """Unsubscribed queue no longer receives events."""
    q = event_bus.subscribe()
    event_bus.unsubscribe(q)
    await event_bus.publish({"type": "after_unsub"})
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(q.get(), timeout=0.1)


@pytest.mark.anyio
async def test_lifespan_waits_for_workflows_before_closing_resources(monkeypatch, capsys):
    """Daemon shutdown drains owned workflow tasks before DB and event teardown."""
    import main

    # Lifespan assigns these globals directly; restore them after this test.
    for name in (
        "task_service", "workflow_runtime", "coordinator_module",
        "workflow_gen_module", "task_draft_module", "schedule_module",
        "chat_session_module", "channel_chat_module", "channel_bot_manager",
        "digital_person_runtime",
    ):
        monkeypatch.setattr(main, name, getattr(main, name))
    monkeypatch.setattr(
        main.gateway_client, "workflow_runtime", main.gateway_client.workflow_runtime,
    )

    events = []
    from services import customization_workspace

    async def prepare_default_workspace(manager):
        events.append("default-workspace-prepare")

    monkeypatch.setattr(customization_workspace, "ensure_default_workspace", prepare_default_workspace)

    class DigitalPersonStub:
        async def start(self): pass
        async def shutdown(self): pass

    monkeypatch.setattr('services.digital_person_runtime.DigitalPersonRuntime',
                        lambda *args, **kwargs: DigitalPersonStub())

    class RuntimeStub:
        async def recover_running_workflows(self):
            events.append("workflows-recover")
            return 0

        async def requeue_queued_tasks(self):
            events.append("workflows-requeue")
            return 0

        async def shutdown(self):
            events.append("runtime-shutdown")

    class BusStub:
        async def close(self):
            events.append("bus-close")

    class ProjectManagerStub:
        def list_project_catalog(self):
            return []

        def _load_saved_projects(self):
            events.append("projects-load")

        def close_all(self):
            events.append("projects-close")

        def iter_projects(self):
            return []

    class ScheduleStub:
        async def start(self):
            events.append("schedules-start")

        async def shutdown(self):
            events.append("schedules-shutdown")

    class ChatStub:
        async def resume_interrupted_chats(self):
            return 0

        def recover_interrupted_messages(self):
            events.append("chats-recover")
            return 1

        async def shutdown(self):
            events.append("chats-shutdown")

    class BotStub:
        def set_digital_person(self, runtime):
            pass

        async def start(self):
            events.append("bots-start")

        async def shutdown(self):
            events.append("bots-shutdown")

    monkeypatch.setattr(main, "event_bus", BusStub())
    monkeypatch.setattr(main, "ensure_global_templates", lambda: None)
    monkeypatch.setattr(main, "project_manager", ProjectManagerStub())
    monkeypatch.setattr(main, "TaskService", lambda bus: object())
    monkeypatch.setattr(main, "BotManager", lambda *args, **kwargs: BotStub())
    monkeypatch.setattr(
        main,
        "WorkflowRuntime",
        lambda bus, project_manager, *, remote_client: RuntimeStub(),
    )
    monkeypatch.setattr(
        main,
        "ScheduleModule",
        lambda project_manager, task_service, runtime, task_agent=None, coordinator=None: ScheduleStub(),
    )
    monkeypatch.setattr(
        main,
        "ChatSessionModule",
        lambda bus, project_manager: ChatStub(),
    )

    async with main.lifespan(main.app):
        events.append("serving")
        output = capsys.readouterr().err
        for stage in (
            '配置迁移', '默认资源', '项目恢复', '默认工作区', '通知服务',
            '项目配置', '流程恢复', '排队任务恢复', '协调助手恢复',
            '渠道机器人', '聊天恢复', '定时调度', '网关初始化', '本机 CLI', '系统统计',
        ):
            assert f'STARTUP {stage} start' in output
            assert f'STARTUP {stage} complete elapsed_ms=' in output

    assert events == [
        "projects-load",
        "default-workspace-prepare",
        "workflows-recover",
        "workflows-requeue",
        "bots-start",
        "chats-recover",
        "schedules-start",
        "serving",
        "schedules-shutdown",
        "bots-shutdown",
        "chats-shutdown",
        "runtime-shutdown",
        "bus-close",
        "projects-close",
    ]


@pytest.mark.anyio
async def test_websocket_cancel_reaches_the_pipeline_runtime(monkeypatch):
    """The WebSocket cancel command targets the owner of multi-step runs."""
    import json
    import main

    cancelled = []

    class RuntimeStub:
        async def cancel(self, task_id):
            cancelled.append(task_id)
            return True

    monkeypatch.setattr(main, "workflow_runtime", RuntimeStub())
    monkeypatch.setattr(main, "task_service", None)

    await main._handle_client_message(
        json.dumps({"type": "cancel", "task_id": "task-1"})
    )

    assert cancelled == ["task-1"]


def test_parse_subscription_defaults_to_full_broadcast():
    """A subscribe message without subscription keys resets to full mode."""
    from main import parse_subscription

    sub = parse_subscription({"type": "subscribe"})
    assert sub.active is False


def test_parse_subscription_dimensions():
    """subscribe lists become string sets; unknown keys are ignored."""
    from main import parse_subscription

    sub = parse_subscription({
        "type": "subscribe",
        "task_ids": ["t1", "t2"],
        "status_only_task_ids": ["t3"],
        "session_ids": ["s1"],
        "channels": ["execution"],
        "junk": 42,
    })
    assert sub.active is True
    assert sub.task_ids == {"t1", "t2"}
    assert sub.status_only_task_ids == {"t3"}
    assert sub.session_ids == {"s1"}
    assert sub.channels == {"execution"}


def test_matches_subscription():
    """Events are routed by task / status-only / session / channel."""
    from main import WsSubscription, matches_subscription

    gateway_event = {"type": "CUSTOM", "name": "workstep.gateway_connection_changed"}
    assert matches_subscription(gateway_event, WsSubscription(active=True, selected_project_id="project"))
    assert not matches_subscription(gateway_event, WsSubscription(active=True, project_id="authorized-project"))

    full = WsSubscription()
    assert matches_subscription({"type": "RUN_STARTED", "task_id": "x"}, full)

    detail = WsSubscription(active=True, task_ids={"t1"})
    assert matches_subscription({"type": "TEXT_MESSAGE_CHUNK", "task_id": "t1"}, detail)
    assert not matches_subscription({"type": "TEXT_MESSAGE_CHUNK", "task_id": "t2"}, detail)

    status_only = WsSubscription(active=True, status_only_task_ids={"t2"})
    assert matches_subscription({"type": "RUN_STARTED", "task_id": "t2"}, status_only)
    assert matches_subscription(
        {"type": "CUSTOM", "name": "workstep.status", "task_id": "t2"}, status_only
    )
    assert not matches_subscription(
        {"type": "TEXT_MESSAGE_CHUNK", "task_id": "t2"}, status_only
    )
    assert not matches_subscription({"type": "RUN_STARTED", "task_id": "t1"}, status_only)

    session = WsSubscription(active=True, session_ids={"s1"})
    assert matches_subscription({"type": "TEXT_MESSAGE_CHUNK", "session_id": "s1"}, session)
    assert not matches_subscription({"type": "TEXT_MESSAGE_CHUNK", "session_id": "s2"}, session)

    channel = WsSubscription(active=True, channels={"execution"})
    assert matches_subscription({"type": "TOOL_CALL_START", "channel": "execution"}, channel)
    assert not matches_subscription({"type": "TOOL_CALL_START", "channel": "review"}, channel)


@pytest.mark.anyio
async def test_handle_client_message_subscribe_updates_filter(monkeypatch):
    """A subscribe message narrows the connection's event filter."""
    import json
    import main
    from main import WsSubscription

    q = event_bus.subscribe()
    sub = WsSubscription()
    try:
        await main._handle_client_message(
            json.dumps({"type": "subscribe", "task_ids": ["t1"]}),
            sub,
            q,
        )
        assert sub.active is True
        assert sub.task_ids == {"t1"}
        # Matching event reaches the queue…
        await event_bus.publish({"type": "TEXT_MESSAGE_CHUNK", "task_id": "t1"})
        assert (await asyncio.wait_for(q.get(), timeout=1))["task_id"] == "t1"
        # …non-matching does not.
        await event_bus.publish({"type": "TEXT_MESSAGE_CHUNK", "task_id": "t2"})
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(q.get(), timeout=0.1)
    finally:
        event_bus.unsubscribe(q)


@pytest.mark.anyio
async def test_websocket_heartbeat_replies_only_to_originating_connection():
    import json
    import main
    from main import WsSubscription

    origin, other = event_bus.subscribe(), event_bus.subscribe()
    try:
        await main._handle_client_message(
            json.dumps({'type': 'ping', 'nonce': 'heartbeat-1'}),
            WsSubscription(active=True, project_id='project-1'), origin,
        )
        assert origin.get_nowait() == {'type': 'pong', 'nonce': 'heartbeat-1'}
        assert other.empty()
    finally:
        event_bus.unsubscribe(origin)
        event_bus.unsubscribe(other)


@pytest.mark.anyio
async def test_project_websocket_subscription_cannot_escape_project_or_send_commands(monkeypatch):
    import json
    import main
    from streaming.ws import _make_subscription_predicate
    from main import WsSubscription

    sub = WsSubscription(project_id="project-1")
    q = event_bus.subscribe(_make_subscription_predicate(sub))
    try:
        await event_bus.publish({"type": "RUN_STARTED", "project_id": "project-2", "task_id": "t"})
        await event_bus.publish({"type": "RUN_STARTED", "task_id": "t"})
        await event_bus.publish({"type": "TEXT_MESSAGE_CHUNK", "project_id": "project-1",
                                 "channel": "session_chat", "session_id": "private"})
        assert q.empty()
        await event_bus.publish({"type": "RUN_STARTED", "project_id": "project-1", "task_id": "t"})
        assert (await q.get())["project_id"] == "project-1"
        await event_bus.publish({"type": "TEXT_MESSAGE_CHUNK", "project_id": "project-1",
                                 "channel": "execution", "task_id": "t"})
        assert (await q.get())["channel"] == "execution"
        await event_bus.publish({"type": "TEXT_MESSAGE_CHUNK", "project_id": "project-1",
                                 "channel": "coordinator", "task_id": "t"})
        assert (await q.get())["channel"] == "coordinator"
        for channel in ("review", "archive_experience"):
            await event_bus.publish({"type": "TEXT_MESSAGE_CHUNK", "project_id": "project-2",
                                     "channel": channel, "task_id": "t"})
            await event_bus.publish({"type": "TEXT_MESSAGE_CHUNK", "project_id": "project-1",
                                     "channel": channel, "task_id": "t"})
            assert (await q.get())["channel"] == channel
            await event_bus.publish({"type": "TEXT_MESSAGE_CHUNK", "project_id": "project-1",
                                     "channel": channel})
            assert q.empty()

        await main._handle_client_message(json.dumps({
            "type": "subscribe", "project_id": "project-2", "task_ids": ["t"],
            "session_ids": ["visible-chat"], "channels": ["channel_bots"],
        }), sub, q)
        assert sub.project_id == "project-1"
        await event_bus.publish({"type": "CUSTOM", "name": "channel.session_changed",
                                 "project_id": "project-2", "channel": "channel_bots"})
        await event_bus.publish({"type": "CUSTOM", "name": "channel.session_changed",
                                 "project_id": "project-1", "channel": "channel_bots"})
        assert (await q.get())["name"] == "channel.session_changed"
        assert q.empty()
        for channel in ("session_chat", "channel_chat"):
            await event_bus.publish({"type": "TEXT_MESSAGE_CHUNK", "project_id": "project-1",
                                     "channel": channel, "session_id": "visible-chat"})
            assert not q.empty(), f"subscribed {channel} stream must be delivered"
            assert (await q.get())["session_id"] == "visible-chat"
            await event_bus.publish({"type": "TEXT_MESSAGE_CHUNK", "project_id": "project-1",
                                     "channel": channel, "session_id": "other-chat"})
            await event_bus.publish({"type": "TEXT_MESSAGE_CHUNK", "project_id": "project-2",
                                     "channel": channel, "session_id": "visible-chat"})
            assert q.empty()
        await event_bus.publish({"type": "TEXT_MESSAGE_CHUNK", "project_id": "project-1",
                                 "channel": "flow_gen", "session_id": "visible-chat"})
        assert q.empty()
        for channel in ("review", "archive_experience"):
            await event_bus.publish({"type": "TEXT_MESSAGE_CHUNK", "project_id": "project-1",
                                     "channel": channel, "task_id": "other"})
            await event_bus.publish({"type": "TEXT_MESSAGE_CHUNK", "project_id": "project-1",
                                     "channel": channel, "task_id": "t"})
            assert (await q.get())["channel"] == channel
            assert q.empty()
        await event_bus.publish({"type": "RUN_STARTED", "project_id": "project-2", "task_id": "t"})
        assert q.empty()
        await event_bus.publish({"type": "RUN_STARTED", "project_id": "project-1", "task_id": "t"})
        assert (await q.get())["project_id"] == "project-1"

        class Runtime:
            async def cancel(self, task_id):
                raise AssertionError("project websocket cancelled a task")

        monkeypatch.setattr(main, "workflow_runtime", Runtime())
        await main._handle_client_message(json.dumps({"type": "cancel", "task_id": "t"}), sub, q)
        await main._handle_client_message(json.dumps({
            "type": "respond", "intervention_id": "other-project",
        }), sub, q)
    finally:
        event_bus.unsubscribe(q)


@pytest.mark.anyio
async def test_task_runner_events_carry_executor_project_into_agui_feed():
    from services.task_runner import TaskRunner
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    runner = object.__new__(TaskRunner)
    runner._event_bus = event_bus
    runner._database_executor = SimpleNamespace(project_id="project-1", run=AsyncMock(return_value=None))
    q = event_bus.subscribe(lambda event: event.get("project_id") == "project-1")
    try:
        await runner._publish("task-1", "do", {
            "type": "status", "data": {"status": "running", "task_id": "task-1"},
        })
        assert not q.empty()
        assert (await q.get())["project_id"] == "project-1"
        await runner._publish("task-1", "do", {
            "type": "status", "project_id": "project-2",
            "data": {"status": "ready", "task_id": "task-1"},
        })
        assert (await q.get())["project_id"] == "project-1"
    finally:
        event_bus.unsubscribe(q)


def test_remote_metadata_subscription_is_independent_of_selected_project_but_respects_actor_scope():
    from streaming.ws import WsSubscription, parse_subscription, _make_subscription_predicate

    sub = parse_subscription({"type": "subscribe", "remote_project_ids": ["remote:a", "remote:b"]})
    assert sub.remote_project_ids == {"remote:a", "remote:b"}
    predicate = _make_subscription_predicate(sub)
    assert predicate({"type": "CUSTOM", "name": "workstep.remote_project_status", "project_id": "remote:b"})
    assert not predicate({"type": "CUSTOM", "name": "workstep.remote_project_status", "project_id": "remote:c"})
    assert not predicate({"type": "TEXT_MESSAGE_CHUNK", "project_id": "remote:b"})
    scoped = WsSubscription(project_id="local:authorized", active=True, remote_project_ids={"remote:b"})
    assert not _make_subscription_predicate(scoped)({"type": "CUSTOM", "name": "workstep.remote_project_status", "project_id": "remote:b"})


@pytest.mark.anyio
async def test_device_project_switch_updates_metadata_interest_without_connecting_remote_hosts(monkeypatch):
    import main
    import json
    from streaming.ws import WsSubscription
    from types import SimpleNamespace

    calls = []

    async def subscribe(project_id, subscription, *, connect):
        assert connect is False
        calls.append((project_id, subscription))

    monkeypatch.setattr(main, "remote_project_registry", SimpleNamespace(list_public=lambda: [{"id": "remote:a"}, {"id": "remote:b"}]))
    monkeypatch.setattr(main, "remote_project_client", SimpleNamespace(subscribe=subscribe))
    sub = WsSubscription()
    queue = event_bus.subscribe()
    try:
        await main._handle_client_message(json.dumps({"type": "subscribe", "project_id": "remote:a", "remote_project_ids": ["remote:a"]}), sub, queue)
        assert sub.project_id == ""
        assert sub.selected_project_id == "remote:a"
        await main._handle_client_message(json.dumps({"type": "subscribe", "project_id": "remote:b", "remote_project_ids": ["remote:b"]}), sub, queue)
        assert sub.project_id == ""
        assert sub.selected_project_id == "remote:b"
        assert any(project_id == "remote:a" and not payload["channels"] for project_id, payload in calls)
        assert any(project_id == "remote:b" and "project_metadata" in payload["channels"] for project_id, payload in calls)
    finally:
        event_bus.unsubscribe(queue)


@pytest.mark.anyio
async def test_websocket_input_tasks_are_drained_on_parent_cancellation():
    from contextvars import ContextVar
    from streaming.ws import _wait_for_stream_input
    context = ContextVar("test_receive_context", default=None)
    started = asyncio.Event()
    cleaned = []
    queue = asyncio.Queue()

    class Socket:
        async def receive_text(self):
            token = context.set("receiving")
            started.set()
            try:
                await asyncio.Future()
            finally:
                context.reset(token)
                cleaned.append(True)

    pending = asyncio.create_task(_wait_for_stream_input(queue, Socket()))
    await started.wait()
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert cleaned == [True]
    assert not queue._getters


@pytest.mark.anyio
async def test_websocket_input_retrieves_simultaneous_disconnect_and_event():
    from streaming.ws import _wait_for_stream_input
    from starlette.websockets import WebSocketDisconnect
    queue = asyncio.Queue()
    queue.put_nowait({"type": "event"})

    class Socket:
        async def receive_text(self):
            raise WebSocketDisconnect(1005)

    bus_task, ws_task, done = await _wait_for_stream_input(queue, Socket())
    assert bus_task in done and ws_task in done
    assert bus_task.result() == {"type": "event"}
    with pytest.raises(WebSocketDisconnect):
        ws_task.result()


@pytest.mark.anyio
@pytest.mark.parametrize("path", ["/ws", "/ws/share"])
async def test_websocket_route_cancellation_closes_receivers_and_unsubscribes(monkeypatch, path):
    from contextvars import ContextVar
    from unittest.mock import AsyncMock
    import streaming.ws as ws_module
    import services.share as share
    context = ContextVar("route_receive_context", default=None)
    started = asyncio.Event()
    cleaned = []
    initial = list(event_bus._subscribers)
    monkeypatch.setattr(ws_module, "desktop_websocket_allowed", AsyncMock(return_value=True))
    monkeypatch.setattr(ws_module, "websocket_access_allowed", lambda *_: True)
    monkeypatch.setattr(share, "resolve_share_session", lambda _: {"task_id": "test-task"})

    class Socket:
        scope = {}
        query_params = {}

        async def accept(self):
            pass

        async def receive_text(self):
            token = context.set("reading")
            started.set()
            try:
                await asyncio.Future()
            finally:
                context.reset(token)
                cleaned.append(True)

    endpoint = next(route.endpoint for route in app.routes if getattr(route, "path", None) == path)
    call = endpoint(Socket(), session="test-session") if path == "/ws/share" else endpoint(Socket())
    task = asyncio.create_task(call)
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        queues = [queue for queue, _ in event_bus._subscribers if (queue, None) not in initial]
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cleaned == [True]
        assert event_bus._subscribers == initial
        assert all(not queue._getters for queue in queues)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
