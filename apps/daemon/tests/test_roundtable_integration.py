"""Roundtable HTTP and persisted scheduling behavior through the daemon app."""

import asyncio
import base64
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


def direct_answer(request, answer):
    return {"action": "answer", "content": answer, "answer_evidence": {"user_quote": request, "result_quote": answer}}


@pytest.fixture
async def roundtable_api(tmp_path, monkeypatch):
    import main
    from agent_assistants.roundtable import RoundtableModule

    # Model transport is replaced below; do not require a locally installed CLI.
    from engines.codex import CodexEngine
    from engines.core.registry import ENGINE_REGISTRY
    monkeypatch.setitem(ENGINE_REGISTRY, "codex", CodexEngine)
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
@pytest.mark.parametrize("operation", ["snapshot", "submit"])
async def test_roundtable_title_keeps_health_responsive_while_sql_waits(roundtable_api, monkeypatch, operation):
    import main

    client, project, _other = roundtable_api
    session = successful(await client.post(CHAT, json={"project_id": project.id, "kind": "roundtable"}))["id"]
    entered = threading.Event()
    release = threading.Event()
    execute = project.db.execute_sql

    def slow_chat_select(sql, params=None, commit=None):
        if not entered.is_set() and sql.startswith('SELECT "t1"."content" FROM "chat_messages"'):
            entered.set()
            release.wait(timeout=2)
        return execute(sql, params)

    async def model(_project, _session, _member, instruction, _materials, _budget, _stage):
        return direct_answer(instruction, "已记录请求。")

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    monkeypatch.setattr(project.db, "execute_sql", slow_chat_select)
    pending = asyncio.create_task(snapshot(client, project, session) if operation == "snapshot"
                                  else send(client, project, session, "检查标题。", "title"))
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


@pytest.mark.anyio
async def test_roundtable_uses_ordinary_default_and_first_user_sentence_for_title(roundtable_api, monkeypatch):
    import main
    from models import ChatSession

    client, project, _ = roundtable_api
    params = {"project_id": project.id}
    ordinary = successful(await client.post(CHAT, json=params))
    roundtable = successful(await client.post(CHAT, json={**params, "kind": "roundtable"}))
    session = roundtable["id"]

    async def model(_project, _session, _member, instruction, _materials, _budget, _stage):
        return direct_answer(instruction, "已记录请求。")

    async def check_title(expected):
        listed = successful(await client.get(CHAT, params={**params, "include_roundtable": True}))
        assert next(item for item in listed["sessions"] if item["id"] == session)["title"] == expected
        assert successful(await client.get(f"{CHAT}/{session}", params=params))["title"] == expected
        assert (await snapshot(client, project, session))["title"] == expected

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    assert roundtable["title"] == ordinary["title"] == "未命名会话"
    await check_title("未命名会话")
    await send(client, project, session, "![截图](.workstep/uploads/screen.png)", "image")
    await check_title("未命名会话")
    text = "核对移动端的权限规则" * 5
    await send(client, project, session, f"{text}。另一个问题。", "text")
    expected = text[:40] + "…"
    await check_title(expected)

    # Older roundtables have user history but never saved an automatic title.
    await main.project_manager.run_db(project.id, lambda _: ChatSession.update(title="").where(
        ChatSession.id == session,
    ).execute())
    await check_title(expected)
    await send(client, project, session, "再看看后续。", "later")
    await check_title(expected)

    renamed = successful(await client.patch(f"{CHAT}/{session}", json={**params, "title": "我的会话"}))
    assert renamed["title"] == "我的会话"
    await send(client, project, session, "补一条消息。", "renamed")
    await check_title("我的会话")


async def wait_for_round(client, project, session, status, *, round_id=None):
    async with asyncio.timeout(3):
        while True:
            state = await snapshot(client, project, session)
            if any(item["status"] == status and (round_id is None or item["id"] == round_id)
                   for item in state["rounds"]):
                return state
            await asyncio.sleep(0.01)


