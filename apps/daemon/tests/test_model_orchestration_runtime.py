"""Orchestration runtime: per-turn chain resolution, auto handoff, degrade retry."""
import pytest
from httpx import ASGITransport, AsyncClient

from models.chat_session import ChatMessage, ChatSession
from services.model_orchestration import ChainPick
from tests.test_chat_session import chat_module, _wait_turn


@pytest.fixture
async def orchestration_env(chat_module, monkeypatch):
    """chat_module plus providers and a scripted chain resolver."""
    import main
    import agent_assistants.base as assistant_base

    monkeypatch.setattr("services.model_orchestration._cooldowns", {})
    module, _, manager, project, config_store = chat_module
    config_store.set("providers", [
        {"id": "provider-a", "protocol": "openai_compatible", "enabled": True},
        {"id": "provider-b", "protocol": "openai_compatible", "enabled": True},
    ])
    monkeypatch.setattr(main, "project_manager", manager)
    monkeypatch.setattr(main, "chat_session_module", module)
    calls = {"resolve": [], "invoke": []}
    script: list[ChainPick | None] = []

    async def fake_resolve(project_id, *, after=None, source="orchestration"):
        calls["source"] = source
        calls["resolve"].append(after)
        return script.pop(0) if script else None

    monkeypatch.setattr(assistant_base, "resolve_chain_endpoint", fake_resolve)
    return module, manager, project, calls, script


def _enable_orchestration(session_id):
    def operation(_):
        row = ChatSession.get_by_id(session_id)
        row.model_source = "orchestration"
        row.save()
    return operation


@pytest.mark.anyio
@pytest.mark.parametrize("source", ["orchestration", "orchestration:second"])
async def test_orchestration_resolves_chain_per_turn(orchestration_env, monkeypatch, source):
    module, manager, project, calls, script = orchestration_env
    import main
    import agent_assistants.base as assistant_base

    script.append(ChainPick(engine_id="codex_sdk", provider_id="provider-b"))

    async def fake_invoke(*args, **kwargs):
        calls["invoke"].append(args[0])
        return "ok", [], "native-thread"

    monkeypatch.setattr(assistant_base, "invoke_engine", fake_invoke)
    session = module.create_session(project.id, engine="claude", provider_id="provider-a")
    await manager.run_db(project.id, lambda _: ChatSession.update(model_source=source).where(
        ChatSession.id == session["id"]).execute())

    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        response = await client.post(
            f"/api/chat-sessions/{session['id']}/chat",
            json={"project_id": project.id, "content": "hi"},
            headers={"Idempotency-Key": "orch-1"},
        )
        assert response.status_code == 200, response.text
        assert await _wait_turn(module, response.json()["turn_id"]) == "completed"

    assert calls["resolve"] == [None]
    assert calls["invoke"] == ["codex_sdk"]

    assert calls["source"] == source
    # The chain endpoint is never written back to the session record.
    def check(_):
        row = ChatSession.get_by_id(session["id"])
        assert row.engine == "claude"
        assert row.provider_id == "provider-a"

    await manager.run_db(project.id, check)


@pytest.mark.anyio
async def test_orchestration_degrades_on_quota_error(orchestration_env, monkeypatch):
    module, manager, project, calls, script = orchestration_env
    import main
    import agent_assistants.base as assistant_base

    script.append(ChainPick(engine_id="claude", provider_id="provider-a"))
    script.append(ChainPick(engine_id="codex_sdk", provider_id="provider-b"))

    attempts = []

    async def fake_invoke(*args, **kwargs):
        attempts.append(args[0])
        if len(attempts) == 1:
            raise RuntimeError("insufficient_quota: account exhausted")
        return "ok", [], "native-thread"

    monkeypatch.setattr(assistant_base, "invoke_engine", fake_invoke)
    session = module.create_session(project.id, engine="claude", provider_id="provider-a")
    await manager.run_db(project.id, _enable_orchestration(session["id"]))

    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        response = await client.post(
            f"/api/chat-sessions/{session['id']}/chat",
            json={"project_id": project.id, "content": "hi"},
            headers={"Idempotency-Key": "orch-2"},
        )
        assert response.status_code == 200, response.text
        assert await _wait_turn(module, response.json()["turn_id"]) == "completed"

    # First attempt on the chain head, second after the quota error.
    assert attempts == ["claude", "codex_sdk"]
    # The degrade walked forward from the failed entry.
    assert calls["resolve"][1] == ("claude", "provider-a")

    # A retry replaces the partial response in the same message.
    def check(_):
        messages = ChatMessage.select().where(
            ChatMessage.session == session["id"], ChatMessage.role == "assistant"
        ).order_by(ChatMessage.created_at)
        statuses = [m.status for m in messages]
        assert statuses == ["succeeded"]
        assert "succeeded" in statuses

    await manager.run_db(project.id, check)


