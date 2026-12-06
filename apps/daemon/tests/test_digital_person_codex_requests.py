"""Observe model inputs produced by the installed Codex app-server and SDK."""

import asyncio
import json
import shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from tests.test_chat_session import chat_module, _wait_turn
from tests.test_chat_role_binding import project_send


@pytest_asyncio.fixture
async def responses_peer():
    peer = SimpleNamespace(used=20_000, requests=[])

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            peer.requests.append((self.path, payload))
            response_id = f"resp_{len(peer.requests)}"
            if self.path.endswith("/compact"):
                item = {"type": "compaction", "encrypted_content": "synthetic-compaction"}
                self.reply("application/json", json.dumps({"id": response_id, "output": [item]}))
                return
            usage = {"input_tokens": peer.used - 1, "output_tokens": 1, "total_tokens": peer.used,
                     "input_tokens_details": {"cached_tokens": 0},
                     "output_tokens_details": {"reasoning_tokens": 0}}
            item = {"id": f"msg_{response_id}", "type": "message", "role": "assistant",
                    "status": "completed", "content": [{"type": "output_text", "text": "Offline reply", "annotations": []}]}
            response = {"id": response_id, "object": "response", "model": "gpt-5.4", "status": "completed",
                        "output": [item], "usage": usage}
            events = [
                {"type": "response.created", "response": {**response, "status": "in_progress", "output": []}},
                {"type": "response.output_item.added", "output_index": 0, "item": {**item, "content": []}},
                {"type": "response.output_text.delta", "output_index": 0, "content_index": 0, "delta": "Offline reply"},
                {"type": "response.output_item.done", "output_index": 0, "item": item},
                {"type": "response.completed", "response": response},
            ]
            self.reply("text/event-stream", "".join(
                f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events
            ))

        def reply(self, content_type, content):
            body = content.encode()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    peer.url = f"http://127.0.0.1:{server.server_port}/v1"
    try:
        yield peer
    finally:
        await asyncio.to_thread(server.shutdown)
        server.server_close()
        await asyncio.to_thread(thread.join)