@pytest.mark.anyio
@pytest.mark.parametrize("slow_stage", ["host", "member"])
async def test_roundtable_lets_engine_finish_past_old_deadlines(roundtable_api, monkeypatch, slow_stage):
    import main
    from engines.tau import TauRoundtableBudget

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    # Use a short version of the former call and round time limits.
    monkeypatch.setattr(TauRoundtableBudget, "WALL_SECONDS", 0.02, raising=False)

    async def model(_project, _session, _member, instruction, _materials, _budget, stage):
        if stage == slow_stage:
            await asyncio.sleep(0.65)
        if stage == "host":
            return {"action": "discuss", "topic": "构建验证", "content": "请开发完成构建。",
                    "assignments": [{"name": "开发", "role": "工程", "task": "完成构建"}]}
        return {"content": "构建完成。"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    sent = await send(client, project, session, "构建项目", "long-execution")
    round_id = sent["round_id"]
    async with asyncio.timeout(3):
        while True:
            state = await snapshot(client, project, session)
            turn = next(item for item in state["rounds"] if item["id"] == round_id)
            if turn["status"] not in {"queued", "running"}:
                break
            await asyncio.sleep(0.01)

    assert turn["status"] == "succeeded", turn
    assert any(message["content"] == "构建完成。" for message in state["messages"])


@pytest.mark.anyio
async def test_board_goal_survives_synthesis_and_can_be_revised(roundtable_api, monkeypatch):
    import main

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")

    async def model(_project, _session, _member, instruction, _materials, _budget, stage):
        if stage == "host":
            if instruction == "Also support iOS":
                return {**direct_answer(instruction, "Goal updated."), "board_goal": "Ship Android and iOS"}
            return {"action": "discuss", "topic": "Mobile", "content": "Build Android.",
                    "board_goal": "Ship Android", "assignments": [
                        {"name": "Developer", "role": "Engineering", "task": "Produce a build"}]}
        if stage == "member":
            return {"content": "Android build is ready.", "follow_ups": [
                {"target_agent_id": "host", "task": "Verify delivery", "summarize": True}]}
        return {"content": "Android build verified.", "goal_complete": True}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    start = await send(client, project, session, "Build the app", "start")
    state = await wait_for_round(client, project, session, "succeeded", round_id=start["round_id"])
    assert state["topic"]["goal"] == "Ship Android"
    assert state["topic"]["goal_complete"]
    assert state["topic"]["progress_summary"] == "Android build verified."
    revision = await send(client, project, session, "Also support iOS", "revise")
    state = await wait_for_round(client, project, session, "succeeded", round_id=revision["round_id"])
    assert state["topic"]["goal"] == "Ship Android and iOS"
    assert not state["topic"]["goal_complete"]


@pytest.mark.anyio
async def test_board_recovers_coordinator_goal_from_legacy_topic(roundtable_api):
    import main
    from agent_assistants import roundtable_store as store

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    request = "再加一个架构师"
    goal = "交付可安装的 iOS 和 Android 客户端。"

    def seed(row, state):
        store.add_message(row, "user", request)
        state["topic_id"] = "mobile"
        state["topics"]["mobile"] = {
            "id": "mobile", "title": "移动客户端", "goal": request, "round_goal": "看板更新了吗？",
            "board": f"总目标：{goal}\n当前阶段：双端验收。", "entries": [],
        }

    await main.project_manager.run_db(project.id, lambda _: store.update(project.id, session, seed))
    state = await snapshot(client, project, session)
    assert state["topic"]["goal"] == goal


@pytest.mark.anyio
async def test_long_member_report_is_saved_in_full(roundtable_api, monkeypatch):
    import main

    client, project, _other = roundtable_api
    session = await create(client, project, kind="roundtable")
    report = "## 总体方案\n" + "架构设计说明。" * 600 + "\n## 验收结论"

    async def model(_project, _session, _member, _instruction, _materials, _budget, stage):
        if stage == "host":
            return {"action": "discuss", "topic": "客户端架构", "content": "请给出方案。",
                    "assignments": [{"name": "客户端架构师", "role": "架构", "task": "提交总体方案"}]}
        assert stage == "member"
        return {"content": report, "summary": "已提交总体方案。"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    await send(client, project, session, "设计客户端架构", "long-report")
    state = await wait_for_round(client, project, session, "succeeded")
    assert any(message["content"] == report for message in state["messages"])


@pytest.mark.anyio
async def test_coordinator_looks_up_tested_models_and_pins_new_member_choice(roundtable_api, monkeypatch):
    import main
    from services import roundtable_model_options

    client, project, _other = roundtable_api
    session = await create(client, project, kind="roundtable")
    choice = {"engine": "codex", "model": "tested-model", "provider_id": "provider-a",
              "label": "Tested model", "description": "优先用于跨模块调试", "verified_at": "now"}
    monkeypatch.setattr(roundtable_model_options, "list_options", lambda _project: [choice])
    stages = []

    async def model(_project, _session, member, _instruction, materials, _budget, stage):
        stages.append(stage)
        if stage == "host" and "member_model_options" not in materials:
            return {"lookup_models": True}
        if stage == "host":
            assert materials["member_model_options"][0]["description"] == "优先用于跨模块调试"
            assert "selection_note" not in materials["member_model_options"][0]
            return {"action": "discuss", "content": "请研发处理。", "topic": "实现",
                    "assignments": [{"name": "研发", "role": "engineering", "task": "完成实现",
                                     "engine": "codex", "model": "tested-model", "provider_id": "provider-a"}]}
        if stage == "member":
            assert (member["engine"], member["model"], member["provider_id"]) == (
                "codex", "tested-model", "provider-a")
            return {"content": "已完成实现。"}
        return {"content": "研发已完成。"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    await send(client, project, session, "完成实现", "tested-choice")
    state = await wait_for_round(client, project, session, "succeeded")
    assert stages == ["host", "host", "member"]
    assert not state["resume_from_round_id"]
    worker = next(item for item in state["members"] if item["name"] == "研发")
    assert (worker["engine"], worker["model"], worker["provider_id"]) == (
        "codex", "tested-model", "provider-a")

    invalid = await create(client, project, kind="roundtable")
    async def invented(_project, _session, _member, _instruction, _materials, _budget, stage):
        assert stage == "host"
        return {"action": "discuss", "content": "分工。", "topic": "错误模型",
                "assignments": [{"name": "研发", "role": "engineering", "task": "完成实现",
                                 "engine": "codex", "model": "invented", "provider_id": "provider-a"}]}
    monkeypatch.setattr(main.roundtable_module, "_model_turn", invented)
    await send(client, project, invalid, "完成实现", "invalid-choice")
    rejected = await wait_for_round(client, project, invalid, "partial")
    assert len(rejected["members"]) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("field,next_value", [("model", "next-model"), ("fast_model", "next-fast-model")])
async def test_model_change_during_active_round_applies_after_current_reply(roundtable_api, monkeypatch, field, next_value):
    import main
    from agent_assistants import roundtable_store as store

    client, project, _other = roundtable_api
    session = await create(client, project, kind="roundtable")
    original = (await snapshot(client, project, session))["members"][0]
    await main.project_manager.run_db(project.id, lambda _: store.update(project.id, session, lambda _session, state:
        state["members"]["host"].update(_native_id="old-native", _native_topic="stale", _native_calls=1)))
    started, release = asyncio.Event(), asyncio.Event()
    observed = []

    async def model(_project, _session, member, instruction, _materials, _budget, stage):
        assert stage == "host"
        observed.append((instruction, member[field], member.get("_native_id")))
        if instruction == "first":
            started.set()
            await release.wait()
        return direct_answer(instruction, f"Completed {instruction}")

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    await send(client, project, session, "first", "model-change-first")
    await asyncio.wait_for(started.wait(), timeout=2)
    try:
        changed = successful(await client.patch(f"{route(session)}/members/host", json={
            "project_id": project.id, "version": original["version"], field: next_value,
        }))
        assert changed["members"][0][field] == next_value
        assert changed["active_round_id"] is not None
    finally:
        release.set()
    first = await wait_for_round(client, project, session, "succeeded")
    assert any(message["content"] == "Completed first" for message in first["messages"])
    assert not first["paused"]
    saved = await main.project_manager.run_db(project.id, lambda _: store.load(project.id, session)[2]["members"]["host"])
    assert "_native_id" not in saved
    await send(client, project, session, "second", "model-change-second")
    async with asyncio.timeout(3):
        while True:
            second = await snapshot(client, project, session)
            if (any(message["content"] == "Completed second" for message in second["messages"])
                    and second["rounds"][-1]["status"] == "succeeded"):
                break
            await asyncio.sleep(0.01)
    assert observed == [("first", original[field], "old-native"), ("second", next_value, None)]


@pytest.mark.anyio
@pytest.mark.parametrize("recipient", ["host", "worker"])
@pytest.mark.parametrize("endpoint", ["engine", "provider_id"])
async def test_roundtable_endpoint_switch_uses_shared_history_handoff(roundtable_api, monkeypatch, recipient, endpoint):
    import main
    from pathlib import Path
    from agent_assistants import roundtable_model, roundtable_store as store

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")

    def seed(_):
        def edit(row, state):
            state["members"]["worker"] = store.member("worker", "Developer", "engineering", engine="tau")
            state["members"]["other"] = store.member("other", "Other", "testing", engine="tau")
            store.add_message(row, "user", "Build permissions", target_agent_id=recipient)
            store.add_message(row, "assistant", "Changed permissions.py and passed focused checks.", actor=state["members"][recipient])
            store.add_message(row, "assistant", "Unrelated member context", actor=state["members"]["other"])
        store.update(project.id, session, edit)
    await main.project_manager.run_db(project.id, seed)
    monkeypatch.setattr(roundtable_model, "validate_roundtable_engine", lambda _: None)
    monkeypatch.setattr("agent_assistants.roundtable.validate_provider_override", lambda *_: None)
    monkeypatch.setattr("agent_assistants.base.validate_provider_override", lambda *_: None)
    async def resolve_provider(_engine, turn):
        return turn.get("provider_id") or "", None
    monkeypatch.setattr(main.roundtable_module._runtime, "_resolve_turn_provider", resolve_provider)
    prompts = []

    async def invoke(engine, model, cwd, prompt, native_id, on_event, **kwargs):
        prompts.append(kwargs["system_prompt"])
        return json.dumps(direct_answer("Continue work", "Continued work")), [], None

    monkeypatch.setattr(roundtable_model, "invoke_engine", invoke)
    initial = await snapshot(client, project, session)
    member = next(item for item in initial["members"] if item["id"] == recipient)
    successful(await client.patch(f"{route(session)}/members/{recipient}", json={
        "project_id": project.id, "version": member["version"], endpoint: "codex" if endpoint == "engine" else "next-provider",
    }))
    successful(await client.post(f"{route(session)}/messages", json={
        "project_id": project.id, "content": "Continue work", "target_agent_id": None if recipient == "host" else recipient,
    }, headers={"Idempotency-Key": "continue"}))
    await wait_for_round(client, project, session, "succeeded")
    assert "<workstep_context_handoff>" in prompts[0]
    if recipient == "worker":
        assert "Handoff log:" in prompts[0]
    records = await asyncio.to_thread(lambda: [json.loads(line) for line in next(
        Path(project.workstep_dir).glob(f"event_logs/roundtable-{session}-{recipient}/handoffs.jsonl")
    ).read_text().splitlines()])
    assert records[0]["mode"] == "smart"
    assert any(item.get("content") == "Changed permissions.py and passed focused checks." for item in records)
    if recipient != "host":
        assert not any(item.get("content") == "Unrelated member context" for item in records)
    assert any(item["type"] == "handoff_consumed" for item in records)


@pytest.mark.anyio
async def test_roundtable_handoff_waits_for_old_reply_retries_and_keeps_health_responsive(roundtable_api, monkeypatch):
    import main
    from agent_assistants import roundtable_context_handoff as handoff
    from agent_assistants import roundtable_model
    from pathlib import Path

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    original_engine = (await snapshot(client, project, session))["members"][0]["engine"]
    started, finish = asyncio.Event(), asyncio.Event()
    entered, release = threading.Event(), threading.Event()
    captured = []
    calls = 0
    append = handoff.append_handoff_log

    def slow_append(*args, **kwargs):
        entered.set()
        release.wait(timeout=3)
        return append(*args, **kwargs)

    async def model(_project, _session, member, instruction, materials, budget, stage):
        nonlocal calls
        if instruction == "First":
            started.set()
            await finish.wait()
            assert member["engine"] == original_engine
            return direct_answer(instruction, "Finished the old endpoint work")
        packet = member.get("_context_handoff")
        assert packet and "Finished the old endpoint work" in packet["prompt"]
        captured.append(packet["id"])
        calls += 1
        if calls == 1:
            raise RuntimeError("temporary transport failure")
        return direct_answer(instruction, "Continued")

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    monkeypatch.setattr(roundtable_model, "validate_roundtable_engine", lambda _: None)
    await send(client, project, session, "First", "first")
    await asyncio.wait_for(started.wait(), 2)
    try:
        successful(await client.patch(f"{route(session)}/members/host", json={
            "project_id": project.id, "version": 0, "engine": "codex",
        }))
        assert not list(Path(project.workstep_dir).glob("event_logs/roundtable-*/handoffs.jsonl"))
    finally:
        finish.set()
    await wait_for_round(client, project, session, "succeeded")
    monkeypatch.setattr(handoff, "append_handoff_log", slow_append)
    try:
        await send(client, project, session, "Continue", "next")
        assert await asyncio.to_thread(entered.wait, 1)
        assert (await asyncio.wait_for(client.get("/api/health"), .25)).status_code == 200
    finally:
        release.set()
    await wait_for_round(client, project, session, "failed")
    await send(client, project, session, "Try again", "retry")
    async with asyncio.timeout(3):
        while True:
            state = await snapshot(client, project, session)
            if any(item["content"] == "Continued" for item in state["messages"]):
                break
            await asyncio.sleep(.01)
    assert len(captured) == 2 and captured[0] == captured[1]
    rows = await asyncio.to_thread(lambda: [json.loads(line) for line in next(
        Path(project.workstep_dir).glob("event_logs/roundtable-*/handoffs.jsonl")
    ).read_text().splitlines()])
    assert [row["type"] for row in rows].count("handoff_start") == 1
    assert [row["type"] for row in rows].count("handoff_consumed") == 1


@pytest.mark.anyio
async def test_member_model_change_does_not_stop_running_reply(roundtable_api, monkeypatch):
    import main

    client, project, _other = roundtable_api
    session = await create(client, project, kind="roundtable")
    started, release = asyncio.Event(), asyncio.Event()
    observed = []

    async def model(_project, _session, member, instruction, _materials, _budget, stage):
        if stage == "host":
            return {"action": "discuss", "content": "请开发处理。", "topic": "开发", "assignments": [
                {"name": "开发", "role": "engineering", "task": "准备工作"},
            ]}
        if stage == "summary":
            return {"content": "准备完成。"}
        observed.append((instruction, member["model"]))
        if instruction == "first":
            started.set()
            await release.wait()
        return {"content": f"Completed {instruction}"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    await send(client, project, session, "准备", "member-model-prepare")
    initial = await wait_for_round(client, project, session, "succeeded")
    worker = next(item for item in initial["members"] if item["name"] == "开发")

    async def direct(content, key):
        return successful(await client.post(f"{route(session)}/messages", json={
            "project_id": project.id, "target_agent_id": worker["id"], "content": content,
        }, headers={"Idempotency-Key": key}))

    first = await direct("first", "member-model-first")
    await asyncio.wait_for(started.wait(), timeout=2)
    try:
        changed = successful(await client.patch(f"{route(session)}/members/{worker['id']}", json={
            "project_id": project.id, "version": worker["version"], "model": "next-model",
        }))
        assert changed["active_round_id"] == first["round_id"]
    finally:
        release.set()
    async with asyncio.timeout(3):
        while True:
            state = await snapshot(client, project, session)
            if any(round_["id"] == first["round_id"] and round_["status"] == "succeeded" for round_ in state["rounds"]):
                break
            await asyncio.sleep(0.01)
    assert not state["paused"]
    assert any(message["content"] == "Completed first" for message in state["messages"])

    second = await direct("second", "member-model-second")
    async with asyncio.timeout(3):
        while True:
            state = await snapshot(client, project, session)
            if any(round_["id"] == second["round_id"] and round_["status"] == "succeeded" for round_ in state["rounds"]):
                break
            await asyncio.sleep(0.01)
    assert observed == [("准备工作", worker["model"]), ("first", worker["model"]), ("second", "next-model")]


@pytest.mark.anyio
@pytest.mark.parametrize("saved", [False, True])
async def test_resume_coordinator_intervention_at_decision_boundary(roundtable_api, monkeypatch, saved):
    import main

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    module = main.roundtable_module
    member_started = asyncio.Event()
    release_member = asyncio.Event()
    paused_at_decision = asyncio.Event()
    calls = []

    async def model(_project, _session, _member, instruction, _materials, _budget, stage):
        if stage == "host":
            return {"action": "discuss", "content": "Start the check.", "topic": "Check", "assignments": [
                {"name": "Engineer", "role": "engineering", "task": "Run the check"}
            ]}
        if stage == "intervention":
            calls.append(instruction)
            return {"action": "answer", "content": "The check is underway."}
        if stage == "member":
            member_started.set()
            await release_member.wait()
        return {"content": "Check complete."}

    intervention = module._intervention

    async def interrupt_at_boundary(*args):
        if paused_at_decision.is_set():
            return await intervention(*args)
        if saved:
            await intervention(*args)
        paused_at_decision.set()
        await asyncio.Future()

    monkeypatch.setattr(module, "_model_turn", model)
    monkeypatch.setattr(module, "_intervention", interrupt_at_boundary)
    await send(client, project, session, "Start the check", "start")
    await asyncio.wait_for(member_started.wait(), 3)
    base = route(session)
    body = {"project_id": project.id}
    side = successful(await client.post(f"{base}/messages", json={
        **body, "content": "How is the check going?", "immediate": True,
    }, headers={"Idempotency-Key": "status"}))
    await asyncio.wait_for(paused_at_decision.wait(), 3)
    successful(await client.post(f"{base}/stop", json=body))
    release_member.set()
    successful(await client.post(f"{base}/resume", json=body))
    async with asyncio.timeout(3):
        while True:
            state = await snapshot(client, project, session)
            if any(r["id"] == side["round_id"] and r["status"] == "succeeded" for r in state["rounds"]):
                break
            await asyncio.sleep(0.01)
    assert calls == ["How is the check going?"]
    assert sum(m["content"] == "The check is underway." for m in state["messages"]) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("reuse_completed", [False, True])
async def test_resume_side_with_cancelled_prerequisite_requests_new_dispatch(roundtable_api, monkeypatch, reuse_completed):
    import main
    from agent_assistants import roundtable_store as store
    from models import RoundtableRound

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    calls = []

    async def model(_project, _session, _member, instruction, materials, _budget, stage):
        calls.append(stage)
        if stage == "host":
            return direct_answer(instruction, "Received.")
        if stage == "intervention":
            assert materials["dependencies"][0]["content"] == "iOS ready"
            assert materials["cancelled"] == ["Android"]
            assert materials["unfinished_assignments"][0]["name"] == "Verify"
            return {"action": "adjust", "content": "Verify the available build.",
                    "assignments": [{"name": "Verifier", "role": "QA", "task": "Check available build",
                                     "depends_on": ["iOS"] if reuse_completed else []}]}
        assert [reply["content"] for reply in materials["dependencies"]] == (["iOS ready"] if reuse_completed else [])
        return {"content": "Verified available build."}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    sent = await send(client, project, session, "Check the build", "start")
    rid = sent["round_id"]
    await wait_for_round(client, project, session, "succeeded", round_id=rid)

    def seed(_row, state):
        state.setdefault("side_rounds", {})[rid] = {"status": "partial", "assignments": [
            {"name": "iOS", "agent_id": "ios", "task": "Build iOS", "depends_on": [],
             "reply": {"name": "iOS", "content": "iOS ready", "source_ids": []}},
            {"name": "Android", "agent_id": "a", "task": "Build", "cancelled": True, "depends_on": [], "reply": None},
            {"name": "Verify", "agent_id": "b", "task": "Verify", "depends_on": ["Android"], "reply": None},
        ]}
        RoundtableRound.update(status="partial").where(RoundtableRound.id == rid).execute()
    await main.project_manager.run_db(project.id, lambda _: store.update(project.id, session, seed))
    successful(await client.post(f"{route(session)}/resume", json={"project_id": project.id, "from_round_id": rid}))
    state = await wait_for_round(client, project, session, "succeeded", round_id=rid)
    assert calls == ["host", "intervention", "member"]
    assert any(m["content"] == "Verified available build." for m in state["messages"])


@pytest.mark.anyio
async def test_immediate_roundtable_delivery_and_coordinator_cancellation(roundtable_api, monkeypatch):
    import main

    client, project, _other = roundtable_api
    session = await create(client, project, kind="roundtable")
    module = main.roundtable_module
    running = {name: asyncio.Event() for name in ("A", "B")}
    cancelled = {name: asyncio.Event() for name in ("A", "B")}
    release_a = asyncio.Event()
    idle_started = asyncio.Event()
    insert_delivered = asyncio.Event()
    coordinator_started = asyncio.Event()

    async def model(_project, _session, member, instruction, materials, _budget, stage):
        if stage == "host":
            return {"action": "discuss", "content": "Review the project.", "topic": "Project", "assignments": [
                {"name": name, "role": "engineering", "task": f"Inspect {name}"} for name in ("A", "B", "C")
            ]}
        if stage == "intervention":
            target = next(item["id"] for item in materials["active_assignments"] if item["name"] == "B")
            active = module._inflight[(project.id, session)][member["id"]]
            active.live_enabled = True
            coordinator_started.set()
            message_id, content = await active.live_queue.get()
            assert content == "Keep A working on the keyboard check"
            await module._live_delivery((project.id, session), active, message_id, "delivered")
            return {"action": "adjust", "content": "Reassign B and keep A running.", "cancel_assignments": [target],
                    "assignments": [{"name": "B", "role": "engineering", "task": "Verify the login flow"}]}
        if stage == "summary":
            assert instruction == "Summarize the current roundtable outcomes."
            assert materials["summary_requests"] == ["Summarize the adjusted work. B was unfinished when I asked."]
            assert "B" not in materials["missing"]
            assert {"name": "B", "task": "Inspect B"} in materials["cancelled"]
            assert any(item["content"] == "B verified login." for item in materials["dependencies"])
            return {"content": "Summarized the work."}
        name = member["name"]
        if instruction == "Inspect C":
            return {"content": "C has finished its first assignment."}
        if name == "C":
            idle_started.set()
            return {"content": "C delivered the new request."}
        if instruction == "Verify the login flow":
            return {"content": "B verified login."}
        active = module._inflight[(project.id, session)][member["id"]]
        active.live_enabled = True
        running[name].set()
        try:
            if name == "A":
                message_id, content = await active.live_queue.get()
                assert content == "Also verify keyboard access"
                await module._live_delivery((project.id, session), active, message_id, "delivered")
                insert_delivered.set()
                await release_a.wait()
                return {"content": "A finished and verified keyboard access.", "follow_ups": [
                    {"target_agent_id": "host", "task": "Summarize the adjusted work. B was unfinished when I asked.", "summarize": True},
                ]}
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled[name].set()
            raise

    monkeypatch.setattr(module, "_model_turn", model)
    await send(client, project, session, "Start", "immediate-original")
    await asyncio.wait_for(asyncio.gather(*(event.wait() for event in running.values())), 3)
    state = await snapshot(client, project, session)
    members = {member["name"]: member["id"] for member in state["members"]}

    async def deliver(content, key, name=None):
        return successful(await client.post(f"{route(session)}/messages", json={
            "project_id": project.id, "target_agent_id": members[name] if name else None,
            "content": content, "immediate": True,
        }, headers={"Idempotency-Key": key}))

    await deliver("Also verify keyboard access", "immediate-insert", "A")
    await asyncio.wait_for(insert_delivered.wait(), 3)
    await deliver("Check the search menu", "immediate-idle", "C")
    await asyncio.wait_for(idle_started.wait(), 3)
    await deliver("Stop B and reassign B to verify login. Keep A running.", "immediate-coordinator")
    await asyncio.wait_for(coordinator_started.wait(), 3)
    await deliver("Keep A working on the keyboard check", "immediate-coordinator-insert")
    await asyncio.wait_for(cancelled["B"].wait(), 3)
    assert not cancelled["A"].is_set()
    async with asyncio.timeout(3):
        while True:
            state = await snapshot(client, project, session)
            content = {message["content"] for message in state["messages"]}
            if "B verified login." in content and not any(
                message.get("agent_id") == members["B"] for message in state["active_messages"]
            ):
                break
            await asyncio.sleep(0.01)
    assert any(message.get("agent_id") == members["A"] for message in state["active_messages"])
    assert [(item["task"], item.get("cancelled", False)) for item in state["topic"]["assignments"]
            if item["agent_id"] == members["B"]] == [("Inspect B", True), ("Verify the login flow", False)]
    assert next(item for item in state["topic"]["assignments"] if item["task"] == "Inspect B")["resolved_by_reassignment"]
    stopped_b = next(m for m in state["messages"] if m.get("agent_id") == members["B"] and m["status"] == "stopped")
    replacement = next(m for m in state["messages"] if m["id"] == stopped_b["replacement_message_id"])
    assert any(item["task"] == "Verify the login flow" for item in replacement["assignments"])
    # A pre-link message from an existing session uses its recorded replacement.
    from agent_assistants import roundtable_store as store
    from agent_assistants.roundtable_references import restore_legacy_relations
    legacy = dict(stopped_b)
    legacy.pop("replacement_message_id")

    def restore(_project):
        _, _, saved = store.load(project.id, session)
        restore_legacy_relations(session, [legacy], saved)

    await module._projects.run_db(project.id, restore)
    assert legacy["replacement_message_id"] == replacement["id"]

    assert any(item["task"] == "Inspect B" for message in state["messages"] for item in message.get("assignments", []))
    release_a.set()
    async with asyncio.timeout(3):
        while True:
            state = await snapshot(client, project, session)
            if any(message["content"] == "Summarized the work." for message in state["messages"]):
                break
            await asyncio.sleep(0.01)
    assert sum(message["content"] == "Also verify keyboard access" for message in state["messages"]) == 1
    assert sum(message["content"] == "Keep A working on the keyboard check" for message in state["messages"]) == 1


@pytest.mark.anyio
async def test_coordinator_creates_and_runs_new_member_from_settings_tested_catalog(roundtable_api, monkeypatch):
    import main
    from pathlib import Path
    from types import SimpleNamespace
    from services import roundtable_model_options as catalog

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    monkeypatch.setattr(catalog, "get_available_engines", lambda: [{"id": "codex", "installed": True, "configured": True}])
    monkeypatch.setattr(catalog, "create_engine", lambda _: SimpleNamespace(
        permission_modes=lambda: ["read-only", "workspace-write"], resolve_provider_catalog=lambda **_: None))
    monkeypatch.setattr(catalog, "config_store", SimpleNamespace(
        is_engine_verified=lambda _: True, is_engine_enabled=lambda _: True, get_providers=lambda: [],
        get_engine_models=lambda _: {"models": [{"id": "architect-model", "description": "Client architecture and coding"}]},
        get_model_pricing=lambda: {"notes": [{"provider_id": None, "engine_id": "codex",
            "model": "architect-model", "selection_note": "跨平台架构设计"}]}))
    worker = successful(await client.post(f"{route(session)}/members", json={"project_id": project.id, "name": "Developer"}))["members"][-1]
    successful(await client.post(f"{route(session)}/members", json={"project_id": project.id, "name": "QA"}))
    started, release, architect_ran = asyncio.Event(), asyncio.Event(), asyncio.Event()
    lookups = []

    async def model(_project, _session, member, instruction, materials, budget, stage):
        if member["name"] == "Developer":
            started.set()
            await release.wait()
            return {"content": "Development complete"}
        if stage == "intervention":
            if "member_model_options" not in materials:
                return {"lookup_models": True}
            lookups.extend(materials["member_model_options"])
            choice = materials["member_model_options"][0]
            return {"action": "adjust", "content": "Assigned the client architect.", "assignments": [
                {"name": "Client architect", "role": "architecture", "task": "Write the client architecture", **{
                    key: choice[key] for key in ("engine", "model", "provider_id")
                }}]}
        assert member["name"] == "Client architect" and member["model"] == "architect-model"
        await asyncio.to_thread((Path(project.path) / "architecture.md").write_text, "Client architecture delivered.")
        architect_ran.set()
        return {"content": "Created architecture.md"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    async def immediate(text, target=None):
        return successful(await client.post(f"{route(session)}/messages", json={
            "project_id": project.id, "target_agent_id": target, "content": text, "immediate": True,
        }, headers={"Idempotency-Key": text}))
    try:
        await immediate("Build the app", worker["id"])
        await asyncio.wait_for(started.wait(), 2)
        await immediate("Add a client architect")
        await asyncio.wait_for(architect_ran.wait(), 2)
        async with asyncio.timeout(3):
            while True:
                state = await snapshot(client, project, session)
                if any(message["content"] == "Created architecture.md" for message in state["messages"]):
                    break
                await asyncio.sleep(.01)
        assert any(member["name"] == "Client architect" for member in state["members"])
        assert {member["name"] for member in state["members"]} >= {"Developer", "QA", "Client architect"}
        assert len(state["members"]) == 4
        assert lookups[0]["description"] == "跨平台架构设计"
        assert "selection_note" not in lookups[0]
        assert not release.is_set()
    finally:
        release.set()


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["submit", "stop"])
async def test_roundtable_delivery_and_stop_keep_health_responsive_during_slow_sql(roundtable_api, monkeypatch, operation):
    import main

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    ready = asyncio.Event()
    async def model(*_args):
        ready.set()
        await asyncio.Future()
    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    if operation == "stop":
        await send(client, project, session, "Start", "start")
        await asyncio.wait_for(ready.wait(), 2)
        message_id = (await snapshot(client, project, session))["active_message"]["id"]
        await send(client, project, session, "Pending", "pending")
    entered, release = threading.Event(), threading.Event()
    execute = project.db.execute_sql
    def slow(sql, params=None, commit=None):
        if not entered.is_set() and sql.startswith("SELECT") and '"roundtable_rounds"' in sql:
            entered.set()
            release.wait(timeout=2)
        return execute(sql, params)
    monkeypatch.setattr(project.db, "execute_sql", slow)
    request = asyncio.create_task(client.post(f"{route(session)}/stop", json={
        "project_id": project.id, "message_id": message_id,
    }) if operation == "stop" else client.post(f"{route(session)}/messages", json={
        "project_id": project.id, "content": "Start", "immediate": True,
    }, headers={"Idempotency-Key": "start"}))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        assert (await asyncio.wait_for(client.get("/api/health"), .25)).status_code == 200
        assert not request.done()
    finally:
        release.set()
        successful(await request)


@pytest.mark.anyio
@pytest.mark.parametrize("checkpoint", ["prepare", "claim"])
async def test_immediate_message_during_coordinator_startup_joins_the_same_call(roundtable_api, monkeypatch, checkpoint):
    import main
    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    module = main.roundtable_module
    preparing, release, received = asyncio.Event(), asyncio.Event(), asyncio.Event()
    prepare = module._prepare
    stages = []

    async def delayed_prepare(*args):
        if not preparing.is_set():
            preparing.set()
            await release.wait()
        return await prepare(*args)

    async def model(_project, _session, member, instruction, materials, budget, stage):
        stages.append(stage)
        if stage != "host":
            return direct_answer("Supplement", "Acknowledged")
        active = module._inflight[(project.id, session)]["host"]
        active.live_enabled = True
        message_id, content = await active.live_queue.get()
        assert content == "Supplement"
        await module._live_delivery((project.id, session), active, message_id, "delivered")
        received.set()
        return direct_answer("Supplement", "Acknowledged")

    if checkpoint == "prepare":
        monkeypatch.setattr(module, "_prepare", delayed_prepare)
    else:
        consume = module._consume
        async def delayed_consume(*args):
            preparing.set()
            await release.wait()
            return await consume(*args)
        monkeypatch.setattr(module, "_consume", delayed_consume)
    monkeypatch.setattr(module, "_model_turn", model)
    async def immediate(text):
        return successful(await client.post(f"{route(session)}/messages", json={
            "project_id": project.id, "content": text, "immediate": True,
        }, headers={"Idempotency-Key": text}))
    try:
        await immediate("Start")
        await asyncio.wait_for(preparing.wait(), 2)
        await immediate("Supplement")
        release.set()
        await asyncio.wait_for(received.wait(), 2)
        await wait_for_round(client, project, session, "succeeded")
        assert stages == ["host"]
    finally:
        release.set()


@pytest.mark.anyio
async def test_one_stop_still_targets_the_member_after_multiple_live_messages(roundtable_api, monkeypatch):
    import main
    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    module = main.roundtable_module
    ready, received, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = []
    async def model(_project, _session, member, instruction, materials, budget, stage):
        calls.append(instruction)
        active = module._inflight[(project.id, session)][member["id"]]
        active.live_enabled = True
        ready.set()
        try:
            for content in ("Second", "Third", "Fourth"):
                message_id, incoming = await active.live_queue.get()
                assert incoming == content
                await module._live_delivery((project.id, session), active, message_id, "delivered")
            received.set()
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled.set()
            raise
    monkeypatch.setattr(module, "_model_turn", model)
    async def immediate(content):
        return successful(await client.post(f"{route(session)}/messages", json={
            "project_id": project.id, "content": content, "immediate": True,
        }, headers={"Idempotency-Key": content}))
    await immediate("First")
    await asyncio.wait_for(ready.wait(), 2)
    original_id = (await snapshot(client, project, session))["active_message"]["id"]
    for content in ("Second", "Third", "Fourth"):
        await immediate(content)
    await asyncio.wait_for(received.wait(), 2)
    successful(await client.post(f"{route(session)}/stop", json={"project_id": project.id, "message_id": original_id}))
    await asyncio.wait_for(cancelled.wait(), 2)
    assert calls == ["First"]


@pytest.mark.anyio
async def test_stop_coordinator_cancels_waiting_requests_in_one_action(roundtable_api, monkeypatch):
    import main
    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    started, cancelled = asyncio.Event(), asyncio.Event()
    calls = []

    async def model(_project, _session, member, instruction, materials, budget, stage):
        calls.append(instruction)
        started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    await send(client, project, session, "First", "first")
    await asyncio.wait_for(started.wait(), 2)
    await send(client, project, session, "Second", "second")
    await send(client, project, session, "Third", "third")
    state = await snapshot(client, project, session)
    active_id = state["active_message"]["id"]
    successful(await client.post(f"{route(session)}/stop", json={"project_id": project.id, "message_id": active_id}))
    await asyncio.wait_for(cancelled.wait(), 2)
    async with asyncio.timeout(2):
        while True:
            state = await snapshot(client, project, session)
            if all(item["status"] not in {"queued", "running"} for item in state["rounds"]):
                break
            await asyncio.sleep(.01)
    assert calls == ["First"]


@pytest.mark.anyio
@pytest.mark.parametrize("coordinator", [False, True])
async def test_stop_selected_roundtable_execution_leaves_other_member_running(roundtable_api, monkeypatch, coordinator):
    import main

    client, project, other = roundtable_api
    session = await create(client, project, kind="roundtable")
    started = {name: asyncio.Event() for name in ("A", "B", "host")}
    cancelled = {name: asyncio.Event() for name in started}
    release_a = asyncio.Event()

    async def model(_project, _session, member, instruction, _materials, _budget, stage):
        if stage == "host":
            return {"action": "discuss", "content": "Start both members.", "topic": "Parallel", "assignments": [
                {"name": name, "role": "engineering", "task": f"Run {name}"} for name in ("A", "B")
            ]}
        name = "host" if stage == "intervention" else member["name"]
        if coordinator and name == "B":
            return {"content": "B completed."}
        started[name].set()
        try:
            if name == "A":
                await release_a.wait()
                return {"content": "A completed."}
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled[name].set()
            raise

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    original = await send(client, project, session, "Start both", "stop-selected")
    await asyncio.wait_for(started["A"].wait(), 3)
    target = "host" if coordinator else "B"
    if coordinator:
        successful(await client.post(f"{route(session)}/messages", json={
            "project_id": project.id, "content": "Check status", "immediate": True,
        }, headers={"Idempotency-Key": "check-status"}))
    await asyncio.wait_for(started[target].wait(), 3)
    live = (await snapshot(client, project, session))["active_messages"]
    other_message = next(message for message in live if message["author_name"] == "A")
    selected = next(message for message in live if message["id"] != other_message["id"])
    url = f"{route(session)}/stop"
    body = {"project_id": project.id, "message_id": selected["id"]}
    assert (await client.post(url, json={**body, "project_id": other.id})).status_code in {403, 404}
    entered, release = threading.Event(), threading.Event()
    record = main.roundtable_module._record_cancelled_assignment

    def slow_cancel(*args):
        entered.set()
        release.wait(timeout=2)
        return record(*args)

    monkeypatch.setattr(main.roundtable_module, "_record_cancelled_assignment", slow_cancel)
    stopping = asyncio.create_task(client.post(url, json=body))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        assert (await asyncio.wait_for(client.get("/api/health"), timeout=0.25)).status_code == 200
        assert not stopping.done()
    finally:
        release.set()
        response = await stopping
    stopped = successful(response)
    await asyncio.wait_for(cancelled[target].wait(), 3)
    assert not stopped["paused"] and not cancelled["A"].is_set()
    assert original["round_id"] in stopped["active_round_ids"]
    assert [message["id"] for message in stopped["active_messages"]] == [other_message["id"]]
    assert next(message for message in stopped["messages"] if message["id"] == selected["id"])["status"] == "stopped"
    assert (await client.post(url, json=body)).status_code == 409
    release_a.set()
    assert any(message["content"] == "A completed." for message in (
        await wait_for_round(client, project, session, "succeeded" if coordinator else "partial")
    )["messages"])


@pytest.mark.anyio
async def test_two_immediate_requests_to_one_idle_member_share_the_current_call(roundtable_api, monkeypatch):
    import main

    client, project, _other = roundtable_api
    session = await create(client, project, kind="roundtable")
    module = main.roundtable_module
    layout = "\n    Check layout\n "
    accessibility = "  Check accessibility\n\n"
    inserted = asyncio.Event()
    work_calls = []

    async def model(_project, _session, member, instruction, _materials, _budget, stage):
        if stage == "host":
            return {"action": "discuss", "content": "Set up a member.", "topic": "Test", "assignments": [
                {"name": "Engineer", "role": "engineering", "task": "Initial"}
            ]}
        if stage == "summary" or instruction == "Initial":
            return {"content": "Ready."}
        work_calls.append(instruction)
        assert len(work_calls) == 1
        active = module._inflight[(project.id, session)][member["id"]]
        details = active.member["_message_details"]
        original_id = details["message_id"]
        details["prompt"] = instruction
        active.live_enabled = True
        message_id, content = await active.live_queue.get()
        assert {instruction, content} == {layout, accessibility}
        await module._live_delivery((project.id, session), active, message_id, "delivered")
        assert details["message_id"] == original_id and details["prompt"] == instruction
        inserted.set()
        return {"content": "Both checks are complete."}

    monkeypatch.setattr(module, "_model_turn", model)
    await send(client, project, session, "Start", "idle-start")
    state = await wait_for_round(client, project, session, "succeeded")
    member_id = next(member["id"] for member in state["members"] if member["name"] == "Engineer")

    async def deliver(instruction, key):
        return successful(await client.post(
            f"{route(session)}/messages/text", params={"project_id": project.id, "target_agent_id": member_id},
            content=instruction.encode(), headers={"Content-Type": "text/plain", "Idempotency-Key": key},
        ))

    await asyncio.gather(deliver(layout, "idle-layout"), deliver(accessibility, "idle-accessibility"))
    await asyncio.wait_for(inserted.wait(), 3)
    async with asyncio.timeout(3):
        while True:
            state = await snapshot(client, project, session)
            if not state["active_round_ids"]:
                break
            await asyncio.sleep(0.01)
    for text in (layout, accessibility):
        assert sum(item["content"] == text for item in state["messages"]) == 1
    assert all(m["content"].strip() for m in state["messages"] if m["status"] == "succeeded")
    assert not state["drafts"]


@pytest.mark.anyio
@pytest.mark.parametrize("immediate", [True, False])
async def test_direct_member_summary_survives_failed_synthesis(roundtable_api, monkeypatch, immediate):
    import main

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    attempts = []

    async def model(_project, _session, _member, instruction, materials, _budget, stage):
        if stage == "host":
            return {"action": "discuss", "topic": "Delivery", "content": "Prepare the check.", "assignments": [
                {"name": "Verifier", "role": "QA", "task": "Prepare"}
            ]}
        if instruction == "Prepare":
            return {"content": "Ready."}
        attempts.append(stage)
        if stage == "member":
            return {"content": "Verification passed.", "follow_ups": [
                {"target_agent_id": "host", "task": "Summarize verification.", "summarize": True},
            ]}
        assert stage == "summary" and materials["summary_requests"] == ["Summarize verification."]
        if attempts.count("summary") == 1:
            raise TimeoutError()
        return {"content": "Verification complete."}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    await send(client, project, session, "Prepare verification", "prepare")
    state = await wait_for_round(client, project, session, "succeeded")
    verifier = next(member["id"] for member in state["members"] if member["name"] == "Verifier")
    base = route(session)
    accepted = successful(await client.post(f"{base}/messages", json={
        "project_id": project.id, "target_agent_id": verifier, "content": "Verify", "immediate": immediate,
    }, headers={"Idempotency-Key": "verify"}))
    state = await wait_for_round(client, project, session, "partial", round_id=accepted["round_id"])
    assert state["resume_from_round_id"] == accepted["round_id"]
    successful(await client.post(f"{base}/resume", json={"project_id": project.id, "from_round_id": accepted["round_id"]}))
    async with asyncio.timeout(3):
        while (await snapshot(client, project, session))["topic"]["summary"] != "Verification complete.":
            await asyncio.sleep(0.01)
    assert attempts == ["member", "summary", "summary"]


@pytest.mark.anyio
async def test_pause_and_resume_preserves_parallel_recipient_requests(roundtable_api, monkeypatch):
    import main

    client, project, _other = roundtable_api
    session = await create(client, project, kind="roundtable")
    attempts = {name: 0 for name in ("A", "B")}
    started = {name: asyncio.Event() for name in attempts}
    resumed = {name: asyncio.Event() for name in attempts}
    release = asyncio.Event()

    async def model(_project, _session, member, instruction, _materials, _budget, stage):
        if stage == "host":
            return {"action": "discuss", "content": "Start work.", "topic": "Project", "assignments": [
                {"name": "A", "role": "engineering", "task": "Original work"},
                {"name": "B", "role": "testing", "task": "Setup"},
            ]}
        if stage == "summary" or instruction == "Setup":
            return {"content": "Ready."}
        name = member["name"]
        attempts[name] += 1
        if attempts[name] == 1:
            started[name].set()
            await asyncio.Future()
        resumed[name].set()
        await release.wait()
        return {"content": f"{name} finished."}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    await send(client, project, session, "Start", "pause-parallel-start")
    await asyncio.wait_for(started["A"].wait(), 3)
    state = await snapshot(client, project, session)
    member_id = next(member["id"] for member in state["members"] if member["name"] == "B")
    successful(await client.post(f"{route(session)}/messages", json={
        "project_id": project.id, "target_agent_id": member_id, "content": "Independent work", "immediate": True,
    }, headers={"Idempotency-Key": "pause-parallel-extra"}))
    await asyncio.wait_for(started["B"].wait(), 3)
    stopped = successful(await client.post(f"{route(session)}/stop", json={"project_id": project.id}))
    assert stopped["paused"] and not stopped["active_round_ids"]
    assert sum(item["status"] == "stopped" for item in stopped["rounds"]) == 2
    successful(await client.post(f"{route(session)}/resume", json={
        "project_id": project.id, "from_round_id": stopped["resume_from_round_id"],
    }))
    await asyncio.wait_for(asyncio.gather(*(event.wait() for event in resumed.values())), 3)
    release.set()
    async with asyncio.timeout(3):
        while True:
            state = await snapshot(client, project, session)
            if not state["active_round_ids"]:
                break
            await asyncio.sleep(0.01)
    assert {"A finished.", "B finished."} <= {item["content"] for item in state["messages"]}


@pytest.mark.anyio
async def test_member_mentions_reach_running_recipient_and_idle_coordinator(roundtable_api, monkeypatch):
    import main

    client, project, _other = roundtable_api
    session = await create(client, project, kind="roundtable")
    module = main.roundtable_module
    scope = (project.id, session)
    receiving = asyncio.Event()
    received = asyncio.Event()
    coordinator_received = asyncio.Event()
    coordinator_calls = []

    async def model(_project, _session, member, instruction, materials, _budget, stage):
        if stage == "host":
            return {"action": "discuss", "content": "Start both members.", "topic": "Example", "assignments": [
                {"name": "A", "role": "engineering", "task": "Implement"},
                {"name": "B", "role": "testing", "task": "Check requirements"},
            ]}
        if stage == "intervention":
            coordinator_calls.append(instruction)
            assert instruction == "The tests need clarification"
            assert any(item["name"] == "A" for item in materials["active_assignments"])
            coordinator_received.set()
            return {"action": "answer", "content": "Use the existing behavior as the baseline."}
        if stage == "summary":
            pytest.fail("A member conclusion without a coordinator mention must close the round")
        if instruction == "Implement":
            active = module._inflight[scope][member["id"]]
            assert active.live_enabled is None
            receiving.set()
            message_id, text = await active.live_queue.get()
            active.live_enabled = True
            assert text == "Also cover keyboard access"
            await module._live_delivery(scope, active, message_id, "delivered")
            received.set()
            await coordinator_received.wait()
            return {"content": "Implementation and keyboard access are complete."}
        assert instruction == "Check requirements"
        await receiving.wait()
        a_id = next(item["id"] for item in materials["available_members"] if item["name"] == "A")
        return {"content": "Checked the requirements.", "follow_ups": [
            {"target_agent_id": a_id, "task": "Also cover keyboard access"},
            {"target_agent_id": materials["coordinator_id"], "task": "The tests need clarification"},
        ]}

    monkeypatch.setattr(module, "_model_turn", model)
    await send(client, project, session, "Start", "member-routing")
    await asyncio.wait_for(asyncio.gather(received.wait(), coordinator_received.wait()), 3)
    await wait_for_round(client, project, session, "succeeded")
    state = await snapshot(client, project, session)
    plan = next(item for item in state["messages"] if item["content"] == "Start both members.")
    notice = next(item for item in state["messages"] if item["content"] == "Checked the requirements.")
    assert [item["task"] for item in plan["assignments"]] == ["Implement", "Check requirements"]
    assert [item["task"] for item in notice["assignments"]] == ["Also cover keyboard access", "The tests need clarification"]
    assert not {"Implement", "Check requirements", "Also cover keyboard access", "The tests need clarification"} & {
        item["content"] for item in state["messages"]
    }
    assert coordinator_calls == ["The tests need clarification"]
    answer = next(item for item in state["messages"] if item["content"] == "Implementation and keyboard access are complete.")
    assert notice["id"] in {item["message_id"] for item in answer["references"]}
    assert next(item for item in state["messages"] if item["content"] == "Use the existing behavior as the baseline.")["references"][0]["message_id"] == notice["id"]


@pytest.mark.anyio
async def test_new_coordinator_message_preempts_member_work_and_replans_immediately(roundtable_api, monkeypatch):
    import main

    client, project, _other = roundtable_api
    session = await create(client, project, kind="roundtable")
    started, cancelled = asyncio.Event(), asyncio.Event()
    calls = []

    async def model(_project, _session, member, instruction, materials, _budget, stage):
        calls.append((stage, instruction))
        if stage == "host":
            task = "Inspect current project" if instruction == "Start work" else "Create worktree, then inspect"
            if instruction == "Use a new worktree":
                assert materials["unfinished_assignments"] == [{"name": "Engineer", "task": "Inspect current project"}]
            return {"action": "discuss", "content": "I will coordinate this work.", "topic": "App", "assignments": [
                {"name": "Engineer", "role": "engineering", "task": task},
            ]}
        if stage == "summary":
            return {"content": "Work completed."}
        if instruction == "Inspect current project":
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelled.set()
                raise
        return {"content": "Worked in the new worktree."}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    original = await send(client, project, session, "Start work", "preempt-original")
    await asyncio.wait_for(started.wait(), timeout=2)
    engineer = next(item for item in (await snapshot(client, project, session))["members"] if item["name"] == "Engineer")
    waiting = successful(await client.post(f"{route(session)}/messages", json={
        "project_id": project.id, "target_agent_id": engineer["id"], "content": "Queued side request",
    }, headers={"Idempotency-Key": "preempt-waiting"}))
    steered = await send(client, project, session, "Use a new worktree", "preempt-steer")
    await asyncio.wait_for(cancelled.wait(), timeout=2)
    async with asyncio.timeout(3):
        while True:
            state = await snapshot(client, project, session)
            by_id = {round_["id"]: round_ for round_ in state["rounds"]}
            if by_id[steered["round_id"]]["status"] == "succeeded":
                break
            await asyncio.sleep(0.01)
    assert by_id[original["round_id"]]["status"] == "interrupted"
    assert not state["paused"]
    assert any(message["content"] == "Worked in the new worktree." for message in state["messages"])
    assert calls.index(("host", "Use a new worktree")) < calls.index(("member", "Create worktree, then inspect"))
    queued_call = ("member", "Queued side request")
    if queued_call in calls:
        assert calls.index(("host", "Use a new worktree")) < calls.index(queued_call)
    else:
        # The waiting round may already have started executing (status
        # running) before its member call is recorded; both states prove
        # it did not preempt the steered round.
        assert next(round_ for round_ in state["rounds"] if round_["id"] == waiting["round_id"])["status"] in {"queued", "running"}


@pytest.mark.anyio
async def test_manual_roundtable_members_can_be_created_and_only_silent_members_deleted(roundtable_api, monkeypatch):
    import main
    from agent_assistants import roundtable_store as store

    client, project, other = roundtable_api
    session = await create(client, project, kind="roundtable")
    host = (await snapshot(client, project, session))["members"][0]
    payload = {"project_id": project.id, "name": "  UI Reviewer  ", "prompt": "Review layout and accessibility.",
               "engine": host["engine"], "model": "review-model", "thinking_effort": "high"}
    added = successful(await client.post(f"{route(session)}/members", json=payload))
    member = next(item for item in added["members"] if item["role"] != "host")
    assert (member["name"], member["prompt"], member["engine"], member["model"], member["thinking_effort"]) == (
        "UI Reviewer", payload["prompt"], host["engine"], "review-model", "high")
    assert member["can_delete"] and not member["has_spoken"]
    assert (await client.post(f"{route(session)}/members", json=payload)).status_code == 400
    assert (await client.post(f"{route(session)}/members", json={**payload, "name": "  "})).status_code == 422
    assert (await client.post(f"{route(session)}/members", json={**payload, "project_id": other.id})).status_code in {403, 404}
    def record_cancelled_work(_):
        def edit(_row, state):
            state["topic_id"] = "history"
            state["topics"]["history"] = {"id": "history", "title": "Review", "entries": [], "assignments": [
                {"agent_id": member["id"], "task": "Check layout", "cancelled": True},
            ]}
        store.update(project.id, session, edit)
    await main.project_manager.run_db(project.id, record_cancelled_work)
    successful(await client.delete(f"{route(session)}/members/{member['id']}", params={"project_id": project.id}))
    after_delete = await snapshot(client, project, session)
    assert len(after_delete["members"]) == 1
    assert after_delete["topic"]["departed_member_names"] == {member["id"]: "UI Reviewer"}
    added = successful(await client.post(f"{route(session)}/members", json=payload))
    member = next(item for item in added["members"] if item["role"] != "host")

    def spoke(_):
        def edit(row, state):
            store.add_message(row, "assistant", "Reviewed the layout.", actor=state["members"][member["id"]])
            # The deletion check must include messages outside the visible history page.
            for index in range(store.MAX_MESSAGES):
                store.add_message(row, "user", f"Later message {index}")
        store.update(project.id, session, edit)
    await main.project_manager.run_db(project.id, spoke)
    state = await snapshot(client, project, session)
    spoken = next(item for item in state["members"] if item["id"] == member["id"])
    assert spoken["has_spoken"] and not spoken["can_delete"]
    assert (await client.delete(f"{route(session)}/members/{member['id']}", params={"project_id": project.id})).status_code == 409
    assert (await client.delete(f"{route(session)}/members/host", params={"project_id": project.id})).status_code == 409
    disabled = successful(await client.patch(f"{route(session)}/members/{member['id']}", json={
        "project_id": project.id, "version": member["version"], "enabled": False,
    }))
    assert next(item for item in disabled["members"] if item["id"] == member["id"])["enabled"] is False


@pytest.mark.anyio
async def test_member_role_center_prompt_roundtrips_without_truncation(roundtable_api):
    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    prompt = "Full role instructions.\n" * 300
    added = successful(await client.post(f"{route(session)}/members", json={
        "project_id": project.id, "name": "Architect", "prompt": prompt,
    }))
    member = next(item for item in added["members"] if item["name"] == "Architect")
    assert member["prompt"] == prompt
    edited = successful(await client.patch(f"{route(session)}/members/{member['id']}", json={
        "project_id": project.id, "version": member["version"], "name": "Reviewer", "prompt": prompt + "Review changes.",
    }))
    assert next(item for item in edited["members"] if item["id"] == member["id"])["prompt"] == prompt + "Review changes."


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["create", "delete", "rename"])
async def test_manual_member_management_keeps_health_responsive_during_slow_sql(roundtable_api, monkeypatch, operation):
    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    added = successful(await client.post(f"{route(session)}/members", json={"project_id": project.id, "name": "Reviewer"}))
    member = next(item for item in added["members"] if item["name"] == "Reviewer")
    entered, release = threading.Event(), threading.Event()
    execute = project.db.execute_sql

    def slow(sql, params=None, commit=None):
        if not entered.is_set() and sql.startswith("SELECT") and '"chat_sessions"' in sql:
            entered.set()
            release.wait(timeout=2)
        return execute(sql, params)

    monkeypatch.setattr(project.db, "execute_sql", slow)
    request = asyncio.create_task(client.post(f"{route(session)}/members", json={"project_id": project.id, "name": "Developer"})
        if operation == "create" else client.delete(f"{route(session)}/members/{member['id']}", params={"project_id": project.id})
        if operation == "delete" else client.patch(f"{route(session)}/members/{member['id']}", json={
            "project_id": project.id, "version": member["version"], "name": "Builder",
        }))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        assert (await asyncio.wait_for(client.get("/api/health"), .25)).status_code == 200
        assert not request.done()
    finally:
        release.set()
        successful(await request)


@pytest.mark.anyio
async def test_member_rename_preserves_identity_history_and_pending_dependencies(roundtable_api, monkeypatch):
    import main

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    started = asyncio.Event()
    calls = []

    async def model(_project, _session, member, instruction, materials, budget, stage):
        if stage == "host":
            return {"action": "discuss", "topic": "Rename", "content": "Assigning", "assignments": [
                {"name": "Developer", "role": "engineering", "task": "Implement"},
                {"name": "Tester", "role": "testing", "task": "Verify", "depends_on": ["Developer"]},
            ]}
        if stage == "summary":
            return {"content": "Complete"}
        if instruction == "Implement" and not started.is_set():
            started.set()
            await asyncio.Future()
        calls.append((member["id"], member["name"], instruction))
        return {"content": f"Finished {instruction}"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    await send(client, project, session, "Start", "start")
    await asyncio.wait_for(started.wait(), 2)
    state = await snapshot(client, project, session)
    developer = next(item for item in state["members"] if item["name"] == "Developer")
    successful(await client.post(f"{route(session)}/stop", json={"project_id": project.id}))
    for invalid, code in [(" ", 422), ("Tester", 400)]:
        assert (await client.patch(f"{route(session)}/members/{developer['id']}", json={
            "project_id": project.id, "version": developer["version"], "name": invalid,
        })).status_code == code
    renamed = successful(await client.patch(f"{route(session)}/members/{developer['id']}", json={
        "project_id": project.id, "version": developer["version"], "name": " Builder ",
    }))
    current = next(item for item in renamed["members"] if item["id"] == developer["id"])
    assert current["name"] == "Builder" and current["role"] == developer["role"]
    assert any(message.get("author_name") == "Developer" for message in renamed["messages"])
    successful(await client.post(f"{route(session)}/resume", json={"project_id": project.id}))
    async with asyncio.timeout(3):
        while True:
            state = await snapshot(client, project, session)
            if state["rounds"][-1]["status"] == "succeeded":
                break
            await asyncio.sleep(.01)
    assert calls[0] == (developer["id"], "Builder", "Implement")
    assert calls[1][2] == "Verify"


@pytest.mark.anyio
async def test_disabled_roundtable_members_are_not_addressable_or_dispatched(roundtable_api, monkeypatch):
    import main

    client, project, _other = roundtable_api
    session = await create(client, project, kind="roundtable")
    seen = []

    async def model(_project, _session, member, instruction, materials, _budget, stage):
        seen.append((stage, instruction))
        if stage == "host":
            if instruction == "Start":
                return {"action": "discuss", "content": "Assigning work.", "topic": "Project",
                        "assignments": [{"name": "Engineer", "role": "engineering", "task": "Build"}]}
            assert all(item["name"] != "Engineer" for item in materials["available_members"])
            return {"action": "discuss", "content": "Trying to assign work.", "topic": "Project",
                    "assignments": [{"name": "Engineer", "role": "engineering", "task": "Build again"}]}
        if stage == "member":
            return {"content": "Built."}
        return {"content": "Finished."}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    await send(client, project, session, "Start", "disable-start")
    state = await wait_for_round(client, project, session, "succeeded")
    host = next(item for item in state["members"] if item["role"] == "host")
    engineer = next(item for item in state["members"] if item["name"] == "Engineer")
    assert host["enabled"] and engineer["enabled"]

    disabled_host = successful(await client.patch(f"{route(session)}/members/{host['id']}", json={
        "project_id": project.id, "version": host["version"], "enabled": False,
    }))
    assert next(item for item in disabled_host["members"] if item["id"] == host["id"])["enabled"] is False
    rejected_host = await client.post(f"{route(session)}/messages", json={
        "project_id": project.id, "content": "Ask coordinator",
    }, headers={"Idempotency-Key": "disabled-host"})
    assert rejected_host.status_code == 400

    successful(await client.patch(f"{route(session)}/members/{host['id']}", json={
        "project_id": project.id, "version": host["version"] + 1, "enabled": True,
    }))
    successful(await client.patch(f"{route(session)}/members/{engineer['id']}", json={
        "project_id": project.id, "version": engineer["version"], "enabled": False,
    }))
    rejected_member = await client.post(f"{route(session)}/messages", json={
        "project_id": project.id, "target_agent_id": engineer["id"], "content": "Ask engineer",
    }, headers={"Idempotency-Key": "disabled-member"})
    assert rejected_member.status_code == 400
    rejected_draft = await client.post(f"{route(session)}/drafts", json={
        "project_id": project.id, "target_agent_id": engineer["id"], "content": "Ask engineer",
    })
    assert rejected_draft.status_code == 400
    blocked = await send(client, project, session, "More work", "disabled-assignment")
    async with asyncio.timeout(3):
        while True:
            state = await snapshot(client, project, session)
            round_ = next(item for item in state["rounds"] if item["id"] == blocked["round_id"])
            if round_["status"] not in {"queued", "running"}:
                break
            await asyncio.sleep(0.01)
    assert round_["status"] == "partial"
    assert ("member", "Build again") not in seen


@pytest.mark.anyio
@pytest.mark.parametrize("target_member", [False, True])
async def test_immediate_message_restarts_a_paused_roundtable_without_replaying_stopped_work(roundtable_api, monkeypatch, target_member):
    import main

    client, project, _other = roundtable_api
    session = await create(client, project, kind="roundtable")
    started, cancelling, cleaned_up = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = []

    async def model(_project, _session, member, instruction, _materials, _budget, stage):
        calls.append((member["id"], instruction))
        if instruction == "Start old work":
            return {"action": "discuss", "content": "Old assignment", "topic": "Example", "assignments": [
                {"name": "A", "role": "Engineering", "task": "Old work"},
            ]}
        if instruction == "Old work":
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelling.set()
                await cleaned_up.wait()
                raise
        if stage == "host":
            return {**direct_answer(instruction, "Fresh response"),
                    "defer_work": {"reason": "standalone", "user_quote": instruction}}
        return {"content": "Fresh response"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    old = await send(client, project, session, "Start old work", "old-work")
    await asyncio.wait_for(started.wait(), 2)
    stopping = successful(await client.post(f"{route(session)}/stop", json={"project_id": project.id}))
    assert stopping["paused"] and stopping["resume_from_round_id"] == old["round_id"]
    await asyncio.wait_for(cancelling.wait(), 2)
    recipient = next(item["id"] for item in stopping["members"] if item["name"] == "A") if target_member else None
    body = {"project_id": project.id, "immediate": True, "target_agent_id": recipient}
    try:
        invalid = await client.post(f"{route(session)}/messages", json={**body, "content": "   "},
                                    headers={"Idempotency-Key": "invalid"})
        assert invalid.status_code == 400 and (await snapshot(client, project, session))["paused"]
        pending = await send(client, project, session, "Legacy pending request", "legacy-pending")
        request = successful(await client.post(f"{route(session)}/messages", json={**body, "content": "New request"},
                                               headers={"Idempotency-Key": "new-request"}))
        assert not (await snapshot(client, project, session))["paused"]
    finally:
        cleaned_up.set()
    async with asyncio.timeout(3):
        while True:
            final = await snapshot(client, project, session)
            if any(item["id"] == request["round_id"] and item["status"] == "succeeded" for item in final["rounds"]):
                break
            await asyncio.sleep(.01)
    assert calls[:3] == [("host", "Start old work"), (next(item["id"] for item in stopping["members"] if item["name"] == "A"), "Old work"),
                         (recipient or "host", "New request")]
    assert [instruction for _, instruction in calls].count("Old work") == 1
    assert next(item for item in final["rounds"] if item["id"] == old["round_id"])["status"] == "stopped"
    assert pending["round_id"] != request["round_id"]


@pytest.mark.anyio
async def test_archive_dialog_deletes_idle_roundtable_and_native_files(roundtable_api):
    from agent_assistants.roundtable_store import native_directory

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    query = {"project_id": project.id}
    successful(await client.patch(f"{CHAT}/{session}/archive", json={**query, "archived": True}))
    directory = native_directory(project, session)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "fixture").write_text("test")
    result = successful(await client.post(f"{CHAT}/bulk-delete", params=query, json={"session_ids": [session]}))
    assert result == {"deleted": [session], "skipped": []}
    assert not directory.exists()
    assert (await client.get(route(session), params=query)).status_code == 404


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
            member["_message_details"]["events"].append({
                "type": "agent_thought_chunk", "data": {"content": {"text": "Partial reasoning"}},
            })
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
                return {"action": "answer", "content": stale}
        return direct_answer(instruction, "Resumed request answered")

    monkeypatch.setattr(main.roundtable_module, "_model_turn", fake_model_turn)
    await send(client, project, session, "First request", "first")
    await asyncio.wait_for(started.wait(), timeout=2)
    live = await snapshot(client, project, session)
    assert live["active_agent_id"] == "host"
    assert live["active_message"]["status"] == "running"
    assert live["active_message"]["events"][0]["delta"] == "Partial reasoning"
    draft = successful(await client.post(f"{route(session)}/drafts", json={
        "project_id": project.id, "content": "Keep this draft",
    }))
    archive_route = f"{CHAT}/{session}/archive"
    archive = {"project_id": project.id, "archived": True}
    assert not (await client.patch(archive_route, json=archive)).is_success
    assert successful(await client.post(f"{CHAT}/bulk-delete", params={"project_id": project.id},
                                        json={"session_ids": [session]})) == {"deleted": [], "skipped": [session]}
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
        [stopped_message] = [message for message in during["messages"] if message["role"] == "assistant" and message["status"] == "stopped"]
        assert stopped_message["event_detail"]["available"] is True
        page = successful(await client.get(
            f"{CHAT}/{session}/messages/{stopped_message['id']}/events", params={"project_id": project.id},
        ))
        assert page["events"][0]["delta"] == "Partial reasoning"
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
    async with asyncio.timeout(3):
        while True:
            finished = await snapshot(client, project, session)
            if any(turn["id"] == repeated[0]["round_id"] and turn["status"] == "succeeded" for turn in finished["rounds"]):
                break
            await asyncio.sleep(.01)
    assert [call[2] for call in calls] == ["First request", "First request", "Second request"]
    assert all(call[:2] == (project.id, session) and call[-1] == "host" for call in calls)
    assert finished["active_round_id"] is None
    assert not finished["paused"]
    visible = [message["content"] for message in finished["messages"]]
    assert "Resumed request answered" in visible
    assert stale not in visible


@pytest.mark.anyio
async def test_gateway_project_roundtable_respects_read_and_edit_grants(roundtable_api, monkeypatch):
    import main
    from services.gateway_client.bridge import ManagedHttpBridge
    from workstep_gateway_protocol import FrameType, ProxyFrame

    client, project, other = roundtable_api
    session = await create(client, project, kind="roundtable")
    initial = await snapshot(client, project, session)
    message_id = initial["messages"][0]["id"]
    draft = successful(await client.post(f"{route(session)}/drafts", json={"project_id": project.id, "content": "one"}))
    monkeypatch.setattr(main.gateway_client, "managed_config", object())

    async def remote_request(method, path, *, access="read", query="", body=None):
        frames = []

        async def capture(frame):
            frames.append(frame)

        request = ManagedHttpBridge(main.app, "roundtable-scope", {
            "method": method, "path": path, "query": f"project_id={project.id}{query}",
            "headers": [["content-type", "application/json"]],
            "user_id": access, "username": access.title(),
            "project_id": project.id, "access_level": access,
        }, capture, "local-device")
        request.start_task()
        if body is not None:
            await request.feed(ProxyFrame(
                stream_id="roundtable-scope", type=FrameType.http_request,
                payload={"phase": "body", "data": base64.b64encode(json.dumps(body).encode()).decode()},
            ))
        await request.feed(ProxyFrame(
            stream_id="roundtable-scope", type=FrameType.http_request, payload={"phase": "end"},
        ))
        await asyncio.wait_for(request._task, timeout=2)
        return frames[0].payload["status"]

    assert await remote_request("GET", CHAT, query="&include_roundtable=true") == 200
    assert await remote_request("GET", route(session)) == 200
    assert await remote_request("GET", f"{CHAT}/{session}") == 200
    assert await remote_request("GET", f"{CHAT}/{session}/messages/{message_id}") == 200
    body = {"project_id": project.id, "kind": "roundtable"}
    assert await remote_request("POST", CHAT, body=body) == 403
    assert await remote_request("POST", CHAT, access="edit", body=body) == 200
    assert await remote_request("POST", f"{route(session)}/reset", body=body) == 403
    assert await remote_request("POST", f"{route(session)}/reset", access="edit", body=body) == 200
    assert await remote_request("POST", f"{route(session)}/reset", access="edit",
                                body={"project_id": other.id}) == 403
    member_body = {"project_id": project.id, "name": "Manual reviewer", "prompt": "Review changes"}
    assert await remote_request("POST", f"{route(session)}/members", body=member_body) == 403
    assert await remote_request("POST", f"{route(session)}/members", access="edit", body=member_body) == 200
    from agent_assistants import roundtable_store as store
    manual = await main.project_manager.run_db(project.id, lambda _: next(
        item for item in store.load(project.id, session)[2]["members"].values() if item["name"] == "Manual reviewer"))
    member_path = f"{route(session)}/members/{manual['id']}"
    assert await remote_request("DELETE", member_path) == 403
    assert await remote_request("DELETE", member_path, access="edit") == 200
    batch = {"project_id": project.id, "target_agent_id": "host", "ids": [draft["id"]], "action": "clear"}
    path = f"{route(session)}/drafts/batch"
    assert await remote_request("POST", path, body=batch) == 403
    assert await remote_request("POST", path, access="edit", body={**batch, "project_id": other.id}) == 403
    assert await remote_request("POST", path, access="edit", body=batch) == 200
    assert await remote_request("POST", f"{route(session)}/board/topic1/handoff", access="edit",
                                body={"project_id": project.id, "workflow_id": "workflow1"}) == 403


@pytest.mark.anyio
async def test_paired_webrtc_can_create_list_and_open_roundtables(roundtable_api):
    import main
    from services.webrtc_p2p.bridge import WebRtcDataBridge
    from workstep_gateway_protocol import FrameType, ProxyFrame
    from workstep_gateway_protocol.webrtc import (
        DataChannelBinaryKind, decode_binary_frame, encode_binary_frame,
    )

    _, project, _ = roundtable_api
    outgoing = asyncio.Queue()
    bodies = []

    async def send_text(text):
        await outgoing.put(json.loads(text))

    async def send_bytes(data):
        kind, _, _, chunk = decode_binary_frame(data)
        assert kind == DataChannelBinaryKind.http_response_body
        bodies.append(chunk)

    async def verify_pair_key(key):
        return key == "roundtable-test-pair-key"

    bridge = WebRtcDataBridge(
        app=main.app, device_id="test-device", expected_ticket="test-ticket",
        candidate_info={}, send_text=send_text, send_bytes=send_bytes, verify_pair_key=verify_pair_key,
    )

    async def request(method, path, *, include_roundtable=False, body=None):
        stream = "roundtable-mobile"
        query = f"project_id={project.id}"
        if include_roundtable:
            query += "&include_roundtable=true"
        await bridge.handle_text(ProxyFrame(
            stream_id=stream, type=FrameType.http_request,
            payload={"phase": "start", "method": method, "path": path, "query": query,
                     "headers": [["content-type", "application/json"]]},
        ).model_dump_json())
        if body is not None:
            await bridge.handle_bytes(encode_binary_frame(
                DataChannelBinaryKind.http_request_body, stream, json.dumps(body).encode(), final=True,
            ))
        else:
            await bridge.handle_text(ProxyFrame(
                stream_id=stream, type=FrameType.http_request, payload={"phase": "end"},
            ).model_dump_json())
        while True:
            frame = await asyncio.wait_for(outgoing.get(), timeout=2)
            if frame["type"] != FrameType.http_response:
                continue
            payload = frame["payload"]
            if payload["phase"] == "start":
                assert payload["status"] == 200, payload
            if payload["phase"] == "end":
                result = json.loads(b"".join(bodies))
                bodies.clear()
                return result

    try:
        await bridge.handle_text(json.dumps({
            "type": "p2p.auth", "ticket": "test-ticket", "pair_key": "roundtable-test-pair-key",
        }))
        assert (await asyncio.wait_for(outgoing.get(), timeout=2))["type"] == "p2p.ready"
        created = await request("POST", CHAT, body={"project_id": project.id, "kind": "roundtable"})
        sessions = await request("GET", CHAT, include_roundtable=True)
        assert [(row["id"], row["kind"]) for row in sessions["sessions"]] == [(created["id"], "roundtable")]
        state = await request("GET", route(created["id"]))
        assert state["session_id"] == created["id"]
        assert state["messages"][0]["role"] == "assistant"
        draft = await request("POST", f"{route(created['id'])}/drafts", body={"project_id": project.id, "content": "one"})
        changed = await request("POST", f"{route(created['id'])}/drafts/batch", body={
            "project_id": project.id, "target_agent_id": "host", "ids": [draft["id"]], "action": "clear",
        })
        assert changed["updated"]
    finally:
        await bridge.close()


@asynccontextmanager
async def open_socket(app, **identity):
    to_app = asyncio.Queue()
    from_app = asyncio.Queue()
    task = asyncio.create_task(app({
        "type": "websocket", "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1", "scheme": "ws", "path": "/ws", "raw_path": b"/ws",
        "query_string": b"", "root_path": "", "client": ("127.0.0.1", 1235),
        "server": ("localhost", 80),
        "headers": [(b"host", b"localhost"), (b"origin", b"http://localhost")],
        "subprotocols": [], **identity,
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
@pytest.mark.parametrize("gateway", [False, True], ids=["local", "gateway-project"])
async def test_roundtable_socket_requires_the_selected_session(roundtable_api, monkeypatch, gateway):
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

    identity = {}
    if gateway:
        from services.gateway_client.identity import ManagedActor
        monkeypatch.setattr(main.gateway_client, "managed_config", object())
        identity["gateway_remote_actor"] = ManagedActor(
            "reader", "Reader", "device", "gateway-remote", 0, project.id, "read",
        )

    async with open_socket(main.app, **identity) as (send_socket, receive_socket):
        await publish(project.id, session)
        await send_socket({"type": "ping", "nonce": "ready"})
        assert await receive_socket() == {"type": "pong", "nonce": "ready"}

        await send_socket({
            "type": "subscribe", "project_id": project.id,
            "session_ids": [session, unrelated], "channels": ["roundtable"],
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
async def test_roundtable_switches_to_another_coordinator_engine(roundtable_api, monkeypatch):
    from types import SimpleNamespace

    from agent_assistants import roundtable_model

    client, project, _ = roundtable_api
    created = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "tau", "model": "old-model",
    }))
    session = created["id"]

    class OtherEngine:
        supports_resume = False
        capabilities = SimpleNamespace(supports_coordinator=True, supports_thinking_effort=True)

        def permission_modes(self):
            return ("ask", "danger-full-access")

        def spawn_with_retry(self, prompt, cwd, **kwargs):
            assert kwargs["session_id"] is None
            assert kwargs["thinking_effort"] == "high"
            assert "roundtable_rules" in kwargs["system_prompt"]
            assert "result_schema" in kwargs["system_prompt"]
            assert "Inspect project context read-only when needed" in kwargs["system_prompt"]
            assert "roundtable_request_budget" not in kwargs
            assert "workstep_tools" not in kwargs
            return kwargs["system_prompt"]

    monkeypatch.setattr(roundtable_model, "create_engine",
                        lambda engine_id: OtherEngine() if engine_id == "codex" else None)
    patched = successful(await client.patch(f"{route(session)}/members/host", json={
        "project_id": project.id, "engine": "codex", "version": 0,
    }))
    assert patched["members"][0]["engine"] == "codex"
    assert patched["members"][0]["model"] is None
    assert successful(await client.get(f"{CHAT}/{session}", params={"project_id": project.id}))["engine"] == "codex"
    assert (await client.patch(f"{route(session)}/members/host", json={
        "project_id": project.id, "engine": "unknown", "version": 1,
    })).status_code == 400
    options = {"fast_model": "quick", "vision_model": "vision", "thinking_effort": "high", "service_tier": "priority"}
    configured = successful(await client.patch(f"{route(session)}/members/host", json={
        "project_id": project.id, "version": 1, **options,
    }))
    assert {key: configured["members"][0][key] for key in options} == options
    calls = []

    async def fake_invoke(engine_id, model, cwd, prompt, session_id, on_event, *, spawner, **kwargs):
        assert engine_id == "codex"
        assert kwargs["permission_mode"] is None
        assert kwargs["service_tier"] == "priority"
        from engines.core.events import InternalEvent
        system = spawner(OtherEngine())
        await on_event(InternalEvent(type="prompt_input", data={"prompt": prompt, "system_prompt": system}))
        calls.append(engine_id)
        return json.dumps(direct_answer("请回复", "Received")), [
            {"type": "agent_thought_chunk", "data": {"content": {"text": "Check available evidence"}}},
            {"type": "tool_call", "data": {"tool_call_id": "read-1", "title": "Read available evidence", "kind": "read"}},
            {"type": "tool_call_update", "data": {"tool_call_id": "read-1", "status": "completed"}},
            {"type": "agent_message_chunk", "data": {"content": {"text": "private structured payload"}}},
        ], None

    monkeypatch.setattr(roundtable_model, "invoke_engine", fake_invoke)
    await send(client, project, session, "请回复", "different-engine")
    async with asyncio.timeout(5):
        while (await snapshot(client, project, session))["rounds"][0]["status"] in {"queued", "running"}:
            await asyncio.sleep(0.01)
    state = await snapshot(client, project, session)
    assert state["rounds"][0]["status"] == "succeeded"
    assert state["messages"][-1]["content"] == "Received"
    message = state["messages"][-1]
    assert message["event_detail"]["available"] is True
    assert message["event_summary"]["tool_count"] == 1
    assert message["engine"] == "codex"
    assert message["started_at"] <= message["ended_at"]
    assert "Inspect project context read-only when needed" in message["prompt"]
    assert "请回复" in message["prompt"]
    assert "events" not in message
    params = {"project_id": project.id}
    message_url = f"{CHAT}/{session}/messages/{message['id']}"
    detail = successful(await client.get(message_url, params=params))
    assert detail["event_detail"]["available"] is True
    history = successful(await client.get(f"{CHAT}/{session}", params=params))
    assert history["messages"][-1]["event_detail"]["available"] is True
    page = successful(await client.get(f"{message_url}/events", params=params))
    assert "TOOL_CALL_START" in [event["type"] for event in page["events"]]
    assert all(event["type"] != "TEXT_MESSAGE_CHUNK" for event in page["events"])
    assert page["events"][0]["delta"] == "Check available evidence"
    assert calls == ["codex"]


@pytest.mark.anyio
async def test_roundtable_applies_saved_permissions_and_keeps_coordinator_rules_in_prompt(roundtable_api, monkeypatch):
    from types import SimpleNamespace

    from agent_assistants import roundtable_model
    from engines.core.events import InternalEvent

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "codex",
    }))["id"]
    calls = []
    member_permission = None

    class CodexEngine:
        supports_resume = False
        capabilities = SimpleNamespace(supports_coordinator=True, supports_thinking_effort=False)

        def permission_modes(self):
            return ("read-only", "workspace-write")

        def spawn_with_retry(self, prompt, cwd, **kwargs):
            rules = kwargs["system_prompt"]
            role = "member" if "Complete the assigned work" in rules else "coordinator"
            calls.append((role, kwargs.get("config_overrides")))
            assert not {"request_timeout", "read_timeout"}.intersection(kwargs["config_overrides"])
            assert ("Inspect project context read-only when needed" in rules) == (role == "coordinator")
            assert kwargs["capture_prompt_input"] is True
            return kwargs["system_prompt"]

    monkeypatch.setattr(roundtable_model, "create_engine", lambda engine_id: CodexEngine() if engine_id == "codex" else None)

    async def fake_invoke(engine_id, model, cwd, prompt, session_id, on_event, *, spawner, **kwargs):
        assert engine_id == "codex"
        system = spawner(CodexEngine())
        await on_event(InternalEvent(type="prompt_input", data={"prompt": prompt, "system_prompt": system}))
        if "Complete the assigned work" in system:
            assert kwargs["permission_mode"] == member_permission
            assert "edit code" in system
            await on_event(InternalEvent(type="interaction_request", data={
                "interaction_id": "roundtable-edit", "method": "session/request_permission",
                "session_id": "native-member", "tool_call": {"title": "Edit source"},
                "options": [{"option_id": "allow", "name": "Allow", "kind": "allow_once"}],
            }))
            await on_event(InternalEvent(type="interaction_response", data={
                "interaction_id": "roundtable-edit", "response": {"option_id": "allow"},
            }))
            result = {"content": "已修改代码并完成检查。", "summary": "实现完成", "follow_ups": [
                {"target_agent_id": "host", "task": "汇总实现结果", "summarize": True},
            ]}
        elif '"mode": "host"' in system:
            assert kwargs["permission_mode"] == "workspace-write"
            result = {"action": "discuss", "topic": "实现", "content": "请开发实现。",
                      "assignments": [{"name": "开发", "role": "engineering", "task": "修改项目代码"}]}
        else:
            assert kwargs["permission_mode"] == "workspace-write"
            assert '"mode": "summary"' in system
            assert "已修改代码并完成检查。" in system
            result = {"content": "开发已完成。"}
        return json.dumps(result, ensure_ascii=False), [], None

    monkeypatch.setattr(roundtable_model, "invoke_engine", fake_invoke)
    successful(await client.patch(f"{route(session)}/members/host", json={
        "project_id": project.id, "version": 0, "permission_mode": "workspace-write",
    }))
    await send(client, project, session, "实现这个功能", "working-members")
    async with asyncio.timeout(5):
        while (await snapshot(client, project, session))["rounds"][0]["status"] in {"queued", "running"}:
            await asyncio.sleep(0.01)
    state = await snapshot(client, project, session)
    assert state["rounds"][0]["status"] == "succeeded", state["rounds"]
    assert [kind for kind, _ in calls] == ["coordinator", "member", "coordinator"]
    assert any(message["content"] == "已修改代码并完成检查。" for message in state["messages"])
    member_message = next(message for message in state["messages"] if message["content"] == "已修改代码并完成检查。")
    page = successful(await client.get(f"{CHAT}/{session}/messages/{member_message['id']}/events",
                                       params={"project_id": project.id}))
    assert {event.get("name") for event in page["events"]} >= {
        "workstep.interaction_request", "workstep.interaction_response",
    }

    _, developer = state["members"]
    member_permission = "read-only"
    changed = successful(await client.patch(f"{route(session)}/members/{developer['id']}", json={
        "project_id": project.id, "version": developer["version"], "permission_mode": member_permission,
    }))
    assert next(member for member in changed["members"] if member["id"] == developer["id"])["permission_mode"] == member_permission
    sent = successful(await client.post(f"{route(session)}/messages", json={
        "project_id": project.id, "content": "核对修改", "target_agent_id": developer["id"], "immediate": True,
    }, headers={"Idempotency-Key": "readonly-member"}))
    await wait_for_round(client, project, session, "succeeded", round_id=sent["round_id"])
    assert [kind for kind, _ in calls].count("member") == 2


@pytest.mark.anyio
async def test_model_results_drive_dependencies_evidence_and_board_handoff(roundtable_api, monkeypatch):
    import main
    from agent_assistants import roundtable_model
    from models import Task

    client, project, _other = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "tau",
    }))["id"]
    evidence = project.path / "docs" / "archive.md"
    evidence.parent.mkdir()
    evidence.write_text("已归档的对话保留消息，并可由用户恢复。", encoding="utf-8")
    calls = []

    from engines.core.events import InternalEvent
    observed_live = []
    stages = []

    class FakeTau:
        supports_resume = True

        def spawn_with_retry(self, prompt, cwd, **kwargs):
            system = kwargs["system_prompt"]
            assert ("roundtable_request_budget" in kwargs) == ("Complete the assigned work" not in system)
            assert "roundtable_rules" in system and "result_schema" in system
            return system

    async def fake_invoke(engine_id, model, cwd, prompt, session_id, on_event, *, spawner, **kwargs):
        assert engine_id == "tau"
        system = spawner(FakeTau())
        assert ("Inspect project context read-only when needed" in system) == ("Complete the assigned work" not in system)
        await on_event(InternalEvent(type="prompt_input", data={"prompt": prompt, "system_prompt": system}))
        instruction = prompt
        if "<roundtable_materials>\n" in system:
            material = system.split("<roundtable_materials>\n", 1)[1].split("</roundtable_materials>", 1)[0]
            materials = json.loads(material.split("\n\n", 1)[1])
        else:
            materials = {}
        stage = (await snapshot(client, project, session))["active_stage"]
        if stage == "member":
            assert '"lookup"' not in system
            assert "saved separately, include its path" in system
            assert "evidence" not in materials and "evidence_refs" not in materials
            for tag, key in (("roundtable_board", "assignments"), ("roundtable_board_update", "changed")):
                if f"<{tag}>\n" in system:
                    section = system.split(f"<{tag}>\n", 1)[1].split(f"</{tag}>", 1)[0]
                    assert all("task" not in assignment for assignment in json.loads(section.split("\n\n", 1)[1])[key])
        assert kwargs["permission_mode"] is None
        stages.append(stage)
        if len(calls) < 5:
            await asyncio.sleep(0.18)
        if instruction == "核对恢复规则":
            assert "<result_schema>" in system and "<result_schema>" not in prompt
            await on_event(InternalEvent(type="agent_message_chunk", data={"content": {"text": '{"content":"正在核对'}}))
            live = (await snapshot(client, project, session))["active_message"]
            assert live["content"] == "正在核对"
            assert live["author_name"] == "研发"
            assert "<member_role>\nengineering\n</member_role>" in live["prompt"]
            assert instruction in live["prompt"]
            observed_live.append(live["id"])
        calls.append(instruction)
        if instruction == "设计归档恢复":
            result = {
                "action": "discuss", "topic": "归档恢复", "content": "先核对规则，再写用例。",
                "board": "目标：归档恢复。进行中：研发核对规则，测试编写用例。",
                "assignments": [
                    {"name": "测试", "role": "qa", "task": "写恢复用例", "depends_on": ["研发"]},
                    {"name": "研发", "role": "engineering", "task": "核对恢复规则"},
                ],
            }
            native = "native-host"
        elif instruction == "核对恢复规则":
            assert "<roundtable_board>" in system and "<result_schema>" not in prompt
            assert materials["topic"]["board"] == "目标：归档恢复。进行中：研发核对规则，测试编写用例。"
            result = {"content": "恢复不丢失对话历史。报告见 docs/archive.md。",
                      "summary": "恢复保留历史，报告见 docs/archive.md", "board": "成员不能更新看板"}
            native = "native-engineering"
        elif instruction.startswith("向测试转问 "):
            assert session_id == "native-engineering"
            assert "user_goal" not in materials
            assert "<roundtable_board_update>" in system
            assert "<result_schema>" not in prompt
            assert "<roundtable_rules>" in system
            result = {"content": "请测试再核对。", "follow_up": {
                "target_agent_id": instruction.removeprefix("向测试转问 "), "task": "复核直接回复",
            }}
            native = "native-engineering"
        elif instruction == "复核直接回复":
            result = {"content": "已复核直接回复。"}
            native = "native-qa"
        elif instruction == "写恢复用例":
            assert "恢复保留历史" in json.dumps(materials["dependencies"], ensure_ascii=False)
            assert all(entry["content"] != "恢复保留历史" for entry in materials.get("entries", []))
            result = {"content": "恢复后比对完整历史。", "follow_ups": [
                {"target_agent_id": "host", "task": "汇总归档恢复方案", "summarize": True},
            ]}
            native = "native-qa"
        else:
            assert "恢复后比对完整历史" in json.dumps(materials["dependencies"], ensure_ascii=False)
            assert "docs/archive.md" in str(materials["dependencies"])
            result = {"content": "归档后可恢复，恢复后核对历史。",
                      "board": "目标：归档恢复。已核对恢复规则与历史用例。"}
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
    assert calls[:3] == ["设计归档恢复", "核对恢复规则", "写恢复用例"]
    assert stages == ["host", "member", "member", "summary"]
    assert state["active_stage"] is None
    assert state["active_message"] is None
    assert len(observed_live) == 1
    assert any(row["id"] == observed_live[0] and row["status"] == "succeeded" for row in state["messages"])
    assert len(calls) == 4
    assert sum(message["content"] == "先核对规则，再写用例。" for message in state["messages"]) == 1
    assert state["topic"]["title"] == "归档恢复"
    assert state["topic"]["board"] == "目标：归档恢复。已核对恢复规则与历史用例。"
    assert any(entry.get("agent_id") for entry in state["topic"]["entries"])
    assert len({member["id"] for member in state["members"]}) == 3
    assert [row["task"] for row in state["topic"]["assignments"]] == ["核对恢复规则", "写恢复用例"]
    assert any(message["content"] == "归档后可恢复，恢复后核对历史。" for message in state["messages"])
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
    original_reply = next(message for message in directed["messages"] if message["content"] == "请测试再核对。")
    assert sent["target_agent_id"] == dev_id
    assert original_reply["assignments"] == [{"agent_id": qa_id, "name": "测试", "task": "复核直接回复"}]
    answer = next(message for message in directed["messages"] if message["content"] == "已复核直接回复。")
    assert not answer.get("target_agent_id") and not answer.get("assignments")
    assert answer["dispatch"] == {"agent_id": dev_id, "name": "研发", "message_id": original_reply["id"], "task": "复核直接回复"}
    assert [ref["message_id"] for ref in answer["references"]] == [original_reply["id"]]
    dispatch = next(m for m in state["messages"] if m.get("assignments"))
    qa_reply = next(m for m in state["messages"] if m["content"] == "恢复后比对完整历史。")
    assert qa_reply["dispatch"]["message_id"] == dispatch["id"]
    assert qa_reply["dispatch"]["task"] == "写恢复用例"
    assert any(ref["name"] == "研发" and any(m["id"] == ref["message_id"] and m["agent_id"] == dev_id
               for m in state["messages"]) for ref in qa_reply["references"])
    assert directed["latest_message_by_member"][dev_id] == original_reply["id"]
    assert directed["latest_message_by_member"][qa_id] == answer["id"]
    from agent_assistants import roundtable_store

    with monkeypatch.context() as limited:
        limited.setattr(config_store, "get_message_history_page_size", lambda: 1)
        window = await snapshot(client, project, session)
        assert len(window["messages"]) == 1
        assert window["latest_message_by_member"] == directed["latest_message_by_member"]
    page = successful(await client.get(f"{CHAT}/{session}", params={"project_id": project.id, "limit": 3}))
    assert next(message for message in page["messages"] if message["id"] == original_reply["id"])["assignments"] == original_reply["assignments"]
    # Old sessions retain their original prompts, board feedback and host dispatch. Recover those exact links.
    from models import ChatMessage
    def strip_relations(_project):
        row = ChatMessage.get_by_id(qa_reply["id"])
        context = json.loads(row.context_json)
        context.pop("references")
        task = context.pop("dispatch")["task"]
        row.prompt = f"{row.prompt}\n<current_message>\n{task}\n</current_message>"
        row.context_json = json.dumps(context)
        row.save(only=[ChatMessage.context_json, ChatMessage.prompt])
    await main.project_manager.run_db(project.id, strip_relations)
    restored = successful(await client.get(f"{CHAT}/{session}/messages/{qa_reply['id']}", params={"project_id": project.id}))
    assert restored["dispatch"]["message_id"] == dispatch["id"]
    assert {ref["message_id"] for ref in restored["references"]} == {ref["message_id"] for ref in qa_reply["references"]}
    original = successful(await client.get(f"{CHAT}/{session}/messages/{sent['id']}", params={"project_id": project.id}))
    assert original["target_agent_id"] == dev_id

    assert not state["topic"].get("plan")
    board = state["topic"]["board"]
    board_route = f"{route(session)}/board/{state['topic']['id']}/handoff"
    query = {"project_id": project.id}
    workflow = await main.project_manager.run_db(project.id, lambda current: main.project_manager.create_workflow(
        current, "RoundtableWorkflow", {"steps": [{"key": "build", "review": {"mode": "skip"}}]},
    ))
    handoff = {**query, "workflow_id": workflow["id"], "board": board}
    assert (await client.post(board_route, json={**handoff, "board": "obsolete"})).status_code == 409
    receipt = successful(await client.post(board_route, json=handoff))
    task = await main.project_manager.run_db(
        project.id, lambda _project: Task.get_by_id(receipt["task_id"]).description,
    )
    assert task == board

    # Historical boards may still have a versioned file reference.
    from agent_assistants.roundtable_evidence import version
    def attach_legacy_source(_session, saved):
        saved["topics"][state["topic"]["id"]]["board_sources"] = [{
            "locator": "docs/archive.md", "version": version(evidence.read_text()),
        }]
    await main.project_manager.run_db(project.id, lambda _: roundtable_store.update(
        project.id, session, attach_legacy_source))
    evidence.write_text("归档后仅可查看。", encoding="utf-8")
    refused = await client.post(board_route, json=handoff)
    assert refused.status_code == 409, refused.text
    assert await main.project_manager.run_db(project.id, lambda _project: Task.select().count()) == 1


