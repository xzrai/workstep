"""Exercise the roundtable assistant's real Tau transport without a live supplier."""

import json

import httpx
import pytest

from services.project import ProjectManager
from streaming.bus import EventBus


@pytest.mark.asyncio
async def test_roundtable_budget_allows_local_tools_with_the_same_request_limit():
    from engines.tau import TauRoundtableBudget

    budget = TauRoundtableBudget()
    payload = {"store": False, "max_output_tokens": 10, "tools": [{"type": "function", "name": "read"}]}
    await budget.check_request(httpx.Request("POST", "https://roundtable.invalid", json=payload))
    assert budget.tau_requests == 1
    with pytest.raises(RuntimeError, match="local history"):
        await budget.check_request(httpx.Request("POST", "https://roundtable.invalid", json={
            **payload, "previous_response_id": "remote-history",
        }))


@pytest.mark.asyncio
async def test_roundtable_runtime_transmits_role_and_parses_structured_result(tmp_path, monkeypatch):
    pytest.importorskip("tau_agent", reason="Tau SDK is installed separately")
    from agent_assistants.roundtable_model import RoundtableModelRuntime
    from agent_assistants.roundtable_store import native_directory
    from engines.core.base import ProviderRuntimeConfig
    from engines.tau import TauEngine, TauRoundtableBudget
    from tau_ai import http

    manager = ProjectManager()
    project = manager.init_project(tmp_path / "project")
    bus = EventBus()
    runtime = RoundtableModelRuntime(bus, manager)
    monkeypatch.setattr(TauEngine, "session_path", lambda *_: pytest.fail("Roundtable used global Tau storage"))
    monkeypatch.setattr(TauEngine, "resolve_provider_runtime", lambda self, **_: ProviderRuntimeConfig(
        model="synthetic-model", protocol="openai_responses",
        env={"TAU_WORKSTEP_API_KEY": "test", "TAU_WORKSTEP_BASE_URL": "https://roundtable.invalid/v1"},
    ))
    sent = []
    reply = {"action": "discuss", "content": "The reviewer will check recovery.", "topic": "Archive", "assignments": [
        {"name": "Reviewer", "role": "QA", "task": "Check recovery", "depends_on": []},
    ]}

    def provider(request):
        sent.append(json.loads(request.content))
        events = [
            {"type": "response.output_text.delta", "delta": json.dumps(reply)},
            {"type": "response.completed", "response": {"status": "completed", "output": []}},
        ]
        return httpx.Response(200, text="".join(f"data: {json.dumps(event)}\n\n" for event in events),
                              headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(http, "create_async_client", lambda **kwargs: httpx.AsyncClient(
        transport=httpx.MockTransport(provider), **kwargs,
    ))
    budget = TauRoundtableBudget()
    try:
        result = await runtime.model_turn(
            project.id, "roundtable", {"id": "host", "role": "Moderator",
             "permission_mode": 'native-permissions:v1:{"engine":"tau","values":{"permission_mode":"ask"}}',
             "prompt": "Discuss archive behavior."},
            "Review desktop archive behavior.", {"topic": None}, budget, "host",
        )
        assert result["assignments"] == reply["assignments"]
        captured = result["_message_details"]["prompt"]
        assert "### 独立指令（system）" in captured
        assert "<member_prompt>\nDiscuss archive behavior.\n</member_prompt>" in captured
        assert "### 正文（user）" in captured
        assert captured.index("</member_prompt>") < captured.index("<roundtable_rules>") < captured.index("### 正文（user）")
        assert "Review desktop archive behavior." in captured
        assert len(sent) == budget.requests == 1
        assert sent[0].get("tools")
        assert "Inspect project context read-only when needed" in captured
        assert "Discuss archive behavior." in str(sent[0])
        assert "Review desktop archive behavior." in str(sent[0]["input"])
        assert (native_directory(project, "roundtable") / f"{result['_native_id']}.jsonl").is_file()
    finally:
        await runtime.shutdown()
        await bus.close()
        manager.close_all()