@pytest.mark.anyio
async def test_orchestration_does_not_degrade_on_context_error(orchestration_env, monkeypatch):
    module, manager, project, calls, script = orchestration_env
    import main
    import agent_assistants.base as assistant_base

    script.append(ChainPick(engine_id="claude", provider_id="provider-a"))
    script.append(ChainPick(engine_id="codex_sdk", provider_id="provider-b"))

    attempts = []

    async def fake_invoke(*args, **kwargs):
        attempts.append(args[0])
        raise RuntimeError("This model's maximum context length is 200000 tokens")

    monkeypatch.setattr(assistant_base, "invoke_engine", fake_invoke)
    session = module.create_session(project.id, engine="claude", provider_id="provider-a")
    await manager.run_db(project.id, _enable_orchestration(session["id"]))

    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        response = await client.post(
            f"/api/chat-sessions/{session['id']}/chat",
            json={"project_id": project.id, "content": "hi"},
            headers={"Idempotency-Key": "orch-3"},
        )
        assert response.status_code == 200, response.text
        assert await _wait_turn(module, response.json()["turn_id"]) == "error"

    # Context overflow is not an endpoint problem: no degrade, no second pick.
    assert attempts == ["claude"]
    assert calls["resolve"] == [None]


@pytest.mark.anyio
async def test_fixed_mode_ignores_chain(orchestration_env, monkeypatch):
    module, manager, project, calls, script = orchestration_env
    import main
    import agent_assistants.base as assistant_base

    script.append(ChainPick(engine_id="codex_sdk", provider_id="provider-b"))

    async def fake_invoke(*args, **kwargs):
        calls["invoke"].append(args[0])
        return "ok", [], "native-thread"

    monkeypatch.setattr(assistant_base, "invoke_engine", fake_invoke)
    session = module.create_session(project.id, engine="claude", provider_id="provider-a")

    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        response = await client.post(
            f"/api/chat-sessions/{session['id']}/chat",
            json={"project_id": project.id, "content": "hi"},
            headers={"Idempotency-Key": "orch-4"},
        )
        assert response.status_code == 200, response.text
        assert await _wait_turn(module, response.json()["turn_id"]) == "completed"

    # Fixed sessions never resolve the chain.
    assert calls["resolve"] == []
    assert calls["invoke"] == ["claude"]


@pytest.mark.anyio
async def test_orchestration_switch_metadata_persists_and_exposes(orchestration_env, monkeypatch):
    module, manager, project, calls, script = orchestration_env
    import json
    import main
    import agent_assistants.base as assistant_base

    script.append(ChainPick(engine_id="claude", provider_id="provider-a"))
    script.append(ChainPick(engine_id="codex_sdk", provider_id="provider-b"))

    attempts = []

    async def fake_invoke(*args, **kwargs):
        attempts.append(args[0])
        if len(attempts) == 1:
            raise RuntimeError("insufficient_quota: account exhausted")
        return "ok", [], "native-thread"

    monkeypatch.setattr(assistant_base, "invoke_engine", fake_invoke)
    session = module.create_session(project.id, engine="claude", provider_id="provider-a")
    await manager.run_db(project.id, _enable_orchestration(session["id"]))

    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        response = await client.post(
            f"/api/chat-sessions/{session['id']}/chat",
            json={"project_id": project.id, "content": "hi"},
            headers={"Idempotency-Key": "orch-meta-1"},
        )
        assert response.status_code == 200, response.text
        assert await _wait_turn(module, response.json()["turn_id"]) == "completed"

        # The history view exposes orchestration metadata on the switched message.
        snapshot = await client.get(
            f"/api/chat-sessions/{session['id']}",
            params={"project_id": project.id},
        )
        assert snapshot.status_code == 200, snapshot.text
        messages = snapshot.json()["messages"]
        assisted = [m for m in messages if m.get("role") == "assistant" and m.get("status") == "succeeded"]
        assert assisted, "expected a succeeded assistant message"
        orchestration = assisted[-1].get("orchestration")
        assert orchestration and orchestration.get("authorized") is True
        switch = orchestration.get("switch")
        assert switch["from_engine"] == "claude"
        assert switch["from_provider"] == "provider-a"
        assert switch["to_engine"] == "codex_sdk"
        assert switch["to_provider"] == "provider-b"
        assert switch["reason"] == "quota"

    # The metadata is persisted on the message row itself.
    def check(_):
        row = ChatMessage.select().where(
            ChatMessage.session == session["id"],
            ChatMessage.role == "assistant",
            ChatMessage.engine == "codex_sdk",
        ).first()
        assert row is not None
        stored = json.loads(row.orchestration_json)
        assert stored["switch"]["to_engine"] == "codex_sdk"
        assert stored["switch"]["reason"] == "quota"

    await manager.run_db(project.id, check)

