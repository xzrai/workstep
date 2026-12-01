"""WebSocket endpoints: real-time event stream, share stream, remote-project socket.

This module owns every ``/ws*`` route (the main event stream, the read-only
share stream, and the daemon-to-daemon remote-project socket) plus the
subscription parsing/filtering helpers, keeping ``main.py`` as a thin entry
point.

The daemon's service singletons (``event_bus``, ``workflow_runtime``,
``remote_project_client`` …) are resolved lazily from :mod:`main` at call
time. That mirrors how other modules wire themselves (e.g.
``api.remote_project`` does ``from main import ...`` inside functions) and
keeps monkeypatch-based tests working without creating an import cycle.
"""

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder

from engines.core.agui import is_status_event

from streaming.remote_host import RemoteRouteDispatcher
from streaming.remote_host import serve_remote_project_socket
from api.remote_access_guard import websocket_access_allowed
from api.desktop_security import desktop_websocket_allowed

logger = logging.getLogger(__name__)


async def _wait_for_stream_input(queue, ws):
    """Drain both children in their own contexts, including parent cancellation."""
    bus_task = asyncio.create_task(queue.get())
    ws_task = asyncio.create_task(ws.receive_text())
    tasks = (bus_task, ws_task)
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        return bus_task, ws_task, done
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _main():
    """Return the daemon entry-point module (lazy to avoid an import cycle)."""
    import main  # noqa: PLC0415 — resolved at call time, not import time

    return main


async def _local_project_summary(project_id: str) -> dict[str, Any] | None:
    manager = _main().project_manager
    try:
        return await manager.run_db(project_id, lambda project: {
            **manager.project_summary(project), "type": "local", "connection_status": "local",
        })
    except ValueError:
        return None


_SUBSCRIBE_KEYS = ("task_ids", "status_only_task_ids", "session_ids", "channels", "remote_project_ids")
_PROJECT_EVENT_CHANNELS = frozenset({
    "execution", "coordinator", "review", "archive_experience", "session_chat", "channel_chat", "channel_bots", "prototype", "task_board",
})


@dataclass
class WsSubscription:
    """单个 WebSocket 连接的订阅状态。

    首次 ``subscribe`` 消息之前保持"全量"（向后兼容）；收到 subscribe 后
    事件满足任一维度即推送：
    - ``task_ids`` — 订阅任务的全量事件流（任务详情页）；
    - ``status_only_task_ids`` — 仅订阅这些任务的状态类事件（任务列表）；
    - ``session_ids`` — 按助手会话订阅（``session_chat`` / ``flow_gen`` 等）；
    - ``channels`` — 按 channel 订阅。
    """

    task_ids: set[str] = field(default_factory=set)
    status_only_task_ids: set[str] = field(default_factory=set)
    session_ids: set[str] = field(default_factory=set)
    channels: set[str] = field(default_factory=set)
    project_id: str = ""
    selected_project_id: str = ""
    prototype_edit: bool = False
    roundtable_local: bool = False
    remote_project_ids: set[str] = field(default_factory=set)
    active: bool = False


def parse_subscription(msg: dict[str, Any]) -> WsSubscription:
    """把 subscribe 消息解析为订阅状态；不含任何订阅键时重置为全量。"""
    if not any(key in msg for key in _SUBSCRIBE_KEYS) and not msg.get("project_id"):
        return WsSubscription()
    sub = WsSubscription(active=True)
    sub.project_id = str(msg.get("project_id") or "")
    for key in _SUBSCRIBE_KEYS:
        values = msg.get(key)
        if isinstance(values, (list, set, tuple)):
            setattr(sub, key, {str(v) for v in values if v})
    return sub


def matches_subscription(event: dict[str, Any], sub: WsSubscription) -> bool:
    """判断事件是否命中订阅；未激活订阅（全量模式）恒为 True。"""
    if event.get("channel") == "task_board":
        selected = sub.project_id or sub.selected_project_id
        return bool(selected and "task_board" in sub.channels and event.get("project_id") == selected)
    if not sub.active:
        return True
    if event.get("type") == "CUSTOM" and event.get("name") in {
        "workstep.gateway_connection_changed", "workstep.speech_output_changed", "workstep.digital_person_changed", "workstep.digital_calendar_changed",
    }:
        return not sub.project_id
    if (
        event.get("type") == "CUSTOM"
        and event.get("name") == "workstep.remote_project_status"
        and (event.get("project_id") in sub.remote_project_ids
             or event.get("project_id") == (sub.project_id or sub.selected_project_id))
    ):
        return True
    if event.get("type") == "CUSTOM" and event.get("name") == "digital_person.proactive_message":
        return not sub.project_id and "digital_person" in sub.channels
    task_id = event.get("task_id")
    if task_id:
        if task_id in sub.task_ids:
            return True
        if task_id in sub.status_only_task_ids:
            if is_status_event(event):
                return True
    session_id = event.get("session_id")
    if session_id and session_id in sub.session_ids:
        return True
    channel = event.get("channel")
    if channel and channel in sub.channels:
        selected = sub.project_id or sub.selected_project_id
        return not selected or event.get("project_id") == selected
    return False