@pytest.mark.anyio
async def test_reset_on_send_is_atomic_and_idempotent(roundtable_api, monkeypatch):
    import main

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    member = (await snapshot(client, project, session))["members"][0]
    seen = []

    async def model(_project, _session, current, instruction, _materials, _budget, _stage):
        seen.append((current["version"], current.get("_native_id")))
        return direct_answer(instruction, "received")

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    endpoint = f"{route(session)}/messages"
    body = {"project_id": project.id, "content": "fresh context", "immediate": True, "reset_session": True}
    headers = {"Idempotency-Key": "reset-before-send"}
    first = successful(await client.post(endpoint, json=body, headers=headers))
    await wait_for_round(client, project, session, "succeeded")
    assert successful(await client.post(endpoint, json=body, headers=headers)) == first
    assert seen == [(member["version"] + 1, None)]
    assert (await snapshot(client, project, session))["members"][0]["version"] == member["version"] + 1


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
        return direct_answer(instruction, "Fresh member generation")

    monkeypatch.setattr(main.roundtable_module, "_model_turn", fake_model_turn)
    await send(client, project, session, "before reset", "before")
    await asyncio.wait_for(started.wait(), timeout=2)
    refused = await client.post(f"{route(session)}/messages", json={
        "project_id": project.id, "content": "reset while active", "immediate": True, "reset_session": True,
    }, headers={"Idempotency-Key": "busy-reset"})
    assert refused.status_code == 409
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


