"""Member appearance survives API edits and session reloads."""
from tests.test_roundtable_integration import roundtable_api, create, route, snapshot, successful


async def test_member_appearance_is_persisted_and_editable(roundtable_api):
    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    state = successful(await client.post(f"{route(session)}/members", json={"project_id": project.id, "name": "Developer"}))
    member = next(m for m in state["members"] if m["name"] == "Developer")
    assert member["avatar_shape"] and member["avatar_color"]
    again = next(m for m in (await snapshot(client, project, session))["members"] if m["id"] == member["id"])
    assert (again["avatar_shape"], again["avatar_color"]) == (member["avatar_shape"], member["avatar_color"])
    edited = successful(await client.patch(f"{route(session)}/members/{member['id']}", json={
        "project_id": project.id, "version": member["version"], "avatar_shape": "cloud", "avatar_color": "purple"}))
    updated = next(m for m in edited["members"] if m["id"] == member["id"])
    assert (updated["avatar_shape"], updated["avatar_color"]) == ("cloud", "purple")
    bad = await client.patch(f"{route(session)}/members/{member['id']}", json={
        "project_id": project.id, "version": updated["version"], "avatar_color": "https://invalid"})
    assert bad.status_code == 422


async def test_legacy_member_gets_one_persisted_random_appearance(roundtable_api):
    import main
    from agent_assistants import roundtable_store as store
    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    def remove_appearance(_project):
        _, row, state = store.load(project.id, session)
        state["members"]["host"].pop("avatar_shape", None)
        state["members"]["host"].pop("avatar_color", None)
        store.put(row, state)
    await main.project_manager.run_db(project.id, remove_appearance)
    first = (await snapshot(client, project, session))["members"][0]
    second = (await snapshot(client, project, session))["members"][0]
    assert first["avatar_shape"] == second["avatar_shape"]
    assert first["avatar_color"] == second["avatar_color"]


def test_automatic_and_manual_creation_share_random_appearance(monkeypatch):
    from agent_assistants import roundtable_avatars as avatars, roundtable_store as store
    selected = iter(["circle", "blue", "cloud", "pink"])
    monkeypatch.setattr(avatars, "choice", lambda values: next(selected))
    first = store.member("a", "A", "participant")
    second = store.member("b", "B", "participant")
    assert (first["avatar_shape"], first["avatar_color"]) == ("circle", "blue")
    assert (second["avatar_shape"], second["avatar_color"]) == ("cloud", "pink")