def _make_subscription_predicate(sub: WsSubscription):
    """返回基于当前订阅状态的过滤谓词（供 EventBus 使用）。"""

    def predicate(event: dict[str, Any]) -> bool:
        if event.get("channel") == "roundtable":
            selected = sub.project_id or sub.selected_project_id
            return bool(sub.roundtable_local and sub.active
                        and event.get("session_id") in sub.session_ids
                        and (not selected or event.get("project_id") == selected))
        if sub.project_id:
            if event.get("project_id") != sub.project_id:
                return False
            channel = event.get("channel")
            if channel is not None and channel not in _PROJECT_EVENT_CHANNELS:
                return False
            if channel == "prototype" and not sub.prototype_edit:
                return False
            if channel in ("review", "archive_experience") and not event.get("task_id"):
                return False
            if channel in ("session_chat", "channel_chat", "prototype"):
                return bool(sub.active and event.get("session_id") in sub.session_ids)
            if event.get("session_id") and not event.get("task_id"):
                return False
        return matches_subscription(event, sub)

    return predicate


async def _handle_client_message(
    raw: str,
    subscription: WsSubscription | None = None,
    queue: asyncio.Queue | None = None,
):
    """Process incoming WebSocket messages from client."""
    main = _main()
    try:
        msg = json.loads(raw)
        msg_type = msg.get("type")
        if msg_type == "ping":
            if queue is not None:
                try:
                    queue.put_nowait({"type": "pong", "nonce": msg.get("nonce")})
                except asyncio.QueueFull:
                    logger.warning("WebSocket heartbeat queue full")
            return

        # Project sessions may narrow their feed, but never select another
        # project or invoke global intervention/task controls.
        scoped_project_id = subscription.project_id if subscription is not None else ""
        if scoped_project_id and msg_type != "subscribe":
            logger.warning("Project WebSocket command denied: %s", msg_type)
            return

        if msg_type == "subscribe":
            if subscription is None or queue is None:
                logger.warning("WS subscribe ignored (no connection context)")
                return
            new_sub = parse_subscription(msg)
            previous_remote_ids = subscription.remote_project_ids.copy()
            subscription.task_ids = new_sub.task_ids
            subscription.status_only_task_ids = new_sub.status_only_task_ids
            subscription.session_ids = new_sub.session_ids
            subscription.channels = new_sub.channels
            # project_id is the authenticated actor scope, never the browser's
            # current selection. Keeping them separate permits A/B switching.
            subscription.selected_project_id = new_sub.project_id
            subscription.remote_project_ids = new_sub.remote_project_ids if not scoped_project_id else set()
            subscription.active = new_sub.active
            main.event_bus.set_filter(queue, _make_subscription_predicate(subscription))
            if not scoped_project_id:
                project_id = str(msg.get("project_id") or "")
                registered = {p['id'] for p in await asyncio.to_thread(main.remote_project_registry.list_public)}
                wanted = subscription.remote_project_ids | ({project_id} if project_id in registered else set())
                for remote_id in (wanted | previous_remote_ids) & registered:
                    forwarded = {**msg, "channels": [*new_sub.channels, "project_metadata"]}
                    if remote_id not in wanted:
                        forwarded = {"task_ids": [], "status_only_task_ids": [], "session_ids": [], "channels": []}
                    try:
                        # Remember metadata interest without waiting for a
                        # remote network connection on the browser WS reader.
                        await main.remote_project_client.subscribe(remote_id, forwarded, connect=False)
                    except Exception as exc:
                        logger.info("Remote project subscription deferred: %s", exc)
            logger.info(
                "WS subscribe: tasks=%d status_only=%d sessions=%d channels=%d",
                len(subscription.task_ids),
                len(subscription.status_only_task_ids),
                len(subscription.session_ids),
                len(subscription.channels),
            )

        elif msg_type == "respond":
            intervention_id = msg.get("intervention_id")
            data = msg.get("data", {})
            if intervention_id:
                delivered = main.intervention_manager.deliver_response(
                    intervention_id, data
                )
                logger.info("WS intervention respond: %s → %s", intervention_id, delivered)
            else:
                logger.warning("WS respond missing intervention_id")

        elif msg_type == "cancel":
            task_id = msg.get("task_id")
            if task_id and main.workflow_runtime:
                await main.workflow_runtime.cancel(task_id)
                logger.info("Cancelled task: %s", task_id)

        else:
            logger.warning("Unknown WS message type: %s", msg_type)

    except json.JSONDecodeError:
        logger.warning("Invalid JSON from client: %s", raw[:100])


# Event types that shouldn't leak to external share viewers.
_SHARE_SCRUBBED_EVENT_TYPES = {
    "engine_state",
}