@pytest.mark.anyio
@pytest.mark.parametrize("nudge,legacy", [
    ("toolbar", True), ("？", True), ("还好", True), ("好的。", False), ("接着把剩下两项方案做完", False), ("改聊部署流程", False),
    ("这个方向和我想的一致，按刚才那个思路来。", False), ("我还没想清楚", False), ("沿着之前确定的范围往下推进", False),
])
async def test_follow_up_resumes_unfinished_assignments(roundtable_api, monkeypatch, nudge, legacy):
    import main
    from agent_assistants import roundtable_store

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    calls = []
    product_feedback = "Android 功能清单需要核实"
    decisions = []

    async def model_turn(_project, _session, member, instruction, materials, budget, stage):
        calls.append((stage, member["name"]))
        if stage == "host":
            if instruction == "规划原生应用":
                return {"action": "discuss", "content": "分工如下", "topic": "原生应用", "assignments": [
                    {"name": "产品", "role": "Product", "task": "盘点功能"},
                    {"name": "架构", "role": "Architecture", "task": "设计架构", "depends_on": ["产品"]},
                    {"name": "体验", "role": "UX", "task": "设计交互", "depends_on": ["架构"]},
                ]}
            if instruction == "只告诉我还有谁没反馈":
                return {"action": "answer", "content": "架构和体验还没反馈。",
                        "defer_work": {"reason": "status_only", "user_quote": "只告诉我还有谁没反馈"}}
            if instruction == "先别做，等我确认":
                return {"action": "answer", "content": "等你确认。",
                        "defer_work": {"reason": "hold", "user_quote": "先别做"}}
            if instruction == "列一下本轮已知的风险":
                return {"action": "answer", "content": "功能范围仍需核实。",
                        "defer_work": {"reason": "standalone", "user_quote": "列一下本轮已知的风险"}}
            if instruction == "这个方向和我想的一致，按刚才那个思路来。":
                decisions.append(materials.get("decision_correction"))
                if decisions[-1]:
                    return {"action": "resume", "content": "请架构和体验继续。"}
                return {"action": "answer", "content": "好的，就按这个方向。"}
            if instruction == "沿着之前确定的范围往下推进":
                decisions.append(materials.get("decision_correction"))
                return {"action": "answer", "content": "好的，就按这个方向。"}
            if instruction == "我还没想清楚":
                decisions.append(materials.get("decision_correction"))
                return {"action": "answer", "content": "了解。",
                        "defer_work": {"reason": "hold", "user_quote": "先停下"}}
            if instruction == "改聊部署流程":
                return {"action": "answer", "topic": "部署流程", "new_topic": True, "content": "可以讨论部署流程。",
                        "defer_work": {"reason": "change_topic", "user_quote": "改聊部署流程"}}
            if instruction == "接着把剩下两项方案做完":
                assert [row["name"] for row in materials["unfinished_assignments"]] == ["架构", "体验"]
                return {"action": "resume", "content": "请架构和体验继续。"}
            return direct_answer(instruction, "还有工作要做。")
        if stage == "summary":
            return {"content": "现有结果已汇总。"}
        if member["name"] == "产品":
            return {"content": product_feedback, "finding_kind": "unverified"}
        if member["name"] == "架构":
            if calls.count(("member", "架构")) == 1:
                raise TimeoutError()
            assert materials["dependencies"][0]["content"] == product_feedback
        if member["name"] == "体验":
            assert materials["dependencies"][-1]["name"] == "架构"
        return {"content": member["name"] + "已反馈"}

    async def run(content, key):
        accepted = await send(client, project, session, content, key)
        async with asyncio.timeout(3):
            while True:
                state = await snapshot(client, project, session)
                turn = next(t for t in state["rounds"] if t["id"] == accepted["round_id"])
                if turn["status"] not in {"queued", "running"}:
                    return state, turn
                await asyncio.sleep(0.01)

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model_turn)
    initial, first = await run("规划原生应用", "initial")
    assert first["status"] == "partial"
    assert [a.get("issue", {}).get("reason") for a in initial["topic"]["assignments"]] == [
        None, "timeout", "dependency",
    ]
    if legacy:
        def old_assignments(_session, state):
            for item in state["topics"][state["topic_id"]]["assignments"]:
                item.pop("depends_on", None)
        await main.project_manager.run_db(project.id, lambda _: roundtable_store.update(project.id, session, old_assignments))
    member_calls = [call for call in calls if call[0] == "member"]
    _, question = await run("只告诉我还有谁没反馈", "status")
    assert [call for call in calls if call[0] == "member"] == member_calls
    assert question["status"] == "succeeded"
    if nudge == "toolbar":
        state = await snapshot(client, project, session)
        assert state["resume_from_round_id"] == first["id"]
        body = {"project_id": project.id, "from_round_id": first["id"]}
        results = await asyncio.gather(*[client.post(f"{route(session)}/resume", json=body) for _ in range(2)])
        for response in results:
            successful(response)
        async with asyncio.timeout(3):
            while True:
                state = await snapshot(client, project, session)
                if len(state["rounds"]) == 3 and state["rounds"][-1]["status"] == "succeeded":
                    break
                await asyncio.sleep(0.01)
        assert not state["resume_from_round_id"]
        assert [call for call in calls if call[0] == "member"] == member_calls + [("member", "架构"), ("member", "体验")]
        assert calls[-1] == ("member", "体验")
        assert [m["content"] for m in state["messages"] if m["role"] == "user"] == ["规划原生应用", "只告诉我还有谁没反馈"]
        assert not any(a.get("issue") for a in state["topic"]["assignments"])
        replay = successful(await client.post(f"{route(session)}/resume", json=body))
        assert len(replay["rounds"]) == 3
        return
    if nudge == "我还没想清楚":
        finished, invalid = await run(nudge, "misquoted")
        assert invalid["status"] == "partial" and not finished["paused"]
        assert len(decisions) == 2
        assert not any(message["content"] == "了解。" for message in finished["messages"])
        return
    if nudge == "改聊部署流程":
        _, standalone = await run("列一下本轮已知的风险", "standalone")
        assert standalone["status"] == "succeeded"
        before = len(calls)
        held, hold = await run("先别做，等我确认", "hold")
        assert held["paused"] and hold["status"] == "succeeded"
        assert [stage for stage, _ in calls[before:]] == ["host"]
        await send(client, project, session, nudge, "change-topic")
        await send(client, project, session, nudge, "change-topic")
        await client.post(f"{route(session)}/resume", json={"project_id": project.id})
        _, changed = await run(nudge, "change-topic")
        assert changed["status"] == "succeeded"
        before = len(calls)
        await run("好的。", "acknowledge-new-topic")
        assert [stage for stage, _ in calls[before:]] == ["host"]
        return
    if nudge == "还好":
        await client.post(f"{route(session)}/stop", json={"project_id": project.id})
        queued = await send(client, project, session, nudge, "continue")
        paused = await snapshot(client, project, session)
        assert paused["paused"] and next(t for t in paused["rounds"] if t["id"] == queued["round_id"])["status"] == "queued"
        assert [call for call in calls if call[0] == "member"] == member_calls
        await client.post(f"{route(session)}/resume", json={"project_id": project.id})
    assert question["status"] == "succeeded"
    finished, resumed = await run(nudge, "continue")
    if decisions:
        assert len(decisions) == 2 and decisions[-1]
        assert not any(message["content"] == "好的，就按这个方向。" for message in finished["messages"])
    assert resumed["status"] == "succeeded"
    assert [call for call in calls if call[0] == "member"] == member_calls + [("member", "架构"), ("member", "体验")]
    if nudge == "还好":
        assert [stage for stage, _ in calls[-2:]] == ["member", "host"]
        resumed = next(turn for turn in finished["rounds"] if turn["message_id"] == first["message_id"] and turn["id"] != first["id"])
    else:
        assert calls[-1] == ("member", "体验")
    assert [item["round_id"] for item in finished["topic"]["assignments"]] == [first["id"], resumed["id"], resumed["id"]]
    assert sum(message["content"] == product_feedback for message in finished["messages"]) == 1
    before = len(calls)
    await run("？", "nothing-left")
    assert [stage for stage, _ in calls[before:]] == ["host"]

