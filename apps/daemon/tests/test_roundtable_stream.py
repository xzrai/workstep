"""Roundtable public text is live; control objects are committed only on completion."""

import asyncio
import json
import threading

import pytest

from tests.test_roundtable_integration import (
    CHAT, direct_answer, roundtable_api, route, snapshot, successful, wait_for_round,
)


@pytest.mark.anyio
@pytest.mark.parametrize("recovers", [False, True])
async def test_coordinator_control_failure_keeps_streamed_body_and_real_error(roundtable_api, monkeypatch, recovers):
    import main
    from agent_assistants import roundtable_model
    from engines.core.events import InternalEvent
    from models import ChatMessage

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "codex",
    }))["id"]
    question = "核对验收，不自动派工。"
    bodies = ["正在处理验收。", "已完成验收。" if recovers else "仍在处理验收。"]
    private = "wsm_" + "x" * 43
    invalid_control = '{"action":"discuss","assignments":[{"name":"不应创建","role":"worker","task":"execute"}],"summary":"' + private + '","board":'
    calls, previews = [], []
    entered, release = threading.Event(), threading.Event()
    execute_sql = project.db.execute_sql

    def slow_failed_body_save(sql, params=None, commit=None):
        if calls and not entered.is_set() and sql.startswith('INSERT INTO "chat_messages"'):
            entered.set()
            release.wait(timeout=3)
        return execute_sql(sql, params)

    async def invoke(_engine, _model, _cwd, prompt, _session_id, on_event, **_kwargs):
        index = len(calls)
        calls.append(_kwargs["system_prompt"])
        body = bodies[index]
        control = invalid_control
        if index and recovers:
            corrected = direct_answer(question, body)
            corrected.pop("content")
            control = json.dumps(corrected, ensure_ascii=False)
        raw = body + "\n\n<json>\n" + control + ("\n</json>" if index and recovers else "")
        for text in (body, raw[len(body):]):
            await on_event(InternalEvent(type="agent_message_chunk", data={"content": {"text": text}}))
        current = await snapshot(client, project, session)
        previews.append(current["active_message"]["content"])
        return raw, [], "native-control-failure"

    monkeypatch.setattr(roundtable_model, "invoke_engine", invoke)
    monkeypatch.setattr(project.db, "execute_sql", slow_failed_body_save)
    accepted = successful(await client.post(f"{route(session)}/messages", json={
        "project_id": project.id, "content": question,
    }, headers={"Idempotency-Key": "control-failure-body"}))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        health = await asyncio.wait_for(client.get("/api/health"), timeout=.25)
        assert health.status_code == 200
        assert not release.is_set()
    finally:
        release.set()
    state = await wait_for_round(client, project, session, "succeeded" if recovers else "partial",
                                 round_id=accepted["round_id"])
    assert len(calls) == 2 and "format_correction" in calls[1]
    assert previews == bodies
    reports = [row for row in state["messages"] if row.get("round_id") == accepted["round_id"]
               and row["role"] == "assistant"]
    assert [row["content"] for row in reports] == bodies
    assert [row["status"] for row in reports] == ["failed", "succeeded" if recovers else "failed"]
    assert all(not row.get("assignments") for row in reports)
    assert len(state["members"]) == 1 and state["topic"] is None
    result = next(row for row in state["rounds"] if row["id"] == accepted["round_id"])
    if recovers:
        assert not result["error"]
    else:
        assert result["error"].startswith("Invalid roundtable control JSON:")
        assert "Expecting value" in result["error"]
        assert "roundtable_coordinator_reply_format" not in result["error"]
        assert private not in result["error"] and "assignments" not in result["error"]
    # Assert persistence independently of the activity snapshot and temporary model session.
    persisted = await main.project_manager.run_db(project.id, lambda _: [
        (row.id, row.content, row.status) for row in ChatMessage.select().where(
            ChatMessage.session == session, ChatMessage.role == "assistant",
            ChatMessage.id.in_([row["id"] for row in reports]),
        ).order_by(ChatMessage.created_at)
    ])
    assert persisted == [(row["id"], row["content"], row["status"]) for row in reports]
    refreshed = await snapshot(client, project, session)
    assert [row["content"] for row in refreshed["messages"] if row["id"] in {r["id"] for r in reports}] == bodies