@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["fixed", "tool", "handoff"])
async def test_chain_second_turn_boundary(orchestration_env, monkeypatch, mode):
    import main
    import agent_assistants.base as base

    module, manager, project, calls, script = orchestration_env
    head = ChainPick("claude", "provider-a")
    script.extend([head] + ([] if mode == "fixed" else [head]) + [ChainPick("codex_sdk", "provider-b")])
    attempts = []

    async def invoke(*args, **kwargs):
        attempts.append(args)
        if len(attempts) == 2:
            if mode == "tool":
                await args[5](base.InternalEvent("tool_call", {"tool_call_id": "test", "title": "write"}))
            raise RuntimeError("insufficient_quota")
        return "previous answer", [], "native-thread"

    monkeypatch.setattr(base, "invoke_engine", invoke)
    sid = module.create_session(project.id, engine="claude", provider_id="provider-a")["id"]
    await manager.run_db(project.id, _enable_orchestration(sid))
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        for index in range(2):
            if index and mode == "fixed":
                await manager.run_db(project.id, lambda _: ChatSession.update(
                    model_source="fixed").where(ChatSession.id == sid).execute())
            result = await client.post(f"/api/chat-sessions/{sid}/chat",
                json={"project_id": project.id, "content": f"question {index}"},
                headers={"Idempotency-Key": f"boundary-{index}"})
            status = await _wait_turn(module, result.json()["turn_id"])
    if mode == "handoff":
        assert status == "completed" and len(attempts) == 3
        assert "handoffs.jsonl" in attempts[-1][3]
        assert attempts[-1][4] is None
        from pathlib import Path
        log = (Path(project.workstep_dir) / "event_logs" / sid / "handoffs.jsonl").read_text()
        assert "previous answer" in log and "handoff_consumed" in log
    else:
        assert len(attempts) == 2 and status != "completed"
        assert len(calls["resolve"]) == (1 if mode == "fixed" else 2)


@pytest.mark.anyio
async def test_chain_new_chat_default(orchestration_env, monkeypatch):
    from services import model_orchestration as service
    module, manager, project, *_ = orchestration_env
    monkeypatch.setattr(service, "_stored_config", lambda: {"enabled_default": True})
    monkeypatch.setattr(module, "_resolve_project_engine_models", lambda _: ("claude", "fixed-model", None))
    sid = module.create_session(project.id)["id"]
    assert await manager.run_db(project.id, lambda _: ChatSession.get_by_id(sid).model) is None
    assert await manager.run_db(project.id, lambda _: ChatSession.get_by_id(sid).model_source) == "orchestration"


@pytest.mark.anyio
async def test_plan_mode_uses_model_and_preserves_fixed_endpoint(orchestration_env, monkeypatch):
    import main
    import agent_assistants.base as base

    module, manager, project, calls, script = orchestration_env
    script.append(ChainPick("claude", "provider-a", model="primary", plan_model="planner"))
    sid = module.create_session(project.id, engine="claude", provider_id="provider-a")["id"]
    await manager.run_db(project.id, _enable_orchestration(sid))

    async def invoke(engine, model, *args, **kwargs):
        calls["invoke"].append((engine, model))
        return "ok", [], "native-thread"

    monkeypatch.setattr(base, "invoke_engine", invoke)
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        result = await client.post(f"/api/chat-sessions/{sid}/chat",
            json={"project_id": project.id, "content": "plan", "engine": "codex_sdk", "plan_mode": True},
            headers={"Idempotency-Key": "plan-mode"})
        assert result.status_code == 200, result.text
        assert await _wait_turn(module, result.json()["turn_id"]) == "completed"
    assert calls["invoke"] == [("claude", "planner")]
    assert await manager.run_db(project.id, lambda _: ChatSession.get_by_id(sid).engine) == "claude"