@pytest.mark.anyio
@pytest.mark.parametrize("corrects", [True, False])
@pytest.mark.parametrize("request_text,promise,quote", [
    ("规划移动端", "我来安排。", "完整功能清单"),
    ("规划移动端", "好的。", "好的"),
    ("Plan the mobile app", "OK.", "OK"),
    ("Plan the mobile app", "Yes.", "Yes"),
    ("规划移动端", "好的，我来规划。", "好的，我来规划。"),
    ("规划移动端", "好的，仍按 Android 优先、双端全功能对齐 Web 的方向规划。",
     "好的，仍按 Android 优先、双端全功能对齐 Web 的方向规划。"),
    ("Plan the mobile app", "Sure, I’ll put together a plan.", "I’ll put together a plan."),
])
async def test_fresh_topic_promise_does_not_finish_work(roundtable_api, monkeypatch, corrects, request_text, promise, quote):
    import main

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    stages = []

    async def model_turn(_project, _session, member, instruction, materials, budget, stage):
        stages.append(stage)
        if stage == "host":
            if corrects and materials.get("decision_correction"):
                return {"action": "discuss", "topic": "移动端", "content": "请产品盘点。",
                        "assignments": [{"name": "产品", "role": "Product", "task": "盘点移动端范围"}]}
            return {"action": "answer", "content": promise,
                    "answer_evidence": {"user_quote": request_text, "result_quote": quote}}
        return {"content": "首期包括消息和任务。"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model_turn)
    await send(client, project, session, request_text, "new-topic")
    state = await wait_for_round(client, project, session, "succeeded" if corrects else "partial")
    assert stages == (["host", "host", "member"] if corrects else ["host", "host"])
    assert not any(m["content"] == promise for m in state["messages"])


