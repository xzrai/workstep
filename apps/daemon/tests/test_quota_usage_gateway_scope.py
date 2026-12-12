"""Quota usage is host-level: a project-bound identity must not reach it.

``/api/statistics/overview`` is project-scoped, but account quota belongs to the
host, so this endpoint follows ``/api/statistics/system`` and denies project
identities. The shared protocol defaults to deny, so this also pins that the new
path was never accidentally allow-listed.
"""
import asyncio
import base64
import json

import pytest

from models import Message, Task
from models.fields import utc_now
from services.gateway_client.bridge import ManagedHttpBridge
from tests.test_api_contracts import api_context
from workstep_gateway_protocol import FrameType, ProxyFrame


@pytest.fixture
async def stamped_project(api_context, monkeypatch):
    import main

    client, tmp_path = api_context
    monkeypatch.setattr("api.statistics.project_manager", main.project_manager)

    directory = tmp_path / "quota-scope"
    directory.mkdir()
    response = await client.post("/api/project/init", json={"path": str(directory)})
    project_id = response.json()["id"]

    from datetime import timedelta

    now = utc_now()

    def seed(_):
        Task.create(id="t1", title="Task", cwd=str(directory), status="ready",
                    created_at=now, updated_at=now)
        Message.create(id="qscope", task="t1", step_key="build", role="assistant",
                       position=1, run_status="succeeded", provider_id="acc-1",
                       engine="codebuddy", quota_json='{"channels":{"c:credits":10.0}}',
                       created_at=now - timedelta(minutes=5))

    await main.project_manager.run_db(project_id, seed)
    monkeypatch.setattr(main.gateway_client, "managed_config", object())
    try:
        yield client, project_id
    finally:
        monkeypatch.setattr(main.gateway_client, "managed_config", None)


async def _bridge_request(app, project_id, path="/api/statistics/quota-usage"):
    frames = []

    async def capture(frame):
        frames.append(frame)

    bridge = ManagedHttpBridge(app, "quota", {
        "method": "GET", "path": path, "query": "", "headers": [],
        "user_id": "worker", "username": "worker", "project_id": project_id,
        "access_level": "read",
    }, capture, "device-1")
    bridge.start_task()
    await bridge.feed(ProxyFrame(stream_id="quota", type=FrameType.http_request,
                                 payload={"phase": "end"}))
    await asyncio.wait_for(bridge._task, timeout=5)
    return frames


@pytest.mark.anyio
async def test_project_identity_is_denied_quota_usage(stamped_project, monkeypatch):
    import main

    _client, project_id = stamped_project
    frames = await _bridge_request(main.app, project_id)
    assert frames[0].payload["status"] == 403
