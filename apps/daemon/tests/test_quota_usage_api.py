"""HTTP surface for the quota-usage breakdown.

Account quota is host-level, so this endpoint follows ``/api/statistics/system``
rather than the project-scoped ``/api/statistics/overview``.
"""
from datetime import timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from models import Message, Task
from models.fields import utc_now


def _same_day_base():
    """Yesterday at noon UTC.

    Minute offsets off a raw ``utc_now()`` straddle midnight whenever the suite
    happens to run near 00:00, splitting one account's samples across two days.
    Yesterday rather than today because the default range ends at the current
    instant, so today's noon would still be in the future before midday.
    """
    return (utc_now() - timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)


@pytest.fixture
async def quota_api(tmp_path, monkeypatch):
    """Real routes, one project, two stamped messages 60 minutes apart."""
    import api.statistics as statistics_api
    import services.project as project_service
    from services.config import config_store

    # The endpoint resolves the manager at call time; give it a private one so
    # projects left behind by other tests cannot inflate the counts.
    manager = project_service.ProjectManager()
    monkeypatch.setattr(statistics_api, "project_manager", manager)
    root = tmp_path / "project"
    root.mkdir()
    project = manager.init_project(root)

    config_store.set("providers", [
        {"id": "acc-1", "name": "WorkBuddy", "auth_kind": "codebuddy-workbuddy", "enabled": True},
    ])

    now = _same_day_base()

    def seed(_):
        Task.create(id="qt", title="Task", cwd=str(root), status="ready",
                    created_at=now, updated_at=now)
        for index, balance in enumerate((150.0, 137.5)):
            Message.create(
                id=f"qm{index}", task="qt", step_key="build", role="assistant",
                position=index + 1, run_status="succeeded", provider_id="acc-1",
                engine="codebuddy", quota_json=f'{{"channels":{{"c:credits":{balance}}}}}',
                created_at=now - timedelta(minutes=120 - index * 60),
            )

    await manager.run_db(project.id, seed)

    import main

    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        yield client


@pytest.mark.asyncio
async def test_host_can_read_quota_usage(quota_api):
    response = await quota_api.get("/api/statistics/quota-usage", params={"range": "30d"})
    assert response.status_code == 200
    body = response.json()
    assert body["sample_count"] == 2
    rows = [row for day in body["days"] for row in day["providers"]]
    assert [row["credits_used"] for row in rows] == [12.5]
    assert rows[0]["name"] == "WorkBuddy"


@pytest.mark.asyncio
async def test_unknown_range_is_a_client_error(quota_api):
    response = await quota_api.get("/api/statistics/quota-usage", params={"range": "nonsense"})
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_custom_range_without_bounds_is_a_client_error(quota_api):
    """A bare `custom` must not 200 an empty table — the caller forgot its bounds."""
    response = await quota_api.get("/api/statistics/quota-usage", params={"range": "custom"})
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_custom_range_with_bounds_is_accepted(quota_api):
    """A window that brackets both seeded samples must report them."""
    base = _same_day_base()
    response = await quota_api.get("/api/statistics/quota-usage", params={
        "range": "custom",
        "start": (base - timedelta(hours=3)).isoformat(),
        "end": (base + timedelta(hours=3)).isoformat(),
    })
    assert response.status_code == 200
    assert response.json()["sample_count"] == 2


@pytest.mark.asyncio
async def test_custom_range_outside_the_samples_reports_nothing(quota_api):
    base = _same_day_base()
    response = await quota_api.get("/api/statistics/quota-usage", params={
        "range": "custom",
        "start": (base + timedelta(days=1)).isoformat(),
        "end": (base + timedelta(days=2)).isoformat(),
    })
    assert response.status_code == 200
    assert response.json()["sample_count"] == 0


@pytest.mark.asyncio
async def test_unknown_timezone_is_a_client_error(quota_api):
    response = await quota_api.get(
        "/api/statistics/quota-usage", params={"range": "30d", "timezone": "Not/AZone"},
    )
    assert response.status_code == 422