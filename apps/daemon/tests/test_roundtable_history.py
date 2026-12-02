"""Read roundtable assignments through every public history endpoint."""

import asyncio
import json
import threading

import pytest

from agent_assistants import roundtable_store as store
from models import ChatMessage
from tests.test_roundtable_integration import CHAT, create, roundtable_api, snapshot, successful


@pytest.mark.anyio
async def test_coordinator_reply_keeps_its_assignment_list_with_its_public_text(roundtable_api):
    import main

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    assignments = [{"name": "原生架构", "task": "梳理接口"}]

    def save(row, state):
        return store.add_message(row, "assistant", "分工如下", round_id="dispatch",
                                 actor=state["members"]["host"], assignments=assignments).id

    mid = await main.project_manager.run_db(project.id, lambda _: store.update(project.id, session, save))
    url = f"{CHAT}/{session}"
    params = {"project_id": project.id}
    saved = await snapshot(client, project, session)
    page = successful(await client.get(url, params={**params, "limit": 1}))
    individual = successful(await client.get(f"{url}/messages/{mid}", params=params))
    for message in (saved["messages"][-1], page["messages"][-1], individual):
        assert message["id"] == mid
        assert message["content"] == "分工如下"
        assert message["assignments"] == assignments


@pytest.mark.anyio
async def test_only_matching_empty_coordinator_history_exposes_saved_assignments(roundtable_api, monkeypatch):
    import main

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")

    def seed(row, state):
        architect = store.member("architect", "原生架构", "架构")
        host = state["members"]["host"]
        state["members"][architect["id"]] = architect
        state["topic_id"] = "later-topic"
        state["topics"] = {
            "first-topic": {"title": "原生架构", "entries": [], "assignments": [{
                "agent_id": architect["id"], "round_id": "first", "task": "梳理接口",
            }]},
            "later-topic": {"title": "评审", "entries": [], "assignments": [{
                "agent_id": architect["id"], "round_id": "later", "task": "检查覆盖范围",
            }]},
        }
        return [
            store.add_message(row, "assistant", content, round_id=turn, actor=actor, status=status).id
            for turn, actor, status, content in [
                ("first", host, "succeeded", ""), ("later", host, "succeeded", "已分派"),
                ("first", architect, "stopped", ""), ("lost", host, "succeeded", ""),
                ("first", host, "stopped", ""),
            ]
        ]

    ids = await main.project_manager.run_db(project.id, lambda _: store.update(project.id, session, seed))
    params = {"project_id": project.id}
    url = f"{CHAT}/{session}"

    async def check_history():
        saved = await snapshot(client, project, session)
        page = successful(await client.get(url, params={**params, "offset": 0, "limit": 5}))
        individual = [successful(await client.get(f"{url}/messages/{mid}", params=params)) for mid in ids]
        for messages in (saved["messages"], page["messages"], individual):
            by_id = {msg["id"]: msg for msg in messages}
            assert by_id[ids[0]]["content"] == ""
            assert by_id[ids[0]]["assignments"] == [{"name": "原生架构", "task": "梳理接口"}]
            assert all("assignments" not in by_id[mid] for mid in ids[1:])

    await check_history()

    # Single-message recovery reads the board through the project executor.
    entered, release = threading.Event(), threading.Event()
    execute = project.db.execute_sql

    def slow_board(sql, params=None, commit=None):
        if sql.startswith("SELECT") and '"roundtable_states"' in sql:
            entered.set()
            release.wait(timeout=2)
        return execute(sql, params)

    with monkeypatch.context() as patch:
        patch.setattr(project.db, "execute_sql", slow_board)
        request = asyncio.create_task(client.get(f"{url}/messages/{ids[0]}", params=params))
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            assert (await asyncio.wait_for(client.get("/api/health"), timeout=0.25)).is_success
            assert not request.done()
        finally:
            release.set()
            await request

    def replace_board(row, state):
        topic = state["topics"]["first-topic"]
        # All previous reads left the original message untouched.
        assert "assignments" not in json.loads(ChatMessage.get_by_id(ids[0]).context_json)
        store.preserve_legacy_assignments(row.id, topic, state["members"])
        store.preserve_legacy_assignments(row.id, topic, state["members"])
        topic["assignments"] = []

    await main.project_manager.run_db(project.id, lambda _: store.update(project.id, session, replace_board))
    await check_history()
