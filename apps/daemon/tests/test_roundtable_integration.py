"""Roundtable HTTP and persisted scheduling behavior through the daemon app."""

import asyncio
from contextlib import asynccontextmanager
import json
import threading

import pytest
from httpx import ASGITransport, AsyncClient

from agent_assistants.chat_session import ChatSessionModule
from services.config import config_store
from services.project import ProjectManager
from services.task import TaskService
from streaming.bus import EventBus


CHAT = "/api/chat-sessions"


@pytest.fixture
async def roundtable_api(tmp_path, monkeypatch):
    import main
    from agent_assistants.roundtable import RoundtableModule

    config_store.set_user_name("Roundtable tester")
    manager = ProjectManager()
    bus = EventBus()
    chat = ChatSessionModule(bus, manager)
    roundtable = RoundtableModule(bus, manager)
    project, other = (
        manager.init_project(tmp_path / name) for name in ("shared", "separate")
    )
    monkeypatch.setattr(main, "project_manager", manager)
    monkeypatch.setattr(main, "chat_session_module", chat)
    monkeypatch.setattr(main, "roundtable_module", roundtable)
    monkeypatch.setattr(main, "event_bus", bus)
    monkeypatch.setattr(main, "task_service", TaskService(bus))
    try:
        async with AsyncClient(
            transport=ASGITransport(app=main.app, client=("127.0.0.1", 1234)),
            base_url="http://localhost",
        ) as client:
            yield client, project, other
    finally:
        await roundtable.shutdown()
        await chat.shutdown()
        await bus.close()
        manager.close_all()


def successful(response):
    assert response.is_success, response.text
    return response.json()


async def create(client, project, *, kind=None):
    body = {"project_id": project.id, "title": "Roundtable integration"}
    if kind is not None:
        body["kind"] = kind
    return successful(await client.post(CHAT, json=body))["id"]


def route(session):
    return f"{CHAT}/{session}/roundtable"


async def snapshot(client, project, session):
    return successful(await client.get(route(session), params={"project_id": project.id}))


@pytest.mark.anyio
async def test_roundtable_has_its_own_entry_and_project_scope(roundtable_api):
    client, project, other = roundtable_api
    ordinary = await create(client, project)
    session = await create(client, project, kind="roundtable")

    defaults = successful(await client.get(CHAT, params={"project_id": project.id}))
    assert [row["id"] for row in defaults["sessions"]] == [ordinary]
    expanded = successful(await client.get(
        CHAT, params={"project_id": project.id, "include_roundtable": "true"},
    ))
    assert {row["id"]: row.get("kind", "ordinary") for row in expanded["sessions"]} == {
        ordinary: "ordinary", session: "roundtable",
    }

    state = await snapshot(client, project, session)
    assert state["session_id"] == session
    assert state["active_round_id"] is None
    assert state["topic"] is None
    assert len(state["members"]) == 1
    assert state["messages"] and state["messages"][0]["role"] == "assistant"
    assert state["latest_message_by_member"] == {}

    for addressed_project, session_id in [(other, session), (project, ordinary)]:
        denied = await client.get(route(session_id), params={"project_id": addressed_project.id})
        assert denied.status_code in {403, 404}, denied.text

    ordinary_route = await client.post(
        f"{CHAT}/{session}/chat",
        json={"project_id": project.id, "content": "Ordinary chat must not run this session"},
        headers={"Idempotency-Key": "ordinary-send"},
    )
    assert ordinary_route.status_code in {400, 404, 409}, ordinary_route.text
    assert (await snapshot(client, project, session))["messages"] == state["messages"]


@pytest.mark.anyio
async def test_roundtable_snapshot_keeps_health_responsive_while_sql_waits(roundtable_api, monkeypatch):
    client, project, _other = roundtable_api
    session = await create(client, project, kind="roundtable")
    entered = threading.Event()
    release = threading.Event()
    execute = project.db.execute_sql

    def slow_chat_select(sql, params=None, commit=None):
        if not entered.is_set() and sql.lstrip().startswith("SELECT"):
            entered.set()
            release.wait(timeout=2)
        return execute(sql, params)

    monkeypatch.setattr(project.db, "execute_sql", slow_chat_select)
    pending = asyncio.create_task(snapshot(client, project, session))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        assert not pending.done(), "Project SQL held the event loop"
        health = await asyncio.wait_for(client.get("/api/health"), timeout=0.25)
        assert health.status_code == 200
        assert not pending.done()
    finally:
        release.set()
        await pending