def register_websocket_routes(app: FastAPI) -> None:
    """Attach all ``/ws*`` endpoints (main, share, remote-project) to the app."""

    @app.websocket("/ws/remote-project")
    async def remote_project_ws_endpoint(ws: WebSocket):
        if not await desktop_websocket_allowed(ws):
            await ws.close(code=4401, reason="desktop authentication required")
            return
        dispatcher = RemoteRouteDispatcher(app)
        try:
            await serve_remote_project_socket(
                ws,
                dispatcher=dispatcher,
                access_service=_main().remote_access_service,
                event_bus=_main().event_bus,
                project_summary=_local_project_summary,
            )
        finally:
            await dispatcher.aclose()

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket):
        """WebSocket endpoint for real-time event streaming.

        - Server → Client: task events, status updates
        - Client → Server: respond, cancel commands

        Events are fanned out globally by the EventBus; each connection may
        send ``{"type":"subscribe", ...}`` to narrow what it receives (see
        ``WsSubscription``). Before the first subscribe message the connection
        receives everything (backward compatible).
        """
        if ws.query_params.get('calendar_device')=='1':
            from api.native_calendar import device_socket
            await device_socket(ws)
            return
        main = _main()
        if not await desktop_websocket_allowed(ws):
            await ws.close(code=4401, reason="desktop authentication required")
            return
        if not await asyncio.to_thread(
            websocket_access_allowed, ws, main.remote_access_service
        ):
            await ws.close(code=4401, reason="remote access locked")
            return
        await ws.accept()
        actor = ws.scope.get("managed_actor")
        project_id = actor.project_id if actor is not None else None
        from api.workspace_access import workspace_access_allowed
        subscription = WsSubscription(
            project_id=project_id or "", prototype_edit=bool(actor and actor.project_access_level == "edit"),
            roundtable_local=await workspace_access_allowed(ws, "local"),
        )
        queue = main.event_bus.subscribe(_make_subscription_predicate(subscription))
        try:
            while True:
                bus_task, ws_task, done = await _wait_for_stream_input(queue, ws)

                if bus_task in done:
                    event = bus_task.result()
                    if event is None:  # shutdown sentinel
                        break
                    await ws.send_json(jsonable_encoder(event))

                if ws_task in done:
                    raw = ws_task.result()
                    await _handle_client_message(raw, subscription, queue)

        except WebSocketDisconnect:
            logger.debug("WebSocket client disconnected")
        finally:
            main.event_bus.unsubscribe(queue)

    @app.websocket("/ws/share")
    async def ws_share_endpoint(ws: WebSocket, session: str = ""):
        """Read-only WebSocket for share viewers.

        Authenticates via the ``session`` query parameter (a session token
        minted by ``POST /api/task-share/public/{token}/unlock``). Subscribes
        to the event bus and forwards only events belonging to the shared
        task, with internal engine state filtered out.
        """
        from services.share import resolve_share_session

        if not await desktop_websocket_allowed(ws):
            await ws.close(code=4401, reason="desktop authentication required")
            return

        ctx = await asyncio.to_thread(resolve_share_session, session) if session else None
        if ctx is None:
            await ws.close(code=4401, reason="unauthorized")
            return

        await _serve_share_stream(ws, ctx)

    @app.websocket("/ws/platform-share")
    async def ws_platform_share_endpoint(ws: WebSocket):
        # Only the verified managed bridge can supply this scope. Cookies,
        # query parameters and owner project credentials cannot grant access.
        scope = ws.scope.get('gateway_share_scope')
        if not isinstance(scope, dict):
            await ws.close(code=4401, reason='share ticket required')
            return
        await _serve_share_stream(ws, {
            'task_id': scope['task_id'], 'project_id': scope['host_project_id'],
        })


async def _serve_share_stream(ws: WebSocket, ctx: dict):
    """Shared task-only event delivery for local and Gateway visitors."""
    from services.share import _scrub_events

    task_id = ctx['task_id']
    project_id = ctx.get('project_id')
    await ws.accept()

    def share_predicate(event):
        return (event.get('task_id') == task_id
                and (not project_id or event.get('project_id') == project_id)
                and event.get('type') not in _SHARE_SCRUBBED_EVENT_TYPES
                and bool(_scrub_events([event])))

    main = _main()
    queue = main.event_bus.subscribe(share_predicate)
    try:
        while True:
            expiry = ctx.get('expires_at')
            remaining = max(0, (expiry - datetime.now(timezone.utc)).total_seconds()) if expiry else None
            try:
                bus_task, ws_task, done = await asyncio.wait_for(
                    _wait_for_stream_input(queue, ws), timeout=remaining,
                )
            except asyncio.TimeoutError:
                await ws.close(code=4401, reason='share expired')
                break
            if ws_task in done:
                # Writes use authorized HTTP operations, never socket commands.
                break
            if bus_task in done:
                event = bus_task.result()
                if event is None:
                    break
                await ws.send_json(jsonable_encoder(event))
    except WebSocketDisconnect:
        logger.debug('Share WS disconnected for task %s', task_id)
    finally:
        main.event_bus.unsubscribe(queue)
