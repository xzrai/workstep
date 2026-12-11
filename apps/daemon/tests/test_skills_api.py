import asyncio
from pathlib import Path
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

import api.skills as skills_api
from services.skill_center import SkillCenter


@pytest.mark.asyncio
async def test_slow_skill_scan_does_not_block_other_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = SimpleNamespace(id="p1", name="Demo", path=tmp_path / "project")
    _write_skill(project.path / ".agents/skills/video", "video")
    center = SkillCenter(source_roots={"agents": tmp_path / "home/skills"})
    manager = SimpleNamespace(get_project_by_id=lambda _project_id: project)
    original_discover = center._discover_root

    def slow_discover(source, root):
        if source == "project":
            time.sleep(0.25)
        return original_discover(source, root)

    monkeypatch.setattr(center, "_discover_root", slow_discover)
    monkeypatch.setattr(skills_api, "project_manager", manager)
    monkeypatch.setattr(skills_api, "skill_center", center)
    app = FastAPI()
    app.include_router(skills_api.router)

    @app.get("/health")
    async def health():
        return {"ok": True}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        started = time.perf_counter()
        listing = asyncio.create_task(client.get("/api/skills", params={"project_id": "p1"}))
        await asyncio.sleep(0.02)
        health_response = await client.get("/health")
        elapsed = time.perf_counter() - started
        listed = await listing

    assert health_response.status_code == 200
    assert listed.status_code == 200
    assert listed.json()["skills"][0]["source"] == "project"
    assert elapsed < 0.15


def _write_skill(root: Path, name: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {name} description\n---\n",
        encoding="utf-8",
    )


@pytest.mark.asyncio
async def test_skill_api_lists_toggles_and_rejects_unknown_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = SimpleNamespace(id="p1", name="Demo", path=tmp_path / "project")
    source = tmp_path / "home" / ".agents" / "skills"
    _write_skill(source / "review", "review")
    _write_skill(source / "research", "research")
    center = SkillCenter(source_roots={"agents": source})
    manager = SimpleNamespace(
        get_project_by_id=lambda project_id: project if project_id == "p1" else None
    )
    monkeypatch.setattr(skills_api, "project_manager", manager)
    monkeypatch.setattr(skills_api, "skill_center", center)
    app = FastAPI()
    app.include_router(skills_api.router)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        listed = await client.get("/api/skills", params={"project_id": "p1"})
        assert listed.status_code == 200
        skill = listed.json()["skills"][0]
        assert skill["enabled"] is False

        toggled = await client.put(
            "/api/skills/projects/p1",
            json={"skill_id": skill["skill_id"], "enabled": True},
        )
        assert toggled.status_code == 200
        assert toggled.json()["skills"][0]["enabled"] is True

        skill_ids = [item["skill_id"] for item in listed.json()["skills"]]
        batch = await client.put(
            "/api/skills/projects/p1/batch",
            json={"skill_ids": skill_ids, "enabled": True},
        )
        assert batch.status_code == 200
        assert all(item["enabled"] for item in batch.json()["skills"])

        rescanned = await client.post("/api/skills/rescan", params={"project_id": "p1"})
        assert rescanned.status_code == 200
        assert rescanned.json()["skills"][0]["sync_status"] == "synced"

        missing = await client.get("/api/skills", params={"project_id": "missing"})
        assert missing.status_code == 404
        no_project = await client.get("/api/skills")
        assert no_project.status_code == 400


@pytest.mark.asyncio
async def test_api_rescans_and_enables_only_the_selected_projects_local_skills(tmp_path, monkeypatch):
    project = SimpleNamespace(id="p1", name="Demo", path=tmp_path / "project")
    other = SimpleNamespace(id="p2", name="Other", path=tmp_path / "other")
    center = SkillCenter(source_roots={"agents": tmp_path / "home/skills"})
    manager = SimpleNamespace(get_project_by_id=lambda key: {"p1": project, "p2": other}.get(key))
    monkeypatch.setattr(skills_api, "project_manager", manager)
    monkeypatch.setattr(skills_api, "skill_center", center)
    app = FastAPI()
    app.include_router(skills_api.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/api/skills", params={"project_id": "p1"})).json()["skills"] == []
        _write_skill(project.path / ".agents/skills/video", "video")
        scanned = await client.post("/api/skills/rescan", params={"project_id": "p1"})
        skill = scanned.json()["skills"][0]
        assert skill["source"] == "project" and not skill["enabled"]
        assert (await client.get("/api/skills", params={"project_id": "p2"})).json()["skills"] == []
        response = await client.put("/api/skills/projects/p1", json={"skill_id": skill["skill_id"], "enabled": True})
        assert response.status_code == 200
        assert response.json()["skills"][0]["enabled"]
        assert (project.path / ".agents/skills/video/SKILL.md").is_file()