@pytest.mark.anyio
@pytest.mark.parametrize("failed_stage", ["host", "summary"])
async def test_continue_retries_only_missing_coordinator_stage(roundtable_api, monkeypatch, failed_stage):
    import main

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    calls = []
    request = "核对移动端功能"
    recovered = False

    async def model_turn(_project, _session, _member, instruction, materials, budget, stage):
        calls.append(stage)
        if stage == "host":
            assert instruction == request
            if stage == failed_stage and not recovered:
                return {"action": "answer", "content": "我来安排。"}
            return {"action": "discuss", "topic": "移动端", "content": "请产品盘点。",
                    "assignments": [{"name": "产品", "role": "Product", "task": "列出功能"}]}
        if stage == failed_stage and not recovered:
            raise TimeoutError()
        if stage == "summary":
            assert materials["dependencies"][0]["content"] == "消息和任务。"
        return {"content": "消息和任务。", **({"follow_ups": [
            {"target_agent_id": "host", "task": "汇总移动端功能", "summarize": True},
        ]} if stage == "member" else {})}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model_turn)
    accepted = await send(client, project, session, request, "initial")
    state = await wait_for_round(client, project, session, "partial")
    assert state["resume_from_round_id"] == accepted["round_id"]
    recovered = True
    before = len(calls)
    successful(await client.post(f"{route(session)}/resume", json={
        "project_id": project.id, "from_round_id": accepted["round_id"],
    }))
    state = await wait_for_round(client, project, session, "succeeded")
    assert calls[before:] == (["summary"] if failed_stage == "summary" else ["host", "member", "summary"])
    assert state["resume_from_round_id"] is None
    assert [m["content"] for m in state["messages"] if m["role"] == "user"] == [request]


@pytest.mark.anyio
@pytest.mark.parametrize("request_text,reply,excerpt", [
    ("首期哪个平台？", "Android。", "Android"),
    ("只需确认收到", "好的。", "好的"),
    ("首期支持 iOS 吗？", "是的。", "是的"),
    ("Does the app support iOS?", "Yes.", "Yes"),
    ("规划移动端", "我来规划。第一阶段实现 Android 消息和任务。", "第一阶段实现 Android 消息和任务"),
    ("只需确认：是否会按这个方向规划？", "好的，我来规划。", "我来规划。"),
    ("Just confirm you will prepare the plan.", "I will prepare a plan.", "I will prepare a plan."),
])
async def test_delivered_direct_answer_finishes_once(roundtable_api, monkeypatch, request_text, reply, excerpt):
    import main

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    stages = []

    async def model_turn(_project, _session, member, instruction, materials, budget, stage):
        stages.append(stage)
        return {"action": "answer", "content": reply,
                "answer_evidence": {"user_quote": request_text, "result_quote": excerpt}}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model_turn)
    await send(client, project, session, request_text, "direct")
    state = await wait_for_round(client, project, session, "succeeded")
    assert stages == ["host"] and any(m["content"] == reply for m in state["messages"])