@pytest.mark.asyncio
@pytest.mark.timeout(40)
async def test_codex_requests_replace_standing_memory_and_refresh_same_thread(chat_module, responses_peer, tmp_path, monkeypatch):
    import main
    from api.digital_person import router
    from agent_assistants.session_state import PROVIDER_HANDOFF_REQUIRED
    from engines.codex_sdk import CodexSDKEngine
    from engines.codex_sdk_clients import CodexClientPool
    from engines.core.base import ProviderRuntimeConfig
    from services import customization_workspace, digital_person
    from services.digital_person_runtime import read_state, write_state

    binary = shutil.which("codex")
    if not binary:
        pytest.skip("Codex app-server binary required")
    sdk = pytest.importorskip("openai_codex")
    from openai_codex.generated.v2_all import ThreadGoalGetResponse, ThreadGoalStatus

    module, bus, manager, project, store = chat_module
    codex_home = tmp_path / "isolated-codex"
    codex_home.mkdir()
    def select_provider(name):
        (codex_home / "config.toml").write_text(
            f'model_provider="{name}"\nmodel_context_window=100000\n'
            'model_auto_compact_token_limit=95000\nweb_search="disabled"\n'
            f'[model_providers.primary]\nname="Primary"\nbase_url="{responses_peer.url}"\nwire_api="responses"\n'
            f'[model_providers.alternate]\nname="Alternate"\nbase_url="{responses_peer.url}/alternate"\nwire_api="responses"\n',
        )

    select_provider("primary")
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setattr(digital_person, "config_store", store)
    monkeypatch.setattr(main, "event_bus", bus)
    monkeypatch.setattr(customization_workspace, "is_default_workspace", lambda p: p.id == project.id)
    for owner in ("agent_assistants.base", "agent_assistants.chat_session", "agent_assistants.chat_roles"):
        monkeypatch.setattr(f"{owner}.create_engine", lambda _: CodexSDKEngine())
    pool = CodexClientPool(keep_warm=False)
    monkeypatch.setattr("engines.codex_sdk.get_codex_client_pool", lambda: pool)
    monkeypatch.setattr(CodexSDKEngine, "get_binary_override", staticmethod(lambda: binary))
    monkeypatch.setattr(CodexSDKEngine, "project_skills", lambda *args: [])
    monkeypatch.setattr("services.skill_runtime.prepare_codex_skills", lambda *args: ([], "skills=[]"))
    monkeypatch.setattr("engines.codex_sdk.config_store.get_codex_sdk_config", lambda: {
        "sandbox": "read-only", "approval_mode": "", "model_reasoning_effort": "",
    })
    monkeypatch.setattr(CodexSDKEngine, "resolve_provider_runtime", lambda *args, **kwargs: ProviderRuntimeConfig(model="gpt-5.4"))
    digital_person.save_profile(digital_person.DigitalPersonProfile(enabled=True, standing_agreements="seed-memory-7339"))
    sid = module.create_session(project.id, engine="codex_sdk")["id"]

    def register(_):
        state = read_state(project.id)
        state["main_session_id"] = sid
        write_state(project.id, state)

    await manager.run_db(project.id, register)
    app = FastAPI()
    app.include_router(router)
    path = "/api/digital-person/standing-memory"

    async def turn(key, used=20_000):
        responses_peer.used = used
        before = len(responses_peer.requests)
        accepted = await project_send(module, project, sid, key)
        assert await _wait_turn(module, accepted.turn_id, timeout=15) == "completed", module.get_session(project.id, sid)["messages"][-1]
        (_, payload), = responses_peer.requests[before:]
        detail = module.get_session(project.id, sid)
        snapshots = [event["data"] for event in detail["messages"][-1]["events"]
                     if event["type"] == "usage_update" and event["data"].get("context_snapshot")]
        assert snapshots and snapshots[-1]["used"] == used
        return detail["engine_session_id"], json.dumps(payload), snapshots[-1]["size"]

    async def submit(prompt, key, **options):
        accepted = await manager.run_db(project.id, lambda _: module.submit_message(
            project.id, sid, prompt, key, schedule=False, **options,
        ))
        module.start_queued_turn(accepted.turn_id)
        status = await _wait_turn(module, accepted.turn_id, timeout=15)
        return status, module.get_session(project.id, sid)


    try:
        async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
            first, initial, _ = await turn("early-dialogue-277")
            assert "seed-memory-7339" in initial
            assert (await client.post(path, json={"rule": "appended-memory-471"})).json()["added"]
            appended, prompt, _ = await turn("append")
            assert appended != first and "seed-memory-7339" in prompt and "appended-memory-471" in prompt
            assert "early-dialogue-277" in prompt

            lease = pool._entries[(str(project.path), appended)]
            goal = await lease.client._client.thread_goal_set(
                appended, objective="Existing native goal", status=ThreadGoalStatus.paused,
            )
            assert goal.goal.objective == "Existing native goal"
            assert (await submit("/goal status", "current-goal"))[0] == "completed"

            assert (await client.put(path, json={"standing_agreements": "replacement-memory-951"})).status_code == 200
            request_count = len(responses_peer.requests)
            for command in ("/compact", "/goal status", "/goal pause", "/goal resume", "/goal clear", "/goal new target"):
                status, detail = await submit(command, f"stale-{command}")
                assert status == "error"
                assert "refresh the context" in detail["messages"][-1]["content"]
                assert detail["engine_session_id"] == appended
                assert len(responses_peer.requests) == request_count
            status, detail = await submit("start a new target", "stale-goal-mode", goal_mode=True)
            assert status == "error" and "refresh the context" in detail["messages"][-1]["content"]
            assert len(responses_peer.requests) == request_count
            goal = await lease.client._client.request(
                "thread/goal/get", {"threadId": appended}, response_model=ThreadGoalGetResponse,
            )
            assert goal.goal.objective == "Existing native goal"
            assert goal.goal.status == ThreadGoalStatus.paused

            select_provider("alternate")
            status, detail = await submit("continue with previous context", "wrong-provider")
            assert status == "error"
            assert PROVIDER_HANDOFF_REQUIRED in detail["messages"][-1]["content"]
            assert not detail["provider_id"] and detail["engine_session_id"] == appended
            assert len(responses_peer.requests) == request_count

            select_provider("primary")
            with monkeypatch.context() as patch:
                async def unreadable_thread(*args, **kwargs):
                    raise OSError("native provider binding unavailable")

                patch.setattr(sdk.AsyncThread, "read", unreadable_thread)
                status, detail = await submit("continue with unknown binding", "provider-unverified")
                assert status == "error"
                assert PROVIDER_HANDOFF_REQUIRED in detail["messages"][-1]["content"]
                assert detail["engine_session_id"] == appended
                assert len(responses_peer.requests) == request_count

            replaced, prompt, _ = await turn("replace")
            assert replaced != appended and "replacement-memory-951" in prompt
            assert "seed-memory-7339" not in prompt and "appended-memory-471" not in prompt

            assert (await client.put(path, json={"standing_agreements": ""})).status_code == 200
            cleared, prompt, _ = await turn("clear")
            assert cleared != replaced
            assert all(value not in prompt for value in ("seed-memory-7339", "appended-memory-471", "replacement-memory-951"))

            assert (await client.put(path, json={"standing_agreements": "threshold-memory-218"})).status_code == 200
            active, initial, window = await turn("reseed")
            threshold = (window * 3 + 4) // 5
            below, prompt, _ = await turn("below", threshold - 1)
            assert below == active and prompt.count("threshold-memory-218") == 1
            at_threshold, prompt, _ = await turn("hit", threshold)
            assert at_threshold == active
            assert prompt.count("threshold-memory-218") == initial.count("threshold-memory-218") == 1
            refreshed, prompt, _ = await turn("refresh", 65_000)
            assert refreshed == active and prompt.count("threshold-memory-218") == 2
            still_high, prompt, _ = await turn("stay-high", 67_000)
            assert still_high == active and prompt.count("threshold-memory-218") == 2

            request_count = len(responses_peer.requests)
            status, detail = await submit("/compact", "compact-1")
            assert status == "completed"
            assert len(responses_peer.requests) > request_count
            latest_message = detail["messages"][-1]
            assert any(event["type"] == "compacted" for event in latest_message["events"])
            after_compaction, prompt, _ = await turn("after-compaction", threshold - 1)
            assert after_compaction == active and "threshold-memory-218" in prompt
            _, before, _ = await turn("hit-again", threshold)
            after_reset, prompt, _ = await turn("refresh-again", 65_000)
            assert after_reset == active and prompt.count("threshold-memory-218") == before.count("threshold-memory-218") + 1
    finally:
        await pool.close()
