"""Behavior tests for roundtable prompt structure, session reuse, and incremental context."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from tests.test_roundtable_integration import (
    CHAT,
    create,
    direct_answer,
    route,
    roundtable_api,  # noqa: F401
    send,
    snapshot,
    successful,
    wait_for_round,
)


def _extract_section(text: str, tag: str) -> str | None:
    open_tag = f"<{tag}>\n"
    close_tag = f"\n</{tag}>"
    if open_tag not in text:
        return None
    return text.split(open_tag, 1)[1].split(close_tag, 1)[0]


def _extract_json_section(text: str, tag: str):
    body = _extract_section(text, tag)
    if body is None:
        return None
    return json.loads(body.split("\n\n", 1)[1])


async def _send_and_wait(client, project, session, content: str, key: str, *, target_agent_id: str | None = None):
    payload = {"project_id": project.id, "content": content}
    if target_agent_id is not None:
        payload["target_agent_id"] = target_agent_id
    accepted = successful(await client.post(
        f"{route(session)}/messages", json=payload, headers={"Idempotency-Key": key},
    ))
    round_id = accepted["round_id"]
    async with asyncio.timeout(5):
        while True:
            state = await snapshot(client, project, session)
            turn = next((item for item in state["rounds"] if item["id"] == round_id), None)
            if turn and turn["status"] not in {"queued", "running"}:
                assert turn["status"] == "succeeded", turn
                return state
            await asyncio.sleep(0.01)


@pytest.mark.anyio
async def test_coordinator_keeps_single_system_prompt_and_reuses_session_across_modes_and_turns(
    roundtable_api, monkeypatch,
):
    from agent_assistants import roundtable_model
    from engines.core.events import InternalEvent

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "tau",
    }))["id"]
    calls = []

    class FakeTau:
        supports_resume = True

        def spawn_with_retry(self, prompt, cwd, **kwargs):
            return prompt, kwargs

    async def fake_invoke(engine_id, model, cwd, prompt, session_id, on_event, *, spawner, **kwargs):
        sent_prompt, spawn_kwargs = spawner(FakeTau())
        system = spawn_kwargs["system_prompt"]
        await on_event(InternalEvent(type="prompt_input", data={"prompt": sent_prompt, "system_prompt": system}))
        instruction = _extract_section(sent_prompt, "current_message")
        materials = _extract_json_section(sent_prompt, "roundtable_materials")
        calls.append({
            "session_id": spawn_kwargs["session_id"],
            "system": system,
            "prompt": sent_prompt,
            "instruction": instruction,
            "materials": materials,
        })
        if instruction == "第一个问题":
            result = direct_answer(instruction, "第一个直接回答")
            native = "host-native-1"
        elif instruction == "第二个问题":
            result = direct_answer(instruction, "第二个直接回答")
            native = "host-native-1"
        elif instruction == "第三个问题，安排架构和开发":
            result = {
                "action": "discuss", "topic": "重试方案", "content": "安排架构设计方案。",
                "board": "目标：客户端重试方案。",
                "assignments": [{"name": "架构", "role": "architecture", "task": "设计重试方案"}],
            }
            native = "host-native-1"
        elif instruction == "设计重试方案":
            result = {
                "content": "重试方案已完成。", "summary": "重试方案已定",
                "follow_ups": [{"target_agent_id": "host", "task": "汇总重试方案", "summarize": True}],
            }
            native = "arch-native-1"
        elif instruction == "Summarize the current roundtable outcomes.":
            result = {"content": "已汇总客户端重试方案。", "board": "目标：客户端重试方案。已完成。"}
            native = "host-native-1"
        else:
            result = direct_answer(instruction, "新议题回答")
            native = "host-native-1"
        return json.dumps(result, ensure_ascii=False), [], native

    monkeypatch.setattr(roundtable_model, "invoke_engine", fake_invoke)

    await _send_and_wait(client, project, session, "第一个问题", "turn-1")
    await _send_and_wait(client, project, session, "第二个问题", "turn-2")
    await _send_and_wait(client, project, session, "第三个问题，安排架构和开发", "turn-3")
    await _send_and_wait(client, project, session, "第四个新议题", "turn-4")

    host_calls = [c for c in calls if c["instruction"] != "设计重试方案"]
    assert len(host_calls) == 5

    # System prompt is identical across host -> host -> host -> summary -> host,
    # contains <result_schema> and coordinator default-engine model selection rules,
    # and never puts <result_schema> into the user prompt.
    first_system = host_calls[0]["system"]
    assert "<result_schema>" in first_system
    assert "current_member.engine" in first_system or "coordinator's own engine" in first_system
    assert all(call["system"] == first_system for call in host_calls)
    assert all("<result_schema>" not in call["prompt"] for call in calls)

    # First turn starts fresh; turns 2..5 all reuse host-native-1 (no 2-call / topic / stage reset).
    assert host_calls[0]["session_id"] is None
    assert [call["session_id"] for call in host_calls[1:]] == ["host-native-1"] * 4

    # First turn puts <roundtable_materials> before <current_message>, and omits empty topic/history.
    assert host_calls[0]["prompt"].index("<roundtable_materials>") < host_calls[0]["prompt"].index("<current_message>")
    assert host_calls[0]["materials"]["mode"] == "host"
    assert host_calls[0]["materials"]["current_member"]["engine"] == "tau"
    assert "topic" not in host_calls[0]["materials"]
    assert "entries" not in host_calls[0]["materials"]

    # Turn 2 has zero roster/board/mode changes -> sends ONLY <current_message>!
    assert host_calls[1]["materials"] is None
    assert host_calls[1]["prompt"].strip() == "<current_message>\n第二个问题\n</current_message>"

    # Summary turn reuses host-native-1, switches mode to summary, and includes only new member delta.
    summary_call = host_calls[3]
    assert summary_call["materials"]["mode"] == "summary"
    assert "available_members" not in summary_call["materials"]
    assert any(item["name"] == "架构" for item in summary_call["materials"]["member_changes"]["added"])
    assert summary_call["prompt"].index("<roundtable_materials>") < summary_call["prompt"].index("<current_message>")

    # Turn 4 switches back from summary to host, still reusing host-native-1.
    assert host_calls[4]["materials"]["mode"] == "host"
    assert "available_members" not in host_calls[4]["materials"]


@pytest.mark.anyio
async def test_member_prompt_order_incremental_roster_and_compacted_recovery(
    roundtable_api, monkeypatch,
):
    from agent_assistants import roundtable_model
    from engines.core.events import InternalEvent

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "tau",
    }))["id"]
    arch = successful(await client.post(f"{route(session)}/members", json={
        "project_id": project.id, "name": "架构", "prompt": "关注边界与降级。",
    }))["members"][-1]
    dev = successful(await client.post(f"{route(session)}/members", json={
        "project_id": project.id, "name": "开发",
    }))["members"][-1]

    calls = []
    trigger_compact = False

    class FakeTau:
        supports_resume = True

        def spawn_with_retry(self, prompt, cwd, **kwargs):
            return prompt, kwargs

    async def fake_invoke(engine_id, model, cwd, prompt, session_id, on_event, *, spawner, **kwargs):
        sent_prompt, spawn_kwargs = spawner(FakeTau())
        system = spawn_kwargs["system_prompt"]
        await on_event(InternalEvent(type="prompt_input", data={"prompt": sent_prompt, "system_prompt": system}))
        if trigger_compact:
            await on_event(InternalEvent(type="compacted", data={}))
        calls.append({
            "session_id": spawn_kwargs["session_id"],
            "system": system,
            "prompt": sent_prompt,
            "instruction": _extract_section(sent_prompt, "current_message"),
            "materials": _extract_json_section(sent_prompt, "roundtable_materials"),
            "board": _extract_json_section(sent_prompt, "roundtable_board"),
            "board_update": _extract_json_section(sent_prompt, "roundtable_board_update"),
        })
        return json.dumps({"content": "收到并完成。"}, ensure_ascii=False), [], "arch-native-1"

    monkeypatch.setattr(roundtable_model, "invoke_engine", fake_invoke)

    # 1. First direct message to arch -> full system prompt + materials + board before current_message.
    await _send_and_wait(client, project, session, "先看接口", "m-1", target_agent_id=arch["id"])
    c1 = calls[-1]
    assert c1["session_id"] is None
    assert "<member_prompt>\n关注边界与降级。\n</member_prompt>" in c1["system"]
    assert "<result_schema>" in c1["system"]
    assert c1["system"].index("</member_prompt>") < c1["system"].index("<roundtable_rules>") < c1["system"].index("<result_schema>")
    assert c1["prompt"].index("<roundtable_materials>") < c1["prompt"].index("<roundtable_board>") < c1["prompt"].index("<current_message>")
    assert c1["materials"]["coordinator_id"] == "host"
    assert [m["name"] for m in c1["materials"]["available_members"]] == ["开发"]

    # 2. Second direct message with NO roster change -> omits available_members & coordinator_id!
    await _send_and_wait(client, project, session, "再看超时", "m-2", target_agent_id=arch["id"])
    c2 = calls[-1]
    assert c2["session_id"] == "arch-native-1"
    assert c2["materials"] is None
    assert c2["board"] is None
    assert c2["prompt"].strip() == "<current_message>\n再看超时\n</current_message>"

    # 3. Add QA, disable Dev, rename QA -> arch receives ONLY member_changes delta on next resumed turn.
    qa = successful(await client.post(f"{route(session)}/members", json={
        "project_id": project.id, "name": "测试",
    }))["members"][-1]
    successful(await client.patch(f"{route(session)}/members/{dev['id']}", json={
        "project_id": project.id, "version": dev["version"], "enabled": False,
    }))
    successful(await client.patch(f"{route(session)}/members/{qa['id']}", json={
        "project_id": project.id, "version": qa["version"], "name": "质量",
    }))

    trigger_compact = True
    await _send_and_wait(client, project, session, "确认名单变更", "m-3", target_agent_id=arch["id"])
    c3 = calls[-1]
    assert c3["session_id"] == "arch-native-1"
    assert "available_members" not in c3["materials"]
    changes = c3["materials"]["member_changes"]
    assert any(item["id"] == qa["id"] and item["name"] == "质量" for item in changes["added"])
    assert any(item["id"] == dev["id"] and item["name"] == "开发" for item in changes["disabled"])

    # 4. Because turn 3 emitted a `compacted` event, turn 4 keeps native session id but re-sends full snapshot!
    trigger_compact = False
    await _send_and_wait(client, project, session, "压缩后继续", "m-4", target_agent_id=arch["id"])
    c4 = calls[-1]
    assert c4["session_id"] == "arch-native-1"
    assert [m["name"] for m in c4["materials"]["available_members"]] == ["质量"]
    assert [m["name"] for m in c4["materials"]["disabled_members"]] == ["开发"]
    assert c4["board"] is not None


@pytest.mark.anyio
async def test_member_prompt_and_role_changes_invalidate_session_while_display_rename_preserves_it(
    roundtable_api, monkeypatch,
):
    import main
    from agent_assistants import roundtable_model, roundtable_store as store
    from engines.core.events import InternalEvent

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "tau",
    }))["id"]

    # Create a member whose role ("engineering") is distinct from its display name ("Developer")
    await main.project_manager.run_db(project.id, lambda _: store.update(
        project.id, session, lambda _s, state: state["members"].__setitem__(
            "dev-1", store.member("dev-1", "Developer", "engineering", engine="tau"),
        ),
    ))
    calls = []

    class FakeTau:
        supports_resume = True

        def spawn_with_retry(self, prompt, cwd, **kwargs):
            return prompt, kwargs

    async def fake_invoke(engine_id, model, cwd, prompt, session_id, on_event, *, spawner, **kwargs):
        sent_prompt, spawn_kwargs = spawner(FakeTau())
        await on_event(InternalEvent(type="prompt_input", data={
            "prompt": sent_prompt, "system_prompt": spawn_kwargs["system_prompt"],
        }))
        calls.append({
            "session_id": spawn_kwargs["session_id"],
            "system": spawn_kwargs["system_prompt"],
            "materials": _extract_json_section(sent_prompt, "roundtable_materials"),
        })
        return json.dumps({"content": "Done."}, ensure_ascii=False), [], f"dev-native-{len(calls)}"

    monkeypatch.setattr(roundtable_model, "invoke_engine", fake_invoke)

    await _send_and_wait(client, project, session, "Task 1", "r-1", target_agent_id="dev-1")
    assert calls[-1]["session_id"] is None

    # Display-only rename (role stays "engineering") -> keeps native session and sends updated current_member!
    state = await snapshot(client, project, session)
    dev = next(m for m in state["members"] if m["id"] == "dev-1")
    successful(await client.patch(f"{route(session)}/members/dev-1", json={
        "project_id": project.id, "version": dev["version"], "name": "Builder",
    }))
    await _send_and_wait(client, project, session, "Task 2", "r-2", target_agent_id="dev-1")
    assert calls[-1]["session_id"] == "dev-native-1"
    assert calls[-1]["materials"]["current_member"]["name"] == "Builder"

    # Modifying member prompt -> invalidates native session and injects new prompt on next call!
    state = await snapshot(client, project, session)
    dev = next(m for m in state["members"] if m["id"] == "dev-1")
    successful(await client.patch(f"{route(session)}/members/dev-1", json={
        "project_id": project.id, "version": dev["version"], "prompt": "Always write unit tests.",
    }))
    await _send_and_wait(client, project, session, "Task 3", "r-3", target_agent_id="dev-1")
    assert calls[-1]["session_id"] is None
    assert "<member_prompt>\nAlways write unit tests.\n</member_prompt>" in calls[-1]["system"]

    # Clearing member prompt -> invalidates native session and removes <member_prompt> from system!
    state = await snapshot(client, project, session)
    dev = next(m for m in state["members"] if m["id"] == "dev-1")
    successful(await client.patch(f"{route(session)}/members/dev-1", json={
        "project_id": project.id, "version": dev["version"], "prompt": "",
    }))
    await _send_and_wait(client, project, session, "Task 4", "r-4", target_agent_id="dev-1")
    assert calls[-1]["session_id"] is None
    assert "<member_prompt>" not in calls[-1]["system"]


@pytest.mark.anyio
async def test_coordinator_can_mix_default_inherited_engine_and_different_tested_models(
    roundtable_api, monkeypatch,
):
    import main
    from services import roundtable_model_options

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "tau", "model": "tau-default",
    }))["id"]
    choices = [
        {"engine": "tau", "model": "tau-fast", "provider_id": "p-tau", "label": "Tau Fast", "description": "快速核查"},
        {"engine": "codex", "model": "codex-arch", "provider_id": "p-codex", "label": "Codex Arch", "description": "架构设计"},
    ]
    monkeypatch.setattr(roundtable_model_options, "list_options", lambda _project: choices)

    async def model(_project, _session, member, instruction, materials, _budget, stage):
        if stage == "host" and "member_model_options" not in materials:
            assert materials["current_member"]["engine"] == "tau"
            return {"lookup_models": True}
        if stage == "host":
            return {
                "action": "discuss", "topic": "混合模型", "content": "已按角色分配模型。",
                "assignments": [
                    # Inherits coordinator's engine/model/provider when omitted
                    {"name": "默认成员", "role": "engineering", "task": "常规实现"},
                    # Same engine as coordinator, different tested model
                    {"name": "快查成员", "role": "qa", "task": "快速核查",
                     "engine": "tau", "model": "tau-fast", "provider_id": "p-tau"},
                    # Explicitly requested different engine from tested catalog
                    {"name": "指定引擎成员", "role": "architecture", "task": "设计架构",
                     "engine": "codex", "model": "codex-arch", "provider_id": "p-codex"},
                ],
            }
        return {"content": f"{member['name']} 完成。"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    await send(client, project, session, "创建三个不同模型的成员", "mixed-models")
    state = await wait_for_round(client, project, session, "succeeded")
    by_name = {m["name"]: m for m in state["members"]}
    assert (by_name["默认成员"]["engine"], by_name["默认成员"]["model"]) == ("tau", "tau-default")
    assert (by_name["快查成员"]["engine"], by_name["快查成员"]["model"], by_name["快查成员"]["provider_id"]) == (
        "tau", "tau-fast", "p-tau",
    )
    assert (by_name["指定引擎成员"]["engine"], by_name["指定引擎成员"]["model"], by_name["指定引擎成员"]["provider_id"]) == (
        "codex", "codex-arch", "p-codex",
    )


@pytest.mark.anyio
async def test_endpoint_switch_without_prior_history_skips_empty_handoff_packet(
    roundtable_api, monkeypatch,
):
    from pathlib import Path
    from agent_assistants import roundtable_model
    from engines.core.events import InternalEvent

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "tau",
    }))["id"]
    monkeypatch.setattr(roundtable_model, "validate_roundtable_engine", lambda _: None)
    prompts = []

    async def fake_invoke(engine_id, model, cwd, prompt, session_id, on_event, **kwargs):
        prompts.append(prompt)
        await on_event(InternalEvent(type="prompt_input", data={"prompt": prompt, "system_prompt": "sys"}))
        return json.dumps(direct_answer("你好", "你好，已收到。"), ensure_ascii=False), [], None

    monkeypatch.setattr(roundtable_model, "invoke_engine", fake_invoke)
    successful(await client.patch(f"{route(session)}/members/host", json={
        "project_id": project.id, "version": 0, "engine": "codex",
    }))
    await send(client, project, session, "你好", "no-empty-handoff")
    await wait_for_round(client, project, session, "succeeded")
    assert "<workstep_context_handoff>" not in prompts[0]
    assert not list(Path(project.workstep_dir).glob("event_logs/roundtable-*/handoffs.jsonl"))


@pytest.mark.anyio
async def test_fallback_revision_does_not_nest_xml_inside_current_message(
    roundtable_api, monkeypatch,
):
    from agent_assistants import roundtable_model
    from engines.core.events import InternalEvent

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "tau",
    }))["id"]
    started, release = asyncio.Event(), asyncio.Event()
    prompts = []

    class NonLiveEngine:
        supports_resume = False
        capabilities = SimpleNamespace(supports_live_step_message=False)

        def spawn_with_retry(self, prompt, cwd, **kwargs):
            return prompt, kwargs

    async def fake_invoke(engine_id, model, cwd, prompt, session_id, on_event, *, spawner, **kwargs):
        sent_prompt, spawn_kwargs = spawner(NonLiveEngine())
        prompts.append(sent_prompt)
        await on_event(InternalEvent(type="prompt_input", data={
            "prompt": sent_prompt, "system_prompt": spawn_kwargs["system_prompt"],
        }))
        if len(prompts) == 1:
            started.set()
            await release.wait()
            return json.dumps(direct_answer("原始问题", "初步答复"), ensure_ascii=False), [], None
        return json.dumps(direct_answer("补充条件", "包含补充条件的答复"), ensure_ascii=False), [], None

    monkeypatch.setattr(roundtable_model, "invoke_engine", fake_invoke)
    await send(client, project, session, "原始问题", "rev-start")
    await asyncio.wait_for(started.wait(), 2)
    try:
        live = await snapshot(client, project, session)
        successful(await client.post(f"{route(session)}/messages", json={
            "project_id": project.id, "content": "补充条件",
            "target_agent_id": live["active_agent_id"],
            "pending_for_message_id": live["active_message"]["id"],
        }, headers={"Idempotency-Key": "rev-insert"}))
    finally:
        release.set()
    await wait_for_round(client, project, session, "succeeded")
    assert len(prompts) == 2
    current_body = _extract_section(prompts[1], "current_message")
    assert current_body == "补充条件"
    assert "<revision_request>" not in current_body
    materials = _extract_json_section(prompts[1], "roundtable_materials")
    assert materials["revision"]["original_request"] == "原始问题"


@pytest.mark.anyio
async def test_manual_member_rename_preserves_session_and_role_api_updates_and_invalidates(
    roundtable_api, monkeypatch,
):
    from agent_assistants import roundtable_model
    from engines.core.events import InternalEvent

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "tau",
    }))["id"]
    created = successful(await client.post(f"{route(session)}/members", json={
        "project_id": project.id, "name": "观察员", "prompt": "核对回执。",
    }))
    member = next(m for m in created["members"] if m["name"] == "观察员")
    assert member["role"] == "participant"

    calls = []

    class FakeTau:
        supports_resume = True

        def spawn_with_retry(self, prompt, cwd, **kwargs):
            return prompt, kwargs

    async def fake_invoke(engine_id, model, cwd, prompt, session_id, on_event, *, spawner, **kwargs):
        sent_prompt, spawn_kwargs = spawner(FakeTau())
        await on_event(InternalEvent(type="prompt_input", data={
            "prompt": sent_prompt, "system_prompt": spawn_kwargs["system_prompt"],
        }))
        calls.append({
            "session_id": spawn_kwargs["session_id"],
            "system": spawn_kwargs["system_prompt"],
            "materials": _extract_json_section(sent_prompt, "roundtable_materials"),
        })
        return json.dumps({"content": "收到。"}, ensure_ascii=False), [], f"obs-native-{len(calls)}"

    monkeypatch.setattr(roundtable_model, "invoke_engine", fake_invoke)

    await _send_and_wait(client, project, session, "首轮任务", "obs-1", target_agent_id=member["id"])
    assert calls[-1]["session_id"] is None

    # Display-only rename of a manually created member must keep the same native session and notify via materials.
    renamed = successful(await client.patch(f"{route(session)}/members/{member['id']}", json={
        "project_id": project.id, "version": member["version"], "name": "复核员",
    }))
    updated = next(m for m in renamed["members"] if m["id"] == member["id"])
    assert updated["name"] == "复核员" and updated["role"] == "participant"

    await _send_and_wait(client, project, session, "改名后任务", "obs-2", target_agent_id=member["id"])
    assert calls[-1]["session_id"] == "obs-native-1"
    assert calls[-1]["materials"]["current_member"]["name"] == "复核员"

    # Explicit role update via member settings API must persist and invalidate the native session.
    role_changed = successful(await client.patch(f"{route(session)}/members/{member['id']}", json={
        "project_id": project.id, "version": updated["version"], "role": "security_reviewer",
    }))
    after_role = next(m for m in role_changed["members"] if m["id"] == member["id"])
    assert after_role["role"] == "security_reviewer"
    assert (await client.patch(f"{route(session)}/members/host", json={
        "project_id": project.id, "version": 0, "role": "other",
    })).status_code == 400
    assert (await client.patch(f"{route(session)}/members/{member['id']}", json={
        "project_id": project.id, "version": after_role["version"], "role": "host",
    })).status_code == 400

    await _send_and_wait(client, project, session, "改角色后任务", "obs-3", target_agent_id=member["id"])
    assert calls[-1]["session_id"] is None
    assert "<member_role>\nsecurity_reviewer\n</member_role>" in calls[-1]["system"]


@pytest.mark.anyio
async def test_compacted_turn_clears_persisted_baseline_and_reinjects_system_prompt_in_body_engine(
    roundtable_api, monkeypatch,
):
    import main
    from agent_assistants import roundtable_model, roundtable_store as store
    from engines.core.events import InternalEvent

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "tau",
    }))["id"]
    member = successful(await client.post(f"{route(session)}/members", json={
        "project_id": project.id, "name": "观察员",
    }))["members"][-1]

    calls = []
    emit_compact = False

    class FakeBodyEngine:
        supports_resume = True
        SYSTEM_PROMPT_MODE = "body"

        def spawn_with_retry(self, prompt, cwd, **kwargs):
            return prompt, kwargs

    async def fake_invoke(engine_id, model, cwd, prompt, session_id, on_event, *, spawner, **kwargs):
        sent_prompt, spawn_kwargs = spawner(FakeBodyEngine())
        if emit_compact:
            await on_event(InternalEvent(type="compacted", data={}))
        calls.append({
            "session_id": spawn_kwargs["session_id"],
            "each_turn": spawn_kwargs.get("system_prompt_each_turn", False),
            "prompt": sent_prompt,
            "materials": _extract_json_section(sent_prompt, "roundtable_materials"),
        })
        return json.dumps({"content": "ok"}, ensure_ascii=False), [], "compact-native-1"

    monkeypatch.setattr(roundtable_model, "invoke_engine", fake_invoke)

    await _send_and_wait(client, project, session, "第1轮", "cmp-1", target_agent_id=member["id"])
    emit_compact = True
    await _send_and_wait(client, project, session, "第2轮触发压缩", "cmp-2", target_agent_id=member["id"])
    saved = await main.project_manager.run_db(project.id, lambda _: store.load(project.id, session)[2]["members"][member["id"]])
    assert "_native_baseline" not in saved
    assert "_native_board" not in saved
    assert saved.get("_native_compacted") is True

    emit_compact = False
    await _send_and_wait(client, project, session, "第3轮压缩后恢复", "cmp-3", target_agent_id=member["id"])
    assert calls[-1]["session_id"] == "compact-native-1"
    assert calls[-1]["each_turn"] is True
    assert calls[-1]["materials"] is not None
    assert "<roundtable_board>" in calls[-1]["prompt"]
    saved_after = await main.project_manager.run_db(project.id, lambda _: store.load(project.id, session)[2]["members"][member["id"]])
    assert saved_after.get("_native_baseline") is not None
    assert "_native_compacted" not in saved_after

    await _send_and_wait(client, project, session, "第4轮恢复正常增量", "cmp-4", target_agent_id=member["id"])
    assert calls[-1]["session_id"] == "compact-native-1"
    assert calls[-1]["each_turn"] is False
    assert calls[-1]["materials"] is None