@pytest.mark.anyio
async def test_pending_insert_applies_to_original_call_before_dispatch(roundtable_api, monkeypatch):
    import main

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    route_messages = f"{route(session)}/messages"
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def model_turn(_project, _session, member, instruction, materials, budget, stage):
        calls.append((member["id"], stage, instruction))
        if len(calls) == 1:
            started.set()
            await release.wait()
            return direct_answer("Initial question", "Original answer")
        return direct_answer("Use the revised scope", "Revised answer")

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model_turn)
    turn = await send(client, project, session, "Initial question", "initial")
    await asyncio.wait_for(started.wait(), 2)
    active_id = (await snapshot(client, project, session))["active_message"]["id"]
    payload = {"project_id": project.id, "target_agent_id": "host", "pending_for_message_id": active_id,
               "content": "Use the revised scope"}
    headers = {"Idempotency-Key": "insert"}
    try:
        stale = await client.post(route_messages, json={**payload, "pending_for_message_id": "wrong"}, headers=headers)
        assert stale.status_code == 409
        attempts = await asyncio.gather(*(client.post(route_messages, json=payload, headers=headers) for _ in range(2)))
        accepted = successful(attempts[0])
        assert successful(attempts[1]) == accepted
        pending = (await snapshot(client, project, session))["drafts"]
        assert [(item["id"], item["pending_round_id"], item["target_agent_id"]) for item in pending] == [
            (accepted["draft_id"], turn["round_id"], "host")]
    finally:
        release.set()
    done = await wait_for_round(client, project, session, "succeeded")
    assert len(calls) == 2 and calls[1][:2] == ("host", "host")
    assert payload["content"] in calls[1][2]
    assert not done["drafts"]
    assert len(done["rounds"]) == 1
    assert next(m for m in done["messages"] if m["id"] == accepted["draft_id"])["created_at"] == pending[0]["created_at"]
    assert [m["content"] for m in done["messages"]].count(payload["content"]) == 1
    assert any(m["content"] == "Revised answer" for m in done["messages"])
    assert successful(await client.post(route_messages, json=payload, headers=headers)) == accepted


@pytest.mark.anyio
@pytest.mark.parametrize("stop", [True, False], ids=["stopped", "failed"])
async def test_pending_member_insert_survives_interruption_for_manual_delivery(roundtable_api, monkeypatch, stop):
    import main

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    base = route(session)
    member_started, finish_first, processing, interrupt = (asyncio.Event() for _ in range(4))
    recipients = []
    supplement = "Check Android support"

    async def model_turn(_project, _session, member, instruction, materials, budget, stage):
        if stage == "host":
            return {"action": "discuss", "topic": "Devices", "content": "Check supported devices",
                    "assignments": [{"name": "Product", "role": "product", "task": "Check device types"}]}
        if stage == "summary":
            return {"content": "Device list summarized."}
        recipients.append(member["id"])
        if instruction == "Check device types":
            member_started.set()
            await finish_first.wait()
        elif materials.get("revision"):
            processing.set()
            await interrupt.wait()
            raise RuntimeError("simulated interrupted revision")
        return {"content": "Device list ready"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model_turn)
    await send(client, project, session, "Identify device types", "initial")
    await asyncio.wait_for(member_started.wait(), 2)
    live = await snapshot(client, project, session)
    payload = {"project_id": project.id, "pending_for_message_id": live["active_message"]["id"],
               "target_agent_id": live["active_agent_id"], "content": supplement}

    async def insert(key, **changes):
        return await client.post(f"{base}/messages", json={**payload, **changes}, headers={"Idempotency-Key": key})

    try:
        assert (await insert("wrong-member", target_agent_id="host")).status_code == 409
        discard = successful(await insert("discard"))
        successful(await client.delete(f"{base}/drafts/{discard['draft_id']}", params={"project_id": project.id}))
        assert successful(await insert("discard")) == discard
        assert not (await snapshot(client, project, session))["drafts"]
        accepted = successful(await insert("insert"))
        finish_first.set()
        await asyncio.wait_for(processing.wait(), 2)
        assert (await snapshot(client, project, session))["drafts"][0]["processing"]
        blocked = await client.delete(f"{base}/drafts/{accepted['draft_id']}", params={"project_id": project.id})
        assert blocked.status_code == 409
        assert (await insert("stale")).status_code == 409
        if stop:
            successful(await client.post(f"{base}/stop", json={"project_id": project.id}))
        interrupt.set()
        done = await wait_for_round(client, project, session, "stopped" if stop else "partial")
        assert not done["drafts"][0]["processing"]
        assert done["drafts"][0]["target_agent_id"] == live["active_agent_id"]
        send_draft = {"project_id": project.id, "draft_id": accepted["draft_id"], "target_agent_id": "host"}
        manual = successful(await client.post(f"{base}/messages", json=send_draft, headers={"Idempotency-Key": "manual"}))
        if stop:
            successful(await client.post(f"{base}/resume", json={"project_id": project.id}))
        async with asyncio.timeout(3):
            while True:
                done = await snapshot(client, project, session)
                if any(turn["id"] == manual["round_id"] and turn["status"] == "succeeded" for turn in done["rounds"]):
                    break
                await asyncio.sleep(.01)
        assert not done["drafts"]
        assert [item["content"] for item in done["messages"]].count(supplement) == 1
        assert recipients == [live["active_agent_id"]] * (4 if stop else 3)
        assert successful(await insert("insert")) == accepted
    finally:
        finish_first.set()
        interrupt.set()


@pytest.mark.anyio
async def test_pending_member_revision_keeps_supplement_in_report(roundtable_api, monkeypatch):
    import main

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    member_started, release = asyncio.Event(), asyncio.Event()
    stages = []
    supplement = "Check the actual requirement"

    async def model_turn(_project, _session, member, instruction, materials, budget, stage):
        stages.append(stage)
        if stage == "host":
            return {"action": "discuss", "topic": "Devices", "content": "Check devices",
                    "assignments": [{"name": "Product", "role": "product", "task": "Check device types"}]}
        if stage == "summary":
            assert materials["dependencies"][0]["content"] == "Revised report"
            return {"content": "Devices verified"}
        if not member_started.is_set():
            member_started.set()
            await release.wait()
            return {"content": "Initial device list"}
        assert supplement in instruction
        return {"content": "Revised report"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model_turn)
    await send(client, project, session, "Identify devices", "initial")
    await asyncio.wait_for(member_started.wait(), 2)
    try:
        live = await snapshot(client, project, session)
        accepted = successful(await client.post(f"{route(session)}/messages", json={
            "project_id": project.id, "pending_for_message_id": live["active_message"]["id"],
            "target_agent_id": live["active_agent_id"], "content": supplement,
        }, headers={"Idempotency-Key": "insert"}))
    finally:
        release.set()
    done = await wait_for_round(client, project, session, "succeeded")
    assert stages == ["host", "member", "member"]
    assert not done["drafts"]
    assert [m["id"] for m in done["messages"] if m["content"] == supplement] == [accepted["draft_id"]]


@pytest.mark.anyio
@pytest.mark.parametrize("confirmed", [True, False], ids=["confirmed", "missing-receipt"])
@pytest.mark.parametrize("batch", [True, False], ids=["batch", "single"])
async def test_live_roundtable_draft_edit_and_send_wait_for_engine_delivery(roundtable_api, monkeypatch, confirmed, batch):
    import main
    from agent_assistants import roundtable_model
    from engines.core.events import InternalEvent
    from types import SimpleNamespace

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    base = route(session)
    ready, received, acknowledge, finish = (asyncio.Event() for _ in range(4))
    expected = "revised\n\nsecond" if batch else "revised"
    observed = []

    class Engine:
        supports_resume = False
        capabilities = SimpleNamespace(supports_live_step_message=True)

        def spawn_with_retry(self, **kwargs):
            self.queue = kwargs["live_message_queue"]

    async def invoke(engine_id, model, cwd, prompt, session_id, on_event, *, spawner, **kwargs):
        engine = Engine()
        spawner(engine)
        await on_event(InternalEvent(type="prompt_input", data={"prompt": prompt, "system_prompt": "Stage rules"}))
        await on_event(InternalEvent(type="agent_thought_chunk", data={"content": {"text": "First thought"}}))
        for chunk in ("<js", 'on>\n{"content":"Prior words'):
            await on_event(InternalEvent(type="agent_message_chunk", data={"content": {"text": chunk}}))
        ready.set()
        message_id, content = await engine.queue.get()
        observed.append(content)
        received.set()
        await acknowledge.wait()
        if confirmed:
            await on_event(InternalEvent(type="live_message", data={"message_id": message_id, "status": "delivered"}))
        await finish.wait()
        return json.dumps(direct_answer(expected if confirmed else "Start", "Included the edit")), [], None

    monkeypatch.setattr(roundtable_model, "invoke_engine", invoke)
    await send(client, project, session, "Start", "start")
    try:
        await asyncio.wait_for(ready.wait(), 2)
        live = await snapshot(client, project, session)
        draft = successful(await client.post(f"{base}/messages", json={
            "project_id": project.id, "content": "old", "target_agent_id": live["active_agent_id"],
            "pending_for_message_id": live["active_message"]["id"],
        }, headers={"Idempotency-Key": "insert"}))
        edit = f"{base}/drafts/{draft['draft_id']}"
        updated = successful(await client.patch(edit, json={"project_id": project.id, "content": "revised"}))
        assert updated["content"] == "revised"
        payload = {"draft_id": draft["draft_id"]}
        if batch:
            second = successful(await client.post(f"{base}/messages", json={
                "project_id": project.id, "content": "second", "target_agent_id": live["active_agent_id"],
                "pending_for_message_id": live["active_message"]["id"],
            }, headers={"Idempotency-Key": "insert-second"}))
            payload = {"draft_ids": [draft["draft_id"], second["draft_id"]], "target_agent_id": live["active_agent_id"]}
        post = lambda: client.post(f"{base}/messages", json={"project_id": project.id, **payload},
                                   headers={"Idempotency-Key": "send"})
        accepted = successful(await post())
        assert accepted["status"] == "queued"
        assert successful(await post()) == accepted
        await asyncio.wait_for(received.wait(), 2)
        assert (await client.patch(edit, json={"project_id": project.id, "content": "late"})).status_code == 409
        assert (await snapshot(client, project, session))["drafts"][0]["processing"]
        acknowledge.set()
        if not confirmed:
            finish.set()
            done = await wait_for_round(client, project, session, "succeeded")
            assert [row["content"] for row in done["drafts"]] == (["revised", "second"] if batch else ["revised"])
            assert all(row["delivery_unconfirmed"] and not row["processing"] for row in done["drafts"])
            assert observed == [expected] and not any(m["content"] == expected for m in done["messages"])
            return
        async with asyncio.timeout(2):
            while (await snapshot(client, project, session))["drafts"]:
                await asyncio.sleep(.01)
        finish.set()
        done = await wait_for_round(client, project, session, "succeeded")
        assert observed == [expected]
        history = done["messages"]
        prior = next(i for i, item in enumerate(history) if item["content"] == "Prior words")
        assert [item["content"] for item in history[prior:prior + 3]] == ["Prior words", expected, "Included the edit"]
        assert "Stage rules" in history[prior]["prompt"]
        assert history[prior]["event_detail"]["available"]
        assert history[prior + 2]["prompt"] == expected
        assert len(done["rounds"]) == 1
        assert [m["id"] for m in done["messages"] if m["content"] == expected] == [draft["draft_id"]]
        assert successful(await post())["message_id"] == draft["draft_id"]
    finally:
        acknowledge.set()
        finish.set()


@pytest.mark.anyio
async def test_restart_keeps_unacknowledged_live_insert_for_manual_decision(roundtable_api):
    import main
    from agent_assistants import roundtable_store as store

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")

    def simulate_restart(project_db):
        def persisted(_session, state):
            state["active_round_id"] = "round"
            state["members"]["host"].update(
                model="next-model", _active_config={"model": None}, _deferred_round_id="round", _native_id="old-native",
            )
            state["drafts"].append({
                "id": "insert", "pending_round_id": "round", "pending_for_message_id": "original",
                "content": "Keep this supplement", "target_agent_id": "host",
                "processing": True, "live_requested": True,
            })
        store.update(project.id, session, persisted)
        store.recover(project_db)

    await main.project_manager.run_db(project.id, simulate_restart)
    state = await snapshot(client, project, session)
    assert state["paused"] and state["active_round_id"] is None
    draft, = state["drafts"]
    assert draft["delivery_unconfirmed"] and not draft["processing"]
    assert not draft.get("live_requested") and draft["content"] == "Keep this supplement"
    assert state["members"][0]["model"] == "next-model"
    recovered = await main.project_manager.run_db(project.id, lambda _: store.load(project.id, session)[2]["members"]["host"])
    assert recovered["generation"] == 1
    assert "_deferred_round_id" not in recovered and "_active_config" not in recovered
    assert "_native_id" not in recovered


@pytest.mark.anyio
async def test_batch_drafts_reorder_send_and_clear(roundtable_api, monkeypatch):
    import main

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    base = route(session)
    monkeypatch.setattr(main.roundtable_module, "_kick", lambda *_: None)
    body = {"project_id": project.id, "target_agent_id": "host"}
    ids = [successful(await client.post(f"{base}/drafts", json=dict(body, content=content)))["id"]
           for content in ("first", "second", "keep")]
    batch = lambda action, ids, **kwargs: client.post(
        f"{base}/drafts/batch", json={**body, "action": action, "ids": ids, **kwargs})
    assert (await batch("reorder", ids[:2])).status_code == 409
    assert (await batch("clear", ids, target_agent_id="elsewhere")).status_code == 409
    successful(await batch("reorder", list(reversed(ids))))
    assert [d["id"] for d in (await snapshot(client, project, session))["drafts"]] == list(reversed(ids))
    post = lambda: client.post(f"{base}/messages", json=dict(body, draft_ids=ids[1::-1]),
                               headers={"Idempotency-Key": "send-both"})
    sent = successful(await post())
    assert successful(await post()) == sent
    done = await snapshot(client, project, session)
    assert [m["content"] for m in done["messages"] if m["role"] == "user"] == ["second\n\nfirst"]
    assert [d["id"] for d in done["drafts"]] == ids[2:]
    successful(await batch("clear", ids[2:]))
    assert not (await snapshot(client, project, session))["drafts"]


@pytest.mark.anyio
@pytest.mark.parametrize("locator", [
    {"query": "查" * 101}, {"message_id": "old-message"}, {"path": "notes.md"}, {"cursor": "old-page"},
])
async def test_retired_member_lookup_is_ignored(roundtable_api, monkeypatch, locator):
    import main

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    stages = []

    async def model_turn(_project, _session, member, instruction, materials, budget, stage):
        stages.append(stage)
        if stage == "host":
            return {"action": "discuss", "topic": "Gateway", "content": "Check gateway.", "assignments": [
                {"name": "Reviewer", "role": "reviewer", "task": "Check gateway"}]}
        assert "round_board" in materials
        return {"content": "Reviewed.", "lookup": locator}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model_turn)
    await send(client, project, session, "Check gateway", "check")
    done = await wait_for_round(client, project, session, "succeeded")
    assert stages == ["host", "member"]
    assert any(message["content"] == "Reviewed." for message in done["messages"])


@pytest.mark.anyio
@pytest.mark.parametrize("outcome", ["commit", "timeout"])
async def test_member_public_body_survives_final_write(roundtable_api, monkeypatch, outcome):
    import main

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    module = main.roundtable_module
    engine_started, finish_engine = asyncio.Event(), asyncio.Event()
    writing, finish_write = asyncio.Event(), asyncio.Event()
    second_body = "Reuse the existing gateway."

    async def model_turn(_project, _session, member, instruction, materials, budget, stage):
        if stage == "host":
            return {"action": "discuss", "topic": "Android", "content": "Check the architecture",
                    "assignments": [{"name": "Architecture", "role": "architect", "task": "Check gateway"}]}
        if stage == "summary":
            return {"content": "Architecture review complete."}
        details = member["_message_details"]
        details["live_content"] = second_body
        engine_started.set()
        await finish_engine.wait()
        if outcome == "timeout":
            raise TimeoutError()
        return {"content": second_body}

    record = module._record_reply
    async def slow_record(*args, **kwargs):
        if args[2]["name"] == "Architecture":
            writing.set()
            await finish_write.wait()
        return await record(*args, **kwargs)

    monkeypatch.setattr(module, "_model_turn", model_turn)
    monkeypatch.setattr(module, "_record_reply", slow_record)
    await send(client, project, session, "Review the architecture", "review")
    try:
        await asyncio.wait_for(engine_started.wait(), 3)
        current = await snapshot(client, project, session)
        live = current["active_message"]
        assert live["content"] == second_body
        finish_engine.set()
        if outcome == "commit":
            await asyncio.wait_for(writing.wait(), 3)
            before_commit = await snapshot(client, project, session)
            assert before_commit["active_message"]["id"] == live["id"]
            assert before_commit["active_message"]["content"] == second_body
    finally:
        finish_engine.set()
        finish_write.set()
    result = await wait_for_round(client, project, session, "partial" if outcome == "timeout" else "succeeded")
    rows = [m for m in result["messages"] if m.get("author_name") == "Architecture"]
    assert [(m["id"], m["content"]) for m in rows] == [(live["id"], second_body)]
    assert rows[-1]["status"] == ("failed" if outcome == "timeout" else "succeeded")
    assert bool(result["resume_from_round_id"]) == (outcome == "timeout")