@pytest.mark.anyio
async def test_codex_four_participants_stream_prose_before_control_commit(roundtable_api, monkeypatch):
    import main
    from agent_assistants import roundtable_model
    from engines.core.events import InternalEvent

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "codex",
    }))["id"]
    published = []
    publish = main.event_bus.publish
    async def capture(event):
        published.append(event)
        await publish(event)
    monkeypatch.setattr(main.event_bus, "publish", capture)
    host_ready, release_host, members_ready, release_members = (asyncio.Event() for _ in range(4))
    seen_members = set()
    report = "已完成实现与检查。" * 700
    host_body = "我会安排前端、后端和测试并行处理。"
    controls = {"action": "discuss", "topic": "并行实现", "board": "三项工作并行执行。", "assignments": [
        {"name": name, "role": role, "task": name + "交付结果"}
        for name, role in [("前端", "frontend"), ("后端", "backend"), ("测试", "qa")]
    ]}

    class FakeCodex:
        supports_resume = True
        def spawn_with_retry(self, prompt, cwd, **kwargs):
            assert "ordinary Markdown" in kwargs["system_prompt"]
            assert '"content":' not in kwargs["system_prompt"].split("<result_schema>", 1)[1]
            return kwargs

    async def invoke(engine_id, model, cwd, prompt, session_id, on_event, *, spawner, **kwargs):
        assert engine_id == "codex"
        prepared = spawner(FakeCodex())
        async def chunk(text):
            await on_event(InternalEvent(type="agent_message_chunk", data={"content": {"text": text}}))
        if "Complete the assigned work" not in prepared["system_prompt"]:
            raw = host_body + "\n<json>\n" + json.dumps(controls, ensure_ascii=False) + "\n</json>"
            await chunk(host_body)
            await chunk("\n<js")
            host_ready.set()
            await release_host.wait()
            await chunk(raw[len(host_body + "\n<js"):])
        else:
            name = next(name for name in ("前端", "后端", "测试") if name + "交付结果" in prompt)
            await on_event(InternalEvent(type="agent_thought_chunk", data={"content": {"text": "正在检查实现"}}))
            await chunk(report[:4000])
            seen_members.add(name)
            if len(seen_members) == 3:
                members_ready.set()
            await release_members.wait()
            await chunk(report[4000:])
            raw = report
        return raw, [], "codex-stream-native"

    monkeypatch.setattr(roundtable_model, "invoke_engine", invoke)
    try:
        accepted = successful(await client.post(f"{route(session)}/messages", json={
            "project_id": project.id, "content": "安排三个成员并行完成实现和测试。",
        }, headers={"Idempotency-Key": "stream-prose"}))
        await asyncio.wait_for(host_ready.wait(), 5)
        current = await snapshot(client, project, session)
        assert len(current["members"]) == 1
        assert current["active_message"]["content"] == host_body
        chunks = [e for e in published if e["type"] == "TEXT_MESSAGE_CHUNK"]
        assert "".join(e.get("delta", "") for e in chunks) == host_body
        assert all(e["session_id"] == session and e["channel"] == "roundtable" for e in chunks)
        release_host.set()
        await asyncio.wait_for(members_ready.wait(), 5)
        current = await snapshot(client, project, session)
        assert len(current["members"]) == 4
        assert len(current["active_messages"]) == 3
        assert all(len(m["content"]) == 4000 for m in current["active_messages"])
        assert {e.get("actor", {}).get("name") for e in published if e["type"] == "TEXT_MESSAGE_CHUNK"} == {"主持人", "前端", "后端", "测试"}
        assert not any("<json>" in e.get("delta", "") or "assignments" in e.get("delta", "") for e in published)
        release_members.set()
        await wait_for_round(client, project, session, "succeeded", round_id=accepted["round_id"])
        starts = [event for event in published if event["type"] == "TEXT_MESSAGE_START"
                  and event.get("channel") == "roundtable"]
        assert starts
        assert all("<current_message>" not in event.get("content", "") for event in starts)
        assert all("<roundtable_materials>" not in event.get("content", "") for event in starts)
        current = await snapshot(client, project, session)
        reports = [m for m in current["messages"] if m.get("author_name") in {"前端", "后端", "测试"}]
        assert len(reports) == 3
        assert all(m["content"] == report for m in reports)
        assert all(m["status"] == "succeeded" for m in reports)
    finally:
        release_host.set()
        release_members.set()


@pytest.mark.anyio
@pytest.mark.parametrize("suffix", ["", "后续公开说明"])
async def test_external_prose_is_persisted_and_trailing_text_cannot_dispatch(roundtable_api, monkeypatch, suffix):
    from agent_assistants import roundtable_model
    from engines.core.events import InternalEvent

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "codex",
    }))["id"]
    members = []
    for name in ("开发", "测试"):
        created = successful(await client.post(f"{route(session)}/members", json={
            "project_id": project.id, "name": name,
        }))
        members.append(created["members"][-1])
    developer, tester = members
    body = "这是正在显示的正文。"
    control = {"content": "另外一段文本", "follow_ups": [{"target_agent_id": tester["id"], "task": "核验"}]}
    raw = body + "\n\n<json>\n" + json.dumps(control, ensure_ascii=False) + "\n</json>" + suffix
    calls, previews = [], []

    class FakeCodex:
        supports_resume = True
        def spawn_with_retry(self, prompt, cwd, **kwargs):
            return kwargs

    async def invoke(engine_id, model, cwd, prompt, session_id, on_event, *, spawner, **kwargs):
        assert engine_id == "codex"
        spawner(FakeCodex())
        instruction = prompt
        calls.append(instruction)
        if instruction == "核验":
            return "核验完成。", [], "qa-context"
        for part in (body, raw[len(body):]):
            await on_event(InternalEvent(type="agent_message_chunk", data={"content": {"text": part}}))
        current = await snapshot(client, project, session)
        previews.append(current["active_message"]["content"])
        return raw, [], "dev-context"

    monkeypatch.setattr(roundtable_model, "invoke_engine", invoke)
    accepted = successful(await client.post(f"{route(session)}/messages", json={
        "project_id": project.id, "content": "执行开发工作", "target_agent_id": developer["id"],
    }, headers={"Idempotency-Key": "authoritative-body"}))
    current = await wait_for_round(client, project, session, "partial" if suffix else "succeeded",
                                   round_id=accepted["round_id"])
    reports = [m for m in current["messages"] if m.get("agent_id") == developer["id"]]
    assert previews == [body]
    assert len(reports) == 1
    assert reports[0]["content"] == body
    if suffix:
        assert calls == ["执行开发工作"]
        assert not any(m.get("agent_id") == tester["id"] for m in current["messages"])
    else:
        assert calls == ["执行开发工作", "核验"]