async def send(client, project, session, content, key):
    return successful(await client.post(
        f"{route(session)}/messages",
        json={"project_id": project.id, "content": content},
        headers={"Idempotency-Key": key},
    ))


async def wait_for_round(client, project, session, status):
    async with asyncio.timeout(3):
        while True:
            state = await snapshot(client, project, session)
            if any(item["status"] == status for item in state["rounds"]):
                return state
            await asyncio.sleep(0.01)


@pytest.mark.anyio
async def test_stop_discards_late_output_and_resume_preserves_queue(roundtable_api, monkeypatch):
    import main

    client, project, _other = roundtable_api
    session = await create(client, project, kind="roundtable")
    started = asyncio.Event()
    cancelled = asyncio.Event()
    release = asyncio.Event()
    calls = []
    stale = "This cancelled result must never appear"

    async def fake_model_turn(project_id, session_id, member, instruction, materials, budget, stage):
        calls.append((project_id, session_id, instruction, stage))
        if len(calls) == 1:
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
                return {"action": "answer", "content": stale}
        return {"action": "answer", "content": "Resumed request answered"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", fake_model_turn)
    await send(client, project, session, "First request", "first")
    await asyncio.wait_for(started.wait(), timeout=2)
    assert (await snapshot(client, project, session))["active_agent_id"] == "host"
    draft = successful(await client.post(f"{route(session)}/drafts", json={
        "project_id": project.id, "content": "Keep this draft",
    }))
    archive_route = f"{CHAT}/{session}/archive"
    archive = {"project_id": project.id, "archived": True}
    assert not (await client.patch(archive_route, json=archive)).is_success
    repeated = await asyncio.gather(*[
        send(client, project, session, "Second request", "second") for _ in range(2)
    ])
    assert repeated[0]["round_id"] == repeated[1]["round_id"]
    stopped = asyncio.create_task(client.post(
        f"{route(session)}/stop", json={"project_id": project.id},
    ))
    try:
        await asyncio.wait_for(cancelled.wait(), timeout=2)
        during = await snapshot(client, project, session)
        assert during["paused"]
        assert [item["status"] for item in during["rounds"]].count("queued") == 1
        assert [message["content"] for message in during["messages"]].count("Second request") == 1
        assert len(calls) == 1
    finally:
        release.set()
        successful(await stopped)

    await wait_for_round(client, project, session, "stopped")
    successful(await client.patch(archive_route, json=archive))
    assert (await snapshot(client, project, session))["archived"]
    successful(await client.patch(archive_route, json={**archive, "archived": False}))
    restored = await snapshot(client, project, session)
    assert not restored["archived"] and restored["paused"]
    assert [entry["id"] for entry in restored["drafts"]] == [draft["id"]]
    assert len(calls) == 1
    successful(await client.post(f"{route(session)}/resume", json={"project_id": project.id}))
    finished = await wait_for_round(client, project, session, "succeeded")
    assert len(calls) == 2
    assert all(call[:2] == (project.id, session) and call[-1] == "host" for call in calls)
    assert finished["active_round_id"] is None
    assert not finished["paused"]
    visible = [message["content"] for message in finished["messages"]]
    assert "Resumed request answered" in visible
    assert stale not in visible


@pytest.mark.anyio
async def test_remote_project_read_cannot_open_local_roundtable(roundtable_api, monkeypatch):
    import main
    from services.gateway_client.bridge import ManagedHttpBridge
    from workstep_gateway_protocol import FrameType, ProxyFrame

    client, project, _other = roundtable_api
    session = await create(client, project, kind="roundtable")
    initial = await snapshot(client, project, session)
    message_id = initial["messages"][0]["id"]
    monkeypatch.setattr(main.gateway_client, "managed_config", object())

    async def remote_status(path):
        frames = []

        async def capture(frame):
            frames.append(frame)

        request = ManagedHttpBridge(main.app, "roundtable-scope", {
            "method": "GET", "path": path, "query": f"project_id={project.id}",
            "headers": [], "user_id": "reader", "username": "Reader",
            "project_id": project.id, "access_level": "read",
        }, capture, "local-device")
        request.start_task()
        await request.feed(ProxyFrame(
            stream_id="roundtable-scope", type=FrameType.http_request, payload={"phase": "end"},
        ))
        await asyncio.wait_for(request._task, timeout=2)
        return frames[0].payload["status"]

    assert await remote_status(route(session)) == 403
    assert await remote_status(f"{CHAT}/{session}") in {403, 404}
    assert await remote_status(f"{CHAT}/{session}/messages/{message_id}") in {403, 404}



@asynccontextmanager
async def open_socket(app):
    to_app = asyncio.Queue()
    from_app = asyncio.Queue()
    task = asyncio.create_task(app({
        "type": "websocket", "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1", "scheme": "ws", "path": "/ws", "raw_path": b"/ws",
        "query_string": b"", "root_path": "", "client": ("127.0.0.1", 1235),
        "server": ("localhost", 80),
        "headers": [(b"host", b"localhost"), (b"origin", b"http://localhost")],
        "subprotocols": [],
    }, to_app.get, from_app.put))

    async def send(payload):
        await to_app.put({"type": "websocket.receive", "text": json.dumps(payload)})

    async def receive():
        response = await asyncio.wait_for(from_app.get(), timeout=2)
        assert response["type"] == "websocket.send", response
        return json.loads(response["text"])

    try:
        await to_app.put({"type": "websocket.connect"})
        accepted = await asyncio.wait_for(from_app.get(), timeout=2)
        assert accepted["type"] == "websocket.accept", accepted
        yield send, receive
    finally:
        await to_app.put({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(task, timeout=2)


@pytest.mark.anyio
async def test_roundtable_socket_requires_the_selected_session(roundtable_api):
    import main

    client, project, other = roundtable_api
    session = await create(client, project, kind="roundtable")
    sibling = await create(client, project, kind="roundtable")
    unrelated = await create(client, other, kind="roundtable")

    async def publish(project_id, session_id):
        await main.event_bus.publish({
            "type": "CUSTOM", "name": "roundtable.changed", "channel": "roundtable",
            "project_id": project_id, "session_id": session_id, "value": {},
        })

    async with open_socket(main.app) as (send_socket, receive_socket):
        await publish(project.id, session)
        await send_socket({"type": "ping", "nonce": "ready"})
        assert await receive_socket() == {"type": "pong", "nonce": "ready"}

        await send_socket({
            "type": "subscribe", "project_id": project.id,
            "session_ids": [session], "channels": ["roundtable"],
        })
        await send_socket({"type": "ping", "nonce": "subscribed"})
        assert await receive_socket() == {"type": "pong", "nonce": "subscribed"}

        await publish(project.id, sibling)
        await publish(other.id, unrelated)
        await publish(project.id, session)

        event = await receive_socket()
        assert event["type"] == "CUSTOM"
        assert event["name"] == "roundtable.changed"
        assert event["session_id"] == session


@pytest.mark.anyio
async def test_model_results_drive_dependencies_evidence_and_plan_handoff(roundtable_api, monkeypatch):
    import main
    from agent_assistants import roundtable_model
    from models import Task

    client, project, _other = roundtable_api
    session = await create(client, project, kind="roundtable")
    evidence = project.path / "docs" / "archive.md"
    evidence.parent.mkdir()
    evidence.write_text("已归档的对话保留消息，并可由用户恢复。", encoding="utf-8")
    examined = []
    calls = []
    plan_content = "增加归档恢复入口，再验证对话历史完整性。"

    class FakeTau:
        def spawn_coordinator(self, prompt, cwd, **kwargs):
            assert kwargs["roundtable_request_budget"] is not None
            assert "roundtable_stage" in kwargs["system_prompt"]

    async def fake_invoke(engine_id, model, cwd, prompt, session_id, on_event, *, spawner, **kwargs):
        assert engine_id == "tau"
        spawner(FakeTau())
        instruction = prompt.split("<current_message>\n", 1)[1].split("</current_message>", 1)[0].strip()
        material = prompt.split("<roundtable_materials>\n", 1)[1].split("</roundtable_materials>", 1)[0]
        materials = json.loads(material.split("\n\n", 1)[1])
        calls.append(instruction)
        if instruction == "设计归档恢复":
            result = {
                "action": "discuss", "topic": "归档恢复", "content": "先核对规则，再写用例。",
                "assignments": [
                    {"name": "测试", "role": "qa", "task": "写恢复用例", "depends_on": ["研发"]},
                    {"name": "研发", "role": "engineering", "task": "核对恢复规则"},
                ],
            }
            native = "native-host"
        elif instruction == "核对恢复规则":
            rows = materials.get("evidence", [])
            if rows:
                assert rows[0]["locator"] == "docs/archive.md"
                assert "可由用户恢复" in rows[0]["text"]
                examined.append(rows[0]["id"])
                result = {
                    "content": "恢复不丢失对话历史。", "summary": "恢复保留历史",
                    "source_ids": examined[:],
                }
            else:
                result = {"lookup": {"path": "docs/archive.md"}}
            native = "native-engineering"
        elif instruction.startswith("向测试转问 "):
            result = {"content": "请测试再核对。", "follow_up": {
                "target_agent_id": instruction.removeprefix("向测试转问 "), "task": "复核直接回复",
            }}
            native = "native-engineering"
        elif instruction == "复核直接回复":
            result = {"content": "已复核直接回复。"}
            native = "native-qa"
        elif instruction == "写恢复用例":
            assert "恢复保留历史" in json.dumps(materials["dependencies"], ensure_ascii=False)
            result = {"content": "恢复后比对完整历史。"}
            native = "native-qa"
        else:
            assert "恢复后比对完整历史" in json.dumps(materials["dependencies"], ensure_ascii=False)
            assert materials["source_details"][0]["id"] == examined[0]
            result = {
                "content": "归档后可恢复，恢复后核对历史。",
                "plan": plan_content, "source_ids": examined[:],
                "verified_findings": [
                    {"claim": "归档会话仍可恢复", "source_id": examined[0],
                     "quote": "并可由用户恢复。", "explanation": "规则明确允许用户恢复归档会话。"},
                    {"claim": "恢复操作需要管理员", "source_id": examined[0],
                     "quote": "管理员才有恢复权限。", "explanation": "规则应明确管理员权限。"},
                ],
            }
            native = "native-host"
        return json.dumps(result, ensure_ascii=False), [], native

    monkeypatch.setattr(roundtable_model, "invoke_engine", fake_invoke)
    await send(client, project, session, "设计归档恢复", "dependency-order")
    async with asyncio.timeout(5):
        while True:
            state = await snapshot(client, project, session)
            if state["rounds"][0]["status"] not in {"queued", "running"}:
                break
            await asyncio.sleep(0.01)
    assert state["rounds"][0]["status"] == "succeeded", state["rounds"]
    assert calls[:4] == ["设计归档恢复", "核对恢复规则", "核对恢复规则", "写恢复用例"]
    assert len(calls) == 5
    assert all(message["content"] != "先核对规则，再写用例。" for message in state["messages"])
    assert state["topic"]["title"] == "归档恢复"
    assert len({member["id"] for member in state["members"]}) == 3
    assert [row["task"] for row in state["topic"]["assignments"]] == ["核对恢复规则", "写恢复用例"]
    assert any(message["content"] == "归档后可恢复，恢复后核对历史。" for message in state["messages"])
    findings = {entry["content"]: entry for entry in state["topic"]["entries"]}
    assert findings["归档会话仍可恢复"]["kind"] == "fact"
    assert findings["归档会话仍可恢复"]["verification"]["quote"] == "并可由用户恢复。"
    assert findings["恢复操作需要管理员"]["kind"] == "assumption"

    dev_id = next(member["id"] for member in state["members"] if member["name"] == "研发")
    qa_id = next(member["id"] for member in state["members"] if member["name"] == "测试")
    accepted = successful(await client.post(
        f"{route(session)}/messages",
        json={"project_id": project.id, "content": f"向测试转问 {qa_id}", "target_agent_id": dev_id},
        headers={"Idempotency-Key": "direct-recipient"},
    ))
    async with asyncio.timeout(3):
        while True:
            directed = await snapshot(client, project, session)
            if directed["rounds"][-1]["status"] not in {"queued", "running"}:
                break
            await asyncio.sleep(0.01)
    assert directed["rounds"][-1]["status"] == "succeeded"
    sent = next(message for message in directed["messages"] if message["id"] == accepted["message_id"])
    follow_up = next(message for message in directed["messages"] if message["content"] == "请测试再核对。")
    assert sent["target_agent_id"] == dev_id
    assert follow_up["target_agent_id"] == qa_id
    answer = next(message for message in directed["messages"] if message["content"] == "已复核直接回复。")
    assert answer["target_agent_id"] == dev_id
    assert directed["latest_message_by_member"][dev_id] == follow_up["id"]
    assert directed["latest_message_by_member"][qa_id] == answer["id"]
    from agent_assistants import roundtable_store

    with monkeypatch.context() as limited:
        limited.setattr(roundtable_store, "MAX_MESSAGES", 1)
        window = await snapshot(client, project, session)
        assert len(window["messages"]) == 1
        assert window["latest_message_by_member"] == directed["latest_message_by_member"]
    page = successful(await client.get(f"{CHAT}/{session}", params={"project_id": project.id, "limit": 3}))
    assert next(message for message in page["messages"] if message["id"] == follow_up["id"])["target_agent_id"] == qa_id
    original = successful(await client.get(f"{CHAT}/{session}/messages/{sent['id']}", params={"project_id": project.id}))
    assert original["target_agent_id"] == dev_id

    plan_id = state["topic"]["plan"]["id"]
    plan_route = f"{route(session)}/plans/{plan_id}"
    query = {"project_id": project.id}
    shown = successful(await client.get(plan_route, params=query))
    assert shown["status"] == "current" and shown["content"] == plan_content
    workflow = await main.project_manager.run_db(project.id, lambda current: main.project_manager.create_workflow(
        current, "RoundtableWorkflow", {"steps": [{"key": "build", "review": {"mode": "skip"}}]},
    ))
    handoff = {**query, "workflow_id": workflow["id"]}
    receipt = successful(await client.post(f"{plan_route}/handoff", json=handoff))
    task = await main.project_manager.run_db(
        project.id, lambda _project: Task.get_by_id(receipt["task_id"]).description,
    )
    assert task == plan_content

    evidence.write_text("归档后仅可查看。", encoding="utf-8")
    shown = successful(await client.get(plan_route, params=query))
    assert shown["status"] == "stale" and shown["content"] == plan_content
    refused = await client.post(f"{plan_route}/handoff", json=handoff)
    assert refused.status_code == 409, refused.text
    assert await main.project_manager.run_db(project.id, lambda _project: Task.select().count()) == 1


@pytest.mark.anyio
async def test_member_reset_rejects_old_version_and_late_model_result(roundtable_api, monkeypatch):
    import main

    client, project, _other = roundtable_api
    session = await create(client, project, kind="roundtable")
    member = (await snapshot(client, project, session))["members"][0]
    started = asyncio.Event()
    cancelled = asyncio.Event()
    stale = "Stale member generation"

    async def fake_model_turn(project_id, session_id, current, instruction, materials, budget, stage):
        if instruction == "before reset":
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelled.set()
                return {"action": "answer", "content": stale}
        assert current["version"] == member["version"] + 1
        return {"action": "answer", "content": "Fresh member generation"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", fake_model_turn)
    await send(client, project, session, "before reset", "before")
    await asyncio.wait_for(started.wait(), timeout=2)
    body = {"project_id": project.id, "agent_id": member["id"], "version": member["version"]}
    reset = successful(await client.post(f"{route(session)}/reset", json=body))
    assert reset["members"][0]["version"] == member["version"] + 1
    await asyncio.wait_for(cancelled.wait(), timeout=2)
    await wait_for_round(client, project, session, "interrupted")

    rejected = await client.post(f"{route(session)}/reset", json=body)
    assert rejected.status_code == 409, rejected.text
    await send(client, project, session, "after reset", "after")
    state = await wait_for_round(client, project, session, "succeeded")
    visible = [message["content"] for message in state["messages"]]
    assert stale not in visible
    assert "Fresh member generation" in visible