@pytest.mark.anyio
async def test_roundtable_fans_out_member_requests_and_shares_work(roundtable_api, monkeypatch):
    import main

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")

    async def model(_project, _session, member, instruction, materials, _budget, stage):
        if stage == "host":
            return {"action": "discuss", "topic": "Release", "content": "Team review.", "assignments": [
                {"name": name, "role": "Reviewer", "task": f"Review {name}."} for name in ("Build", "Docs", "QA")
            ]}
        if stage == "summary":
            return {"content": "Reviewed."}
        if instruction == "Request reviews.":
            recipients = {item["name"]: item["id"] for item in materials["available_members"]}
            return {"content": "Release evidence.", "follow_ups": [
                {"target_agent_id": recipients["QA"], "task": "Confirm QA.", "depends_on": [recipients["Docs"]]},
                {"target_agent_id": recipients["Docs"], "task": "Confirm Docs."},
            ]}
        if instruction == "Confirm QA.":
            assert {reply["content"] for reply in materials["dependencies"]} == {"Release evidence.", "Done: Confirm Docs."}
        board = materials["round_board"]
        assert board["participant_count"] == 3
        assert len(board["assignments"]) == 3
        return {"content": f"Done: {instruction}"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    await send(client, project, session, "Review release.", "main")
    state = await wait_for_round(client, project, session, "succeeded")
    build = next(item for item in state["members"] if item["name"] == "Build")
    sent = successful(await client.post(f"{route(session)}/messages", json={
        "project_id": project.id, "content": "Request reviews.", "target_agent_id": build["id"],
    }, headers={"Idempotency-Key": "reviews"}))
    async with asyncio.timeout(3):
        while True:
            state = await snapshot(client, project, session)
            turn = next(item for item in state["rounds"] if item["id"] == sent["round_id"])
            if turn["status"] not in ("queued", "running"):
                break
            await asyncio.sleep(.01)
    assert turn["status"] == "succeeded"
    request = next(m for m in state["messages"] if m["content"] == "Release evidence.")
    assert request["agent_id"] == build["id"]
    assert [item["name"] for item in request["assignments"]] == ["Docs", "QA"]
    for name in ("Docs", "QA"):
        answer = next(m for m in state["messages"] if m["content"] == f"Done: Confirm {name}.")
        assert {item["name"]: item["agent_id"] for item in request["assignments"]}[name] == answer["agent_id"]
        assert answer["dispatch"]["message_id"] == request["id"]


@pytest.mark.anyio
@pytest.mark.parametrize("summarize", [True, False])
async def test_five_member_discussion_hands_off_and_preserves_summary_request(roundtable_api, monkeypatch, summarize):
    import main

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    names = ["Requirements", "Architecture", "Implementation", "QA", "Operations"]
    for name in names:
        successful(await client.post(f"{route(session)}/members", json={"project_id": project.id, "name": name}))
    initial = await snapshot(client, project, session)
    ids = {member["name"]: member["id"] for member in initial["members"]}

    async def model(_project, _session, member, _instruction, materials, _budget, stage):
        if stage == "host":
            return {"action": "discuss", "topic": "Retry decisions", "content": "Begin the discussion.",
                    "assignments": [{"name": names[0], "role": "Reviewer", "task": "Give the first proposal."}]}
        if stage == "summary":
            assert [reply["content"] for reply in materials["dependencies"]] == [f"Position from {name}." for name in names]
            return {"content": "Agreement recorded."}
        index = names.index(member["name"])
        if index:
            assert materials["dependencies"][0]["content"] == f"Position from {names[index - 1]}."
        target = ids[names[index + 1]] if index < len(names) - 1 else "host"
        return {"content": f"Position from {member['name']}.", "follow_ups": [
            {"target_agent_id": target, "task": "Respond to the previous position.",
             "summarize": summarize and target == "host"},
        ]}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    sent = await send(client, project, session, "Discuss which requests to retry.", "discussion")
    state = await wait_for_round(client, project, session, "succeeded")
    replies = [item for item in state["messages"] if item.get("round_id") == sent["round_id"] and item["role"] == "assistant"]
    assert [item["agent_id"] for item in replies] == ["host", *(ids[name] for name in names), *(["host"] if summarize else [])]
    for previous, reply in zip(replies, replies[1:]):
        assert previous["id"] in {ref["message_id"] for ref in reply["references"]}
    assert bool(state["topic"]["summary"]) == summarize


@pytest.mark.anyio
@pytest.mark.parametrize("duplicate_first", [False, True])
@pytest.mark.parametrize("host_target", ["host", "coordinator_id"])
@pytest.mark.parametrize("duplicate_kind", ["invalid_summary", "valid_summary", "ordinary_host", "ordinary_member"])
async def test_same_target_requests_cannot_consume_independent_mentions(
    roundtable_api, monkeypatch, duplicate_first, host_target, duplicate_kind,
):
    import main
    from agent_assistants.roundtable_reply import result_payload

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    for name in ("实现", "复核", "验收"):
        successful(await client.post(f"{route(session)}/members", json={"project_id": project.id, "name": name}))
    initial = await snapshot(client, project, session)
    ids = {member["name"]: member["id"] for member in initial["members"]}
    implementation_started = asyncio.Event()
    host_started = asyncio.Event()
    finish_implementation = asyncio.Event()
    calls = []
    host_task = "另一条进度要求。" if duplicate_first and duplicate_kind == "ordinary_host" else "独立确认当前进度。"
    implementation_task = "另一条修复要求。" if duplicate_first and duplicate_kind == "ordinary_member" else "修复实现。"

    async def model(_project, _session, member, instruction, _materials, _budget, stage):
        calls.append((member["id"], stage, instruction))
        if stage == "host":
            return {"action": "discuss", "topic": "修复验收", "content": "请复核并独立点名。",
                    "assignments": [{"name": "复核", "role": "Reviewer", "task": "提出修复要求。"}]}
        if member["id"] == ids["复核"]:
            requests = [
                {"target_agent_id": ids["实现"], "task": "修复实现。"},
                {"target_agent_id": host_target, "task": "独立确认当前进度。"},
            ]
            duplicate = {"target_agent_id": host_target, "task": "不应执行的额外汇总。", "summarize": True}
            if duplicate_kind == "invalid_summary":
                duplicate["depends_on"] = [ids["实现"]]
            elif duplicate_kind == "ordinary_host":
                duplicate = {"target_agent_id": host_target, "task": "另一条进度要求。"}
            elif duplicate_kind == "ordinary_member":
                duplicate = {"target_agent_id": ids["实现"], "task": "另一条修复要求。"}
            requests.insert(0 if duplicate_first else len(requests), duplicate)
            raw = "复核已完成，分别请实现修复、协调确认进度。\n\n<json>\n" + json.dumps({
                "follow_ups": requests,
            }, ensure_ascii=False) + "\n</json>"
            return json.loads(result_payload(raw))
        if member["id"] == ids["实现"]:
            assert instruction == implementation_task
            implementation_started.set()
            await finish_implementation.wait()
            return {"content": "实现已修复。"}
        assert member["id"] == "host" and stage == "intervention"
        assert instruction == host_task
        host_started.set()
        return direct_answer(instruction, "当前进度已确认。")

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    sent = await send(client, project, session, "同时点名实现和协调，不追加汇总。", "independent-mentions")
    try:
        await asyncio.wait_for(implementation_started.wait(), timeout=2)
        state = await snapshot(client, project, session)
        review = next(row for row in state["messages"] if row["agent_id"] == ids["复核"]
                      and row["content"].startswith("复核已完成"))
        assert {item["agent_id"]: item["task"] for item in review["assignments"]} == {
            ids["实现"]: implementation_task, "host": host_task,
        }
        assert len(review["assignments"]) == 2
        # Independent coordinator contact must run while implementation is still blocked.
        await asyncio.wait_for(host_started.wait(), timeout=2)
    finally:
        finish_implementation.set()
        async with asyncio.timeout(3):
            while True:
                state = await snapshot(client, project, session)
                if not state["active_round_ids"]:
                    break
                await asyncio.sleep(.01)
    assert next(row for row in state["rounds"] if row["id"] == sent["round_id"])["status"] == "succeeded"
    for content in ("实现已修复。", "当前进度已确认。"):
        replies = [row for row in state["messages"] if row["content"] == content]
        assert len(replies) == 1
        assert review["id"] in {ref["message_id"] for ref in replies[0]["references"]}
    assert not state["topic"]["summary"]
    assert not any(stage == "summary" or task == "不应执行的额外汇总。" for _, stage, task in calls)


@pytest.mark.anyio
async def test_follow_ups_run_separately_if_busy_engine_cannot_accept_live_input(roundtable_api, monkeypatch):
    import main

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    a_started = asyncio.Event()
    finish_a = asyncio.Event()
    received = []

    async def model(_project, _session, member, instruction, materials, _budget, stage):
        if stage == "host":
            return {"action": "discuss", "topic": "Review", "content": "Review together.",
                    "assignments": [
                        {"name": name, "role": "Reviewer", "task": f"Start {name}."}
                        for name in ("A", "B", "C")
                    ]}
        if stage == "summary":
            return {"content": "Review complete."}
        if instruction == "Start A.":
            main.roundtable_module._inflight[(project.id, session)][member["id"]].live_enabled = False
            a_started.set()
            await finish_a.wait()
            return {"content": "A initial result."}
        if instruction in {"Start B.", "Start C."}:
            await a_started.wait()
            target = next(item["id"] for item in materials["available_members"] if item["name"] == "A")
            return {"content": f"{member['name']} result.", "follow_ups": [
                {"target_agent_id": target, "task": f"Review {member['name']}."},
            ]}
        received.append((instruction, [item["content"] for item in materials["dependencies"]]))
        return {"content": f"A answered {instruction}"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    await send(client, project, session, "Review together.", "busy-member")
    try:
        async with asyncio.timeout(3):
            while True:
                state = await snapshot(client, project, session)
                if {m["content"] for m in state["messages"]} >= {"B result.", "C result."}:
                    break
                await asyncio.sleep(0.01)
        assert a_started.is_set()
        assert not finish_a.is_set()
    finally:
        finish_a.set()

    state = await wait_for_round(client, project, session, "succeeded")
    requests = [m for m in state["messages"] if m["content"] in {"B result.", "C result."}]
    assert len(requests) == 2
    assert {m["author_name"] for m in requests} == {"B", "C"}
    answers = [m for m in state["messages"] if m["content"].startswith("A answered Review")]
    assert len(answers) == 2
    assert {m["dispatch"]["message_id"] for m in answers} == {m["id"] for m in requests}
    assert sorted(received) == [
        ("Review B.", ["B result."]),
        ("Review C.", ["C result."]),
    ]
    assert not state["drafts"]


@pytest.mark.anyio
@pytest.mark.parametrize("interrupted", ["original", "handoff", "restart", "legacy"])
async def test_direct_mention_continues_before_queued_messages(roundtable_api, monkeypatch, interrupted):
    import main
    from agent_assistants.roundtable_store import recover, update

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    module = main.roundtable_module
    calls = []
    started = asyncio.Event()
    blocked_task = "Inspect release." if interrupted in {"original", "legacy"} else "Review limits."

    async def model(_project, _session, member, instruction, materials, _budget, stage):
        calls.append(instruction)
        if instruction == "Form team.":
            return {"action": "discuss", "topic": "Release", "content": "Forming the team.", "assignments": [
                {"name": name, "role": "Reviewer", "task": f"Prepare {name}."} for name in ("Build", "QA", "Docs")
            ]}
        if instruction == blocked_task and calls.count(instruction) == 1:
            started.set()
            await asyncio.Future()
        if instruction == "Inspect release.":
            recipients = {item["name"]: item["id"] for item in materials["available_members"]}
            return {"content": "Build findings.", "follow_ups": [
                {"target_agent_id": recipients["QA"], "task": "Review limits."},
                {"target_agent_id": recipients["Docs"], "task": "Record limits.", "depends_on": [recipients["QA"]]},
            ]}
        if instruction == "Record limits.":
            assert {item["content"] for item in materials["dependencies"]} == {"Build findings.", "QA findings."}
        if instruction == "Review limits.":
            assert materials["dependencies"][0]["content"] == "Build findings."
            return {"content": "QA findings."}
        if instruction == "Next question.":
            assert stage == "member"
            return {"content": "Next answer."}
        return {"content": f"Done: {instruction}"}

    monkeypatch.setattr(module, "_model_turn", model)
    await send(client, project, session, "Form team.", "team")
    initial = await wait_for_round(client, project, session, "succeeded")
    member = next(item for item in initial["members"] if item["name"] == "Build")
    calls.clear()
    directed = successful(await client.post(f"{route(session)}/messages", json={
        "project_id": project.id, "target_agent_id": member["id"], "content": "Inspect release.",
    }, headers={"Idempotency-Key": "inspect"}))
    await asyncio.wait_for(started.wait(), timeout=2)
    qa = next(item for item in initial["members"] if item["name"] == "QA")
    queued = successful(await client.post(f"{route(session)}/messages", json={
        "project_id": project.id, "target_agent_id": qa["id"], "content": "Next question.",
    }, headers={"Idempotency-Key": "next"}))
    if interrupted == "restart":
        # Recovery reads the committed state as it would after the worker disappears.
        await main.project_manager.run_db(project.id, recover)
        module._cancel_round((project.id, session))
    else:
        successful(await client.post(f"{route(session)}/stop", json={"project_id": project.id}))
    if interrupted == "legacy":
        await main.project_manager.run_db(project.id, lambda _: update(
            project.id, session, lambda _session, state: state.pop("direct_work"),
        ))
    paused = await snapshot(client, project, session)
    assert paused["resume_from_round_id"] == directed["round_id"]
    assert paused["paused"]
    request = {"project_id": project.id, "from_round_id": directed["round_id"]}
    for response in await asyncio.gather(*[
        client.post(f"{route(session)}/resume", json=request) for _ in range(2)
    ]):
        successful(response)
    async with asyncio.timeout(3):
        while True:
            state = await snapshot(client, project, session)
            next_round = next(item for item in state["rounds"] if item["id"] == queued["round_id"])
            if next_round["status"] == "succeeded":
                break
            await asyncio.sleep(.01)
    expected = ["Inspect release.", "Review limits.", "Record limits.", "Next question."]
    expected.insert(expected.index(blocked_task), blocked_task)
    assert calls == expected
    retries = [item for item in state["rounds"] if item["message_id"] == directed["message_id"]]
    assert len(retries) == 2 and retries[-1]["status"] == "succeeded"
    assert all(item["target_agent_id"] == member["id"] for item in retries)
    assert state["last_finished_round_id"] == queued["round_id"]
    assert next(m for m in state["messages"] if m["id"] == directed["message_id"])["status"] == "succeeded"
    assert state["resume_from_round_id"] is None
    assert sum(m["content"] == "Build findings." for m in state["messages"]) == 1
    [notice] = [m for m in state["messages"] if m["content"] == "Build findings."]
    assert notice["assignments"][0]["task"] == "Review limits."
    [reply] = [m for m in state["messages"] if m["content"] == "QA findings."]
    assert reply["dispatch"]["message_id"] == notice["id"]
    assert [m["content"] for m in state["messages"] if m["role"] == "user"] == [
        "Form team.", "Inspect release.", "Next question.",
    ]


@pytest.mark.anyio
async def test_codex_roundtable_passes_member_reports_and_routes_questions(roundtable_api, monkeypatch):
    import main

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "codex",
    }))["id"]
    names = ("产品规划", "原生架构", "移动端体验", "验收测试")
    async def model(_project, _session, member, instruction, materials, budget, stage):
        budget.claim_request()
        if stage == "host":
            return {"action": "discuss", "topic": "验收", "content": "四位成员核对范围。", "assignments": [
                {"name": name, "role": "评审", "task": str(index),
                 "depends_on": [names[0]] if index == 1 else []}
                for index, name in enumerate(names)
            ]}
        if stage == "summary":
            assert len(materials["dependencies"]) == 5
            return {"content": "四位成员已提交报告，离线草稿纳入首版。"}
        if instruction == "确认草稿":
            upstream, = materials["dependencies"]
            assert upstream["content"] == "已核实 1"
            return {"content": "草稿纳入首版。", "source_ids": upstream["source_ids"], "follow_ups": [
                {"target_agent_id": "host", "task": "汇总四项验证结果", "summarize": True},
            ]}
        if instruction == "1":
            assert materials["dependencies"][0]["content"] == "已核实 0"
        result = {"content": f"已核实 {instruction}"}
        if instruction == "3":
            result["source_ids"] = ["unknown-id"]
        if instruction == "1":
            result["follow_ups"] = [{
                "target_agent_id": next(item["id"] for item in materials["available_members"] if item["name"] == names[0]),
                "task": "确认草稿",
            }]
        return result

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    await send(client, project, session, "核对首版需求。", "read")
    state = await wait_for_round(client, project, session, "succeeded")
    assert len(state["members"]) == 5
    assert state["topic"]["summary"] == "四位成员已提交报告，离线草稿纳入首版。"
    qa = next(entry for entry in state["topic"]["entries"] if entry["content"] == "已核实 3")
    assert qa["kind"] == "assumption" and not qa["sources"]


def test_live_assignments_only_list_unfinished_prerequisites():
    from agent_assistants.roundtable import LiveAssignments

    work = LiveAssignments("topic", [
        ("iOS build", "ios", "Build", []),
        ("Android build", "android", "Build", []),
        ("verify", "qa", "Verify both builds", ["iOS build", "Android build"]),
    ], {}, {})

    def verifier():
        return work.snapshot("round")[-1]

    assert verifier()["waiting_for"] == ["ios", "android"]
    work.replies["iOS build"] = {"content": "built"}
    assert verifier()["waiting_for"] == ["android"]
    work.issues["Android build"] = "timeout"
    assert verifier()["status"] == "blocked"
    work.issues.clear()
    work.replies["Android build"] = {"content": "built"}
    assert verifier()["status"] == "ready"
    assert verifier()["waiting_for"] == []


@pytest.mark.anyio
async def test_independent_members_start_together_and_dependencies_wait(roundtable_api, monkeypatch):
    import main

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    gates = {name: asyncio.Event() for name in ("Build", "Docs", "QA")}
    started = {name: asyncio.Event() for name in gates}

    async def model(_project, _session, member, _instruction, materials, _budget, stage):
        if stage == "host":
            return {"action": "discuss", "topic": "Release", "content": "Team review.", "assignments": [
                {"name": name, "role": "Reviewer", "task": f"Review {name}.",
                 "depends_on": ["Build"] if name == "QA" else []} for name in gates
            ]}
        if stage == "summary":
            return {"content": "Reviewed."}
        name = member["name"]
        if name == "QA":
            assert materials["dependencies"][0]["content"] == "Build result."
        started[name].set()
        await gates[name].wait()
        return {"content": f"{name} result."}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    await send(client, project, session, "Review release.", "review")
    async with asyncio.timeout(3):
        await asyncio.gather(started["Build"].wait(), started["Docs"].wait())
        state = await snapshot(client, project, session)
        assert {m["author_name"] for m in state["active_messages"]} == {"Build", "Docs"}
        member_ids = {member["name"]: member["id"] for member in state["members"]}
        jobs = {job["agent_id"]: job for job in state["live_assignments"]}
        assert jobs[member_ids["Build"]]["status"] == jobs[member_ids["Docs"]]["status"] == "running"
        assert jobs[member_ids["QA"]]["waiting_for"] == [member_ids["Build"]]
        assert jobs[member_ids["QA"]]["status"] == "waiting"
        assert not started["QA"].is_set()
        gates["Build"].set()
        await started["QA"].wait()
        current = await snapshot(client, project, session)
        assert {job["agent_id"]: job["status"] for job in current["live_assignments"]} == {
            member_ids["Build"]: "delivered", member_ids["Docs"]: "running", member_ids["QA"]: "running",
        }
        assert not gates["Docs"].is_set()
        gates["QA"].set()
        gates["Docs"].set()
    await wait_for_round(client, project, session, "succeeded")
    assert not (await snapshot(client, project, session))["live_assignments"]
