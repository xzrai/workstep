"""Debug tasks exercise the existing runtime from an explicit artifact round."""

import asyncio
import threading
from pathlib import Path

import pytest

from tests.test_api_contracts import api_context, _create_test_workflow


DRAFT = {
    "nodes": [
        {"id": 1, "type": "a", "title": "A", "outputs": [{"name": "plan", "type": "Markdown"}]},
        {"id": 2, "type": "b", "title": "B", "inputs": [{"name": "plan"}], "prompt": "Use the plan."},
    ],
    "connections": [{"from": 1, "to": 2, "fromPort": 0, "toPort": 0, "kind": "solid"}],
}


@pytest.mark.anyio
async def test_debug_start_checks_creation_before_writing(api_context, monkeypatch):
    import main
    from services.gateway_client.identity import ManagedActor

    client, directory = api_context
    project = directory / "debug-access"
    project.mkdir()
    pid = (await client.post("/api/project/init", json={"path": str(project)})).json()["id"]
    workflow = await _create_test_workflow(client, pid)
    gateway = main.gateway_client
    monkeypatch.setattr(gateway, "managed_config", object())
    monkeypatch.setattr(gateway.policy_cache, "current", None)
    session = gateway.local_sessions.create(ManagedActor("guest", "Guest", "device", "app", 0))
    headers = {"X-WorkStep-Local-Session": session}
    endpoint = f"/api/workflow-debug/{workflow['id']}"
    response = await client.post(endpoint + "/start", params={"project_id": pid}, headers=headers,
                                 json={"workflow": DRAFT, "title": "Debug", "step_key": "a"})
    assert response.status_code == 403
    history = await client.get(endpoint, params={"project_id": pid}, headers=headers)
    assert history.json()["workflow_id"] is None


@pytest.mark.anyio
async def test_debug_history_slow_database_read_keeps_health_responsive(api_context, monkeypatch):
    from api import workflow_debug

    client, tmp_path = api_context
    directory = tmp_path / 'debug-history-canary'
    directory.mkdir()
    pid = (await client.post('/api/project/init', json={'path': str(directory)})).json()['id']
    await _create_test_workflow(client, pid)
    source = (await client.get('/api/workflow/list', params={'project_id': pid})).json()['workflows'][0]['id']
    entered, release = threading.Event(), threading.Event()
    original = workflow_debug.debug_records

    def slow_records(source_id):
        assert threading.current_thread() is not threading.main_thread()
        entered.set()
        assert release.wait(3), 'test must release the isolated database read'
        return original(source_id)

    monkeypatch.setattr(workflow_debug, 'debug_records', slow_records)
    pending = asyncio.create_task(client.get(f'/api/workflow-debug/{source}', params={'project_id': pid}))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        assert not pending.done()
        health = await asyncio.wait_for(client.get('/api/health'), .2)
        assert health.status_code == 200
        assert not pending.done(), 'health must complete before the database read is released'
    finally:
        release.set()
        response = await pending
    assert response.status_code == 200
    assert response.json() == {'workflow_id': None, 'workflow': None, 'tasks': []}


@pytest.mark.anyio
async def test_debug_starts_from_sample_and_keeps_normal_lists_clean(api_context, monkeypatch):
    import main
    from models import StepRun
    from services import task_runner
    from tests.test_pipeline import PipelineFakeEngine

    client, tmp_path = api_context
    directory = tmp_path / "debug-flow"
    directory.mkdir()
    pid = (await client.post("/api/project/init", json={"path": str(directory)})).json()["id"]
    await _create_test_workflow(client, pid)
    params = {"project_id": pid}
    formal = (await client.get("/api/workflow/list", params=params)).json()["workflows"][0]["id"]
    endpoint = f"/api/workflow-debug/{formal}"
    launch = {"workflow": DRAFT, "title": "Unique debug title", "description": "Testing B",
              "step_key": "b", "samples": [{"step_key": "a", "port": 0, "content": "# A sample"}]}
    seen = []

    class Engine(PipelineFakeEngine):
        async def spawn(self, prompt, cwd, **kwargs):
            seen.append((prompt, cwd))
            async for event in super().spawn(prompt, cwd, **kwargs):
                yield event

    monkeypatch.setattr(task_runner, "create_engine", lambda *_: Engine())
    missing = await client.post(endpoint + "/start", params=params, json={**launch, "samples": []})
    assert missing.status_code == 422
    assert (await client.get(endpoint, params=params)).json()["workflow_id"] is None
    result = await client.post(endpoint + "/start", params=params, json=launch)
    assert result.status_code == 200, result.text
    record = result.json()
    assert record["workflow_id"] != formal
    task_id = record["id"]

    async def wait_task():
        for _ in range(100):
            runs = await main.project_manager.run_db(pid, lambda _: list(
                StepRun.select().where(StepRun.step_key == "b").dicts()
            ))
            if runs and runs[-1]["input_snapshot_json"]:
                return runs[-1]["input_snapshot_json"]
            await asyncio.sleep(.02)
        pytest.fail("B did not resolve its input")

    import json
    snapshot = json.loads(await wait_task())
    artifact = Path(snapshot["ports"][0]["sources"][0]["path"])
    assert artifact.read_text() == "# A sample"
    assert artifact.parts[-3] == "a"
    assert main.project_manager.get_project_by_id(pid).default_workflow()["id"] == formal
    assert [item["id"] for item in (await client.get("/api/workflow/list", params=params)).json()["workflows"]] == [formal]
    assert (await client.get("/api/task/list", params=params)).json()["tasks"] == []
    history = await client.get(endpoint, params=params)
    assert [item["id"] for item in history.json()["tasks"]] == [task_id]
    for _ in range(100):
        if seen:
            break
        await asyncio.sleep(.02)
    assert seen and "plan.md" in seen[0][0]
    assert not await main.project_manager.run_db(
        pid, lambda _: StepRun.select().where(StepRun.step_key == "a").exists(),
    )
    stop = await client.post(f"{endpoint}/tasks/{task_id}/stop", params=params)
    assert stop.status_code == 200, stop.text
    restarted = await client.post(f"{endpoint}/tasks/{task_id}/restart", params=params, json={
        "step_key": "b", "instruction": "Use the previous plan.",
    })
    assert restarted.status_code == 200, restarted.text
    await client.post(f"{endpoint}/tasks/{task_id}/stop", params=params)
    changed = {**DRAFT, "nodes": [
        {**DRAFT["nodes"][0], "outputs": [{"name": "new-plan", "type": "Markdown"}]}, DRAFT["nodes"][1],
    ]}
    saved = await client.put(endpoint + "/configuration", params=params, json={"workflow": changed})
    assert saved.status_code == 200, saved.text
    blocked = await client.post(f"{endpoint}/tasks/{task_id}/restart", params=params, json={"step_key": "b"})
    assert blocked.status_code == 422
    assert artifact.is_file(), "Incompatible historical artifacts remain readable"
    response = await client.delete(endpoint, params=params)
    assert response.status_code == 200, response.text
    assert not artifact.exists()
    second = (await client.post(endpoint + "/start", params=params, json=launch)).json()
    assert second["workflow_id"] == record["workflow_id"]
    assert second["id"] != task_id
    await client.delete(endpoint, params=params)
