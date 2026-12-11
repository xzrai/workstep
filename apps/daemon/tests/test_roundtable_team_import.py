"""Expert teams become independent, persisted roundtable participants."""
import asyncio
import json
import threading

import pytest

from tests.test_roundtable_integration import create, route, snapshot, successful, send, wait_for_round, roundtable_api  # noqa: F401


@pytest.fixture
async def expert_team(tmp_path, monkeypatch):
    import services.role_center as assets
    from schemas.role_center import RoleWrite, TeamWrite

    center = assets.RoleCenter(tmp_path / "roles")
    monkeypatch.setattr(assets, "role_center", center)

    def seed():
        roles = [center.save_role(RoleWrite(name=name, category="engineering", prompt=f"{name}专业要求。\n" * 200))
                 for name in ("架构师", "实现", "核验")]
        team = center.save_team(TeamWrite(name="交付专家团", prompt="先核实，再实现，最后验收。", members=[
            {"role_id": role["id"], "duty": f"负责{name}"}
            for role, name in zip(roles, ("架构", "实现", "验收"))
        ]))
        return team, roles

    team, roles = await asyncio.to_thread(seed)
    return center, team, roles


@pytest.mark.anyio
async def test_expert_team_import_creates_working_members_and_preserves_coordinator(roundtable_api, expert_team, monkeypatch):
    import main

    client, project, _ = roundtable_api
    _, team, roles = expert_team
    session = await create(client, project, kind="roundtable")
    before = await snapshot(client, project, session)
    host = before["members"][0]
    state = successful(await client.post(f"{route(session)}/members/from-team", json={
        "project_id": project.id, "team_id": team["id"],
    }))
    assert state["members"][0] == host
    members = state["members"][1:]
    assert [item["name"] for item in members] == [item["name"] for item in roles]
    assert len({item["id"] for item in members}) == 3
    assert state["created_member_ids"] == [item["id"] for item in members]
    assert state["messages"] == before["messages"] and state["rounds"] == []
    for member, role, duty in zip(members, roles, team["members"]):
        assert role["prompt"] in member["prompt"]
        assert duty["duty"] in member["prompt"] and team["prompt"] in member["prompt"]
        assert member["role"] == duty["duty"]
        assert "<role_prompt>\n" in member["prompt"]
        assert member["engine"] == host["engine"] and member["model"] == host["model"]
        assert member["enabled"] and member["can_delete"] and member["avatar_shape"] and member["avatar_color"]
    assert (await snapshot(client, project, session))["members"] == state["members"]

    async def model(_project, _session, member, _instruction, _materials, _budget, stage):
        assert stage == "member" and member["id"] == members[0]["id"]
        return {"content": "已完成架构核对。"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    successful(await client.post(f"{route(session)}/messages", headers={"Idempotency-Key": "imported-member"}, json={
        "project_id": project.id, "target_agent_id": members[0]["id"], "content": "核对架构", "immediate": True,
    }))
    async with asyncio.timeout(3):
        while not any(item["content"] == "已完成架构核对。" for item in (await snapshot(client, project, session))["messages"]):
            await asyncio.sleep(.01)


@pytest.mark.anyio
async def test_expert_team_duplicate_is_persisted_even_after_member_rename(roundtable_api, expert_team):
    client, project, _ = roundtable_api
    _, team, _ = expert_team
    session = await create(client, project, kind="roundtable")
    payload = {"project_id": project.id, "team_id": team["id"]}
    imported = successful(await client.post(f"{route(session)}/members/from-team", json=payload))
    for index, member in enumerate(imported["members"][1:]):
        successful(await client.patch(f"{route(session)}/members/{member['id']}", json={
            "project_id": project.id, "version": member["version"], "name": f"Renamed {index}",
        }))
    before = await snapshot(client, project, session)
    response = await client.post(f"{route(session)}/members/from-team", json=payload)
    assert response.status_code == 409 and response.json()["detail"] == "Roundtable expert team already imported"
    assert (await snapshot(client, project, session))["members"] == before["members"]


@pytest.mark.anyio
@pytest.mark.parametrize("failure", ["duplicate", "capacity", "missing_role", "long_name", "long_prompt", "archived", "other_project"])
async def test_expert_team_import_is_atomic(roundtable_api, expert_team, failure):
    client, project, other = roundtable_api
    center, team, roles = expert_team
    session = await create(client, project, kind="roundtable")
    if failure == "duplicate":
        successful(await client.post(f"{route(session)}/members", json={"project_id": project.id, "name": roles[-1]["name"]}))
    elif failure == "capacity":
        for index in range(9):
            successful(await client.post(f"{route(session)}/members", json={"project_id": project.id, "name": f"Existing {index}"}))
    elif failure == "missing_role":
        await asyncio.to_thread((center.root / "roles" / f"{roles[-1]['id']}.json").unlink)
    elif failure in {"long_name", "long_prompt"}:
        from schemas.role_center import RoleWrite
        role = roles[-1]
        update = {key: role[key] for key in ("name", "category", "prompt", "description")}
        update["name" if failure == "long_name" else "prompt"] = "x" * (41 if failure == "long_name" else 200_000)
        await asyncio.to_thread(center.save_role, RoleWrite(**update, expected_revision=role["revision"]), role["id"])
    elif failure == "archived":
        successful(await client.patch(f"/api/chat-sessions/{session}/archive", json={"project_id": project.id, "archived": True}))
    before = await snapshot(client, project, session)
    response = await client.post(f"{route(session)}/members/from-team", json={
        "project_id": other.id if failure == "other_project" else project.id, "team_id": team["id"],
    })
    assert response.status_code in {400, 403, 404, 409}, response.text
    assert (await snapshot(client, project, session))["members"] == before["members"]


@pytest.mark.anyio
@pytest.mark.parametrize("slow_part", ["disk", "sql"])
async def test_expert_team_import_does_not_block_health(roundtable_api, expert_team, monkeypatch, slow_part):
    client, project, _ = roundtable_api
    center, team, _ = expert_team
    session = await create(client, project, kind="roundtable")
    entered, release = threading.Event(), threading.Event()
    if slow_part == "disk":
        original = center.get_team

        def slow(*args):
            entered.set()
            release.wait(2)
            return original(*args)

        monkeypatch.setattr(center, "get_team", slow)
    else:
        original = project.db.execute_sql

        def slow(sql, *args, **kwargs):
            if not entered.is_set() and '"chat_sessions"' in sql:
                entered.set()
                release.wait(2)
            return original(sql, *args, **kwargs)

        monkeypatch.setattr(project.db, "execute_sql", slow)
    pending = asyncio.create_task(client.post(f"{route(session)}/members/from-team", json={"project_id": project.id, "team_id": team["id"]}))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        assert (await asyncio.wait_for(client.get("/api/health"), .25)).status_code == 200
        assert not pending.done()
    finally:
        release.set()
        successful(await pending)


@pytest.mark.anyio
async def test_expert_team_import_rejects_project_scoped_identity(roundtable_api, expert_team):
    from services.remote_access import ActorSnapshot, actor_context

    client, project, _ = roundtable_api
    _, team, _ = expert_team
    session = await create(client, project, kind="roundtable")
    actor = ActorSnapshot("editor", "Editor", "device", "Device", "managed", project_id=project.id, access_level="edit")
    with actor_context(actor):
        response = await client.post(f"{route(session)}/members/from-team", json={"project_id": project.id, "team_id": team["id"]})
    assert response.status_code == 403
    assert len((await snapshot(client, project, session))["members"]) == 1


@pytest.mark.anyio
async def test_concurrent_expert_team_import_creates_only_one_team(roundtable_api, expert_team):
    client, project, _ = roundtable_api
    _, team, _ = expert_team
    session = await create(client, project, kind="roundtable")
    responses = await asyncio.gather(*(client.post(f"{route(session)}/members/from-team", json={
        "project_id": project.id, "team_id": team["id"],
    }) for _ in range(2)))
    assert sorted(response.status_code for response in responses) == [200, 409]
    assert len((await snapshot(client, project, session))["members"]) == 4


@pytest.mark.anyio
async def test_failed_team_import_can_be_retried_after_conflict_is_removed(roundtable_api, expert_team):
    client, project, _ = roundtable_api
    _, team, roles = expert_team
    session = await create(client, project, kind="roundtable")
    state = successful(await client.post(f"{route(session)}/members", json={"project_id": project.id, "name": roles[-1]["name"]}))
    existing = state["members"][-1]
    payload = {"project_id": project.id, "team_id": team["id"]}
    assert (await client.post(f"{route(session)}/members/from-team", json=payload)).status_code == 400
    successful(await client.delete(f"{route(session)}/members/{existing['id']}", params={"project_id": project.id}))
    assert len(successful(await client.post(f"{route(session)}/members/from-team", json=payload))["members"]) == 4


@pytest.mark.anyio
@pytest.mark.parametrize("source", [None, "managed"])
async def test_team_import_host_does_not_require_retired_install_capability(roundtable_api, expert_team, monkeypatch, source):
    import main
    from types import SimpleNamespace
    from services.gateway_client.policy import ManagedPolicyCache
    from services.remote_access import ActorSnapshot, actor_context

    client, project, _ = roundtable_api
    _, team, _ = expert_team
    session = await create(client, project, kind="roundtable")
    monkeypatch.setattr(main, "gateway_client", SimpleNamespace(managed_config=object(), policy_cache=ManagedPolicyCache()))
    actor = ActorSnapshot("owner", "Owner", "device", "Device", source, access_level="edit") if source else None
    with actor_context(actor):
        response = await client.post(f"{route(session)}/members/from-team", json={"project_id": project.id, "team_id": team["id"]})
    assert response.status_code == 200, response.text


@pytest.mark.anyio
@pytest.mark.parametrize("slow_catalog", [False, True])
async def test_coordinator_configures_imported_members_through_ordinary_message(roundtable_api, expert_team, monkeypatch, slow_catalog):
    from agent_assistants import roundtable_model
    from tests.test_roundtable_prompts import _extract_json_section
    from services import roundtable_model_options
    from tests.test_roundtable_integration import direct_answer

    client, project, _ = roundtable_api
    _, team, _ = expert_team
    session = await create(client, project, kind="roundtable")
    imported = successful(await client.post(f"{route(session)}/members/from-team", json={"project_id": project.id, "team_id": team["id"]}))
    members = imported["members"][1:]
    host = imported["members"][0]
    models = ["architecture-model", "coding-model", "review-model"]
    choices = [{"engine": host["engine"], "model": model, "provider_id": "", "label": model, "description": description}
               for model, description in zip(models, ["Complex architecture", "Fast implementation", "Careful review"])]
    entered, release = threading.Event(), threading.Event()
    catalog_reads = 0
    def catalog(_project):
        nonlocal catalog_reads
        assert threading.current_thread() is not threading.main_thread()
        catalog_reads += 1
        if slow_catalog and catalog_reads == 2:
            entered.set()
            release.wait(2)
        return choices
    monkeypatch.setattr(roundtable_model_options, "list_options", catalog)
    calls = []
    request = "只为新引入的三位成员配置合适模型，不启动业务任务。"

    class FakeEngine:
        supports_resume = True
        def spawn_with_retry(self, prompt, cwd, **kwargs):
            return kwargs

    async def invoke(_engine, _model, _cwd, instruction, _native, _event, *, spawner, **kwargs):
        sent = spawner(FakeEngine())
        materials = _extract_json_section(sent["system_prompt"], "roundtable_materials")
        assert "member_models" in sent["system_prompt"]
        calls.append("host")
        if "member_model_options" not in materials:
            return "<json>\n{\"lookup_models\": true}\n</json>", [], None
        assert materials["member_model_options"][0]["description"] == "Complex architecture"
        assert materials["member_model_settings"][0]["role"] == members[0]["role"]
        result = {**direct_answer(instruction, "已按成员职责配置模型。"), "member_models": [
            {"agent_id": member["id"], "version": member["version"], "engine": host["engine"],
             "model": selected, "provider_id": ""} for member, selected in zip(members, models)
        ]}
        body = result.pop("content")
        return body + "\n\n<json>\n" + json.dumps(result, ensure_ascii=False) + "\n</json>", [], None

    monkeypatch.setattr(roundtable_model, "invoke_engine", invoke)
    successful(await client.post(f"{route(session)}/messages/text", params={
        "project_id": project.id, "target_agent_id": "host",
    }, content=request.encode(), headers={"Idempotency-Key": "import-team-models", "Content-Type": "text/plain; charset=utf-8"}))
    if slow_catalog:
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            assert (await asyncio.wait_for(client.get("/api/health"), .25)).status_code == 200
        finally:
            release.set()
    state = await wait_for_round(client, project, session, "succeeded")
    assert calls == ["host", "host"]
    assert state["members"][0]["model"] == host["model"]
    assert [member["model"] for member in state["members"][1:]] == models
    assert all(member["version"] == 1 for member in state["members"][1:])
    assert not state["topic"]


@pytest.mark.anyio
@pytest.mark.parametrize("failure", ["unverified", "stale", "disabled", "host", "duplicate"])
async def test_coordinator_model_configuration_is_validated_atomically(roundtable_api, expert_team, monkeypatch, failure):
    import main
    from services import roundtable_model_options
    from tests.test_roundtable_integration import direct_answer

    client, project, _ = roundtable_api
    _, team, _ = expert_team
    session = await create(client, project, kind="roundtable")
    imported = successful(await client.post(f"{route(session)}/members/from-team", json={"project_id": project.id, "team_id": team["id"]}))
    members = imported["members"][1:]
    host = imported["members"][0]
    if failure == "disabled":
        successful(await client.patch(f"{route(session)}/members/{members[-1]['id']}", json={
            "project_id": project.id, "version": 0, "enabled": False,
        }))
    before = await snapshot(client, project, session)
    monkeypatch.setattr(roundtable_model_options, "list_options", lambda _project: [
        {"engine": host["engine"], "model": "tested", "provider_id": "", "label": "Tested", "description": "Coding"},
    ])
    changes = [{"agent_id": member["id"], "version": member["version"], "engine": host["engine"], "model": "tested", "provider_id": ""} for member in members]
    if failure == "unverified": changes[-1]["model"] = "invented"
    if failure == "stale": changes[-1]["version"] = 100
    if failure == "host": changes[-1]["agent_id"] = "host"
    if failure == "duplicate": changes[-1]["agent_id"] = changes[0]["agent_id"]

    async def model(_project, _session, _member, instruction, _materials, _budget, _stage):
        return {**direct_answer(instruction, "更新模型配置。"), "member_models": changes}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    await send(client, project, session, "仅更新成员模型配置。", "reject-model-updates")
    result = await wait_for_round(client, project, session, "partial")
    assert result["members"][1:] == before["members"][1:]



@pytest.mark.anyio
async def test_coordinator_cannot_reconfigure_a_running_imported_member(roundtable_api, expert_team, monkeypatch):
    import main
    from services import roundtable_model_options
    from tests.test_roundtable_integration import direct_answer

    client, project, _ = roundtable_api
    _, team, _ = expert_team
    session = await create(client, project, kind="roundtable")
    imported = successful(await client.post(f"{route(session)}/members/from-team", json={"project_id": project.id, "team_id": team["id"]}))
    member = imported["members"][1]
    monkeypatch.setattr(roundtable_model_options, "list_options", lambda _project: [
        {"engine": member["engine"], "model": "tested", "provider_id": "", "label": "Tested", "description": "Coding"},
    ])
    started, release = asyncio.Event(), asyncio.Event()
    async def model(_project, _session, actor, instruction, _materials, _budget, stage):
        if actor["id"] == member["id"]:
            started.set()
            await release.wait()
            return {"content": "Work completed."}
        assert stage in {"host", "intervention"}
        return {**direct_answer(instruction, "Configure model."), "member_models": [{
            "agent_id": member["id"], "version": member["version"], "engine": member["engine"], "model": "tested", "provider_id": "",
        }]}
    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    successful(await client.post(f"{route(session)}/messages", headers={"Idempotency-Key": "working-member"}, json={
        "project_id": project.id, "target_agent_id": member["id"], "content": "Work", "immediate": True,
    }))
    try:
        await asyncio.wait_for(started.wait(), 2)
        accepted = successful(await client.post(f"{route(session)}/messages/text", params={
            "project_id": project.id, "target_agent_id": "host",
        }, headers={"Idempotency-Key": "busy-model-config", "Content-Type": "text/plain; charset=utf-8"},
            content=b"Only configure member models."))
        state = await wait_for_round(client, project, session, "partial", round_id=accepted["round_id"])
        assert {key: state["members"][1][key] for key in ("engine", "model", "provider_id", "version")} == {
            key: member[key] for key in ("engine", "model", "provider_id", "version")
        }
        assert not release.is_set()
        assert member["id"] in main.roundtable_module._inflight[(project.id, session)]
    finally:
        release.set()
        async with asyncio.timeout(3):
            while (await snapshot(client, project, session))["active_round_ids"]:
                await asyncio.sleep(.01)
