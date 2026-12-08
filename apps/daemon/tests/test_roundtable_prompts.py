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
    params = {"project_id": project.id}
    if target_agent_id is not None:
        params["target_agent_id"] = target_agent_id
    accepted = successful(await client.post(
        f"{route(session)}/messages/text", params=params, content=content.encode(),
        headers={"Idempotency-Key": key, "Content-Type": "text/plain; charset=utf-8"},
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


def test_file_handoff_rules_for_author_coordinator_and_recipient():
    from agent_assistants.roundtable_model import RoundtableModelRuntime

    make_prompt = RoundtableModelRuntime._system_prompt
    member = make_prompt({"role": "tester", "prompt": ""}, "member")
    host = make_prompt({"role": "host", "prompt": ""}, "coordinator")
    assert "handoff_directory" in member and "verify the file" in member
    assert "copy" in member and "temporary" in member
    assert "ask its author" in host
    for prompt in (member, host):
        assert "open the referenced file" in prompt
        assert "project-relative path" in prompt


def test_roundtable_prompts_preserve_requested_recipient_timing_without_automatic_synthesis():
    from agent_assistants.roundtable_model import RoundtableModelRuntime

    coordinator = RoundtableModelRuntime._system_prompt({"role": "host", "prompt": ""}, "coordinator")
    member = RoundtableModelRuntime._system_prompt({"role": "reviewer", "prompt": ""}, "member")
    assert 'For a collaborative goal, instruct one member to explicitly mention "host"' not in coordinator
    assert "Preserve the user's requested recipients, questions, and delivery timing" in coordinator
    assert "Do not add a synthesis request to downstream assignments" in coordinator
    for prompt in (coordinator, member):
        assert "Status questions and progress checks are immediate requests" in prompt
        assert "summarize=false" in prompt
        assert "only for an explicitly requested end-of-round synthesis" in prompt
        assert "authorized by the user's goal" in prompt
        assert "If a delegated task adds synthesis not requested by the user or user_goal" in prompt


@pytest.mark.anyio
@pytest.mark.parametrize("summarize", [False, True], ids=["immediate-status", "explicit-synthesis"])
async def test_requested_status_and_explicit_synthesis_keep_distinct_delivery(roundtable_api, monkeypatch, summarize):
    from agent_assistants import roundtable_model

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    for name in ("实现", "复核", "验收"):
        successful(await client.post(f"{route(session)}/members", json={"project_id": project.id, "name": name}))
    initial = await snapshot(client, project, session)
    ids = {member["name"]: member["id"] for member in initial["members"]}
    host_task = "请在本轮任务完成后汇总验收结果。" if summarize else "请确认实现是否还在运行。"
    request = "让复核分别点名实现处理改动，并向协调发送：" + host_task
    finish_implementation, implementation_started, coordinator_started = (asyncio.Event() for _ in range(3))
    calls = []

    class FakeCodex:
        supports_resume = True
        def spawn_with_retry(self, prompt, cwd, **kwargs):
            return kwargs

    async def invoke(_engine, _model, _cwd, prompt, _session_id, _on_event, *, spawner, **_kwargs):
        native = spawner(FakeCodex())
        materials = _extract_json_section(native["system_prompt"], "roundtable_materials")
        mode = materials.get("mode", "member")
        instruction = prompt
        calls.append((mode, instruction, native["system_prompt"]))
        if mode == "host":
            assert instruction == request
            data = {"action": "discuss", "topic": "消息交接", "assignments": [
                {"name": "复核", "role": "reviewer", "task": request},
            ]}
            body = "按指定的收件人与时机交接。"
        elif instruction == request:
            body = "已分别点名实现和协调。"
            data = {"follow_ups": [
                {"target_agent_id": ids["实现"], "task": "处理改动。"},
                {"target_agent_id": "host", "task": host_task, "summarize": summarize},
            ]}
        elif instruction == "处理改动。":
            implementation_started.set()
            await finish_implementation.wait()
            body, data = "改动已处理。", {}
        elif mode == "intervention":
            assert not summarize and instruction == host_task
            await implementation_started.wait()
            assert not finish_implementation.is_set()
            coordinator_started.set()
            body = "实现仍在运行。"
            data = {"action": "answer"}
        else:
            assert summarize and mode == "summary" and finish_implementation.is_set()
            assert materials["summary_requests"] == [host_task]
            coordinator_started.set()
            body, data = "验收结果已汇总。", {"summary": "验收结果已汇总。"}
        return body + "\n\n<json>\n" + json.dumps(data, ensure_ascii=False) + "\n</json>", [], None

    monkeypatch.setattr(roundtable_model, "invoke_engine", invoke)
    accepted = await send(client, project, session, request, "recipient-intent")
    try:
        await asyncio.wait_for(implementation_started.wait(), 2)
        if summarize:
            assert not coordinator_started.is_set()
        else:
            await asyncio.wait_for(coordinator_started.wait(), 2)
    finally:
        finish_implementation.set()
        async with asyncio.timeout(3):
            while True:
                state = await snapshot(client, project, session)
                if not state["active_round_ids"]:
                    break
                await asyncio.sleep(.01)
    state = await wait_for_round(client, project, session, "succeeded", round_id=accepted["round_id"])
    async with asyncio.timeout(2):
        while state["active_round_ids"]:
            await asyncio.sleep(.01)
            state = await snapshot(client, project, session)
    assert coordinator_started.is_set()
    assert sum(mode == "summary" for mode, *_ in calls) == int(summarize)
    assert sum(mode == "intervention" for mode, *_ in calls) == int(not summarize)
    review = next(row for row in state["messages"] if row["content"] == "已分别点名实现和协调。")
    assert [item["task"] for item in review["assignments"]] == ["处理改动。", host_task]
    assert bool(state["topic"]["summary"]) == summarize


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
    first_question = '  {\n  "project_id": "正文里的字面量", "问题": "<current_message>是什么意思？"\n}\n '
    calls = []

    class FakeTau:
        supports_resume = True

        def spawn_with_retry(self, prompt, cwd, **kwargs):
            return prompt, kwargs

    async def fake_invoke(engine_id, model, cwd, prompt, session_id, on_event, *, spawner, **kwargs):
        sent_prompt, spawn_kwargs = spawner(FakeTau())
        system = spawn_kwargs["system_prompt"]
        await on_event(InternalEvent(type="prompt_input", data={"prompt": sent_prompt, "system_prompt": system}))
        instruction = sent_prompt
        materials = _extract_json_section(spawn_kwargs["system_prompt"], "roundtable_materials")
        calls.append({
            "session_id": spawn_kwargs["session_id"],
            "system": system,
            "prompt": sent_prompt,
            "instruction": instruction,
            "materials": materials,
        })
        if instruction == first_question:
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

    blank = await client.post(
        f"{route(session)}/messages/text", params={"project_id": project.id}, content=b"  \n\t",
        headers={"Idempotency-Key": "blank", "Content-Type": "text/plain"},
    )
    assert blank.status_code == 400
    await _send_and_wait(client, project, session, first_question, "turn-1")
    await _send_and_wait(client, project, session, "第二个问题", "turn-2")
    await _send_and_wait(client, project, session, "第三个问题，安排架构和开发", "turn-3")
    await _send_and_wait(client, project, session, "第四个新议题", "turn-4")

    host_calls = [c for c in calls if c["instruction"] != "设计重试方案"]
    assert len(host_calls) == 5

    # System rules are identical across host -> host -> host -> summary -> host,
    # contains <result_schema> and coordinator default-engine model selection rules,
    # and never puts <result_schema> into the user prompt.
    first_system = host_calls[0]["system"]
    assert "<result_schema>" in first_system
    assert "current_member.engine" in first_system or "coordinator's own engine" in first_system
    assert all(_extract_section(call["system"], "roundtable_rules") == _extract_section(first_system, "roundtable_rules") for call in host_calls)
    assert all("<result_schema>" not in call["prompt"] for call in calls)

    # First turn starts fresh; turns 2..5 all reuse host-native-1 (no 2-call / topic / stage reset).
    assert host_calls[0]["session_id"] is None
    assert [call["session_id"] for call in host_calls[1:]] == ["host-native-1"] * 4

    # First turn keeps the user message verbatim and omits empty topic/history.
    assert host_calls[0]["prompt"] == first_question
    assert host_calls[0]["materials"]["mode"] == "host"
    assert host_calls[0]["materials"]["current_member"]["engine"] == "tau"
    assert "topic" not in host_calls[0]["materials"]
    assert "entries" not in host_calls[0]["materials"]

    # Turn 2 has no roster, board or mode changes.
    assert host_calls[1]["materials"] is None
    assert host_calls[1]["prompt"] == "第二个问题"

    # Summary turn reuses host-native-1, switches mode to summary, and refreshes the available roster.
    summary_call = host_calls[3]
    assert summary_call["materials"]["mode"] == "summary"
    assert any(item["name"] == "架构" for item in summary_call["materials"]["available_members"])
    assert "<roundtable_materials>" not in summary_call["prompt"]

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
            "instruction": sent_prompt,
            "materials": _extract_json_section(spawn_kwargs["system_prompt"], "roundtable_materials"),
            "board": _extract_json_section(spawn_kwargs["system_prompt"], "roundtable_board"),
            "board_update": _extract_json_section(spawn_kwargs["system_prompt"], "roundtable_board_update"),
        })
        return json.dumps({"content": "收到并完成。"}, ensure_ascii=False), [], "arch-native-1"

    monkeypatch.setattr(roundtable_model, "invoke_engine", fake_invoke)

    # 1. First direct message to arch -> rules, materials and board in the system input.
    await _send_and_wait(client, project, session, "\n    先看接口\n  ", "m-1", target_agent_id=arch["id"])
    c1 = calls[-1]
    assert c1["session_id"] is None
    assert "<member_prompt>\n关注边界与降级。\n</member_prompt>" in c1["system"]
    assert "<result_schema>" in c1["system"]
    assert c1["system"].index("</member_prompt>") < c1["system"].index("<roundtable_rules>") < c1["system"].index("<result_schema>")
    assert c1["system"].index("<roundtable_materials>") < c1["system"].index("<roundtable_board>")
    assert _extract_section(c1["system"], "handoff_directory") == str(project.workstep_dir / "artifacts" / "roundtable" / session)
    assert c1["prompt"] == "\n    先看接口\n  "
    assert c1["materials"]["coordinator_id"] == "host"
    assert [m["name"] for m in c1["materials"]["available_members"]] == ["开发"]

    # 2. Second direct message with NO roster change -> omits available_members & coordinator_id!
    await _send_and_wait(client, project, session, "  再看超时\n ", "m-2", target_agent_id=arch["id"])
    c2 = calls[-1]
    assert c2["session_id"] == "arch-native-1"
    assert c2["materials"] is None
    assert c2["board"] is None
    assert c2["prompt"] == "  再看超时\n "

    # 3. Add QA, disable Dev, rename QA -> arch receives the updated available roster.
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
    assert c3["materials"]["available_members"] == [{"id": qa["id"], "name": "质量"}]
    assert dev["id"] not in c3["system"]

    # 4. Because turn 3 emitted a `compacted` event, turn 4 keeps native session id but re-sends full snapshot!
    trigger_compact = False
    await _send_and_wait(client, project, session, "压缩后继续", "m-4", target_agent_id=arch["id"])
    c4 = calls[-1]
    assert c4["session_id"] == "arch-native-1"
    assert [m["name"] for m in c4["materials"]["available_members"]] == ["质量"]
    assert "disabled_members" not in c4["materials"]
    assert dev["id"] not in c4["system"]
    assert c4["board"] is not None

    successful(await client.delete(f"{route(session)}/members/{qa['id']}", params={"project_id": project.id}))
    await _send_and_wait(client, project, session, "名单还有谁", "m-5", target_agent_id=arch["id"])
    assert calls[-1]["materials"]["available_members"] == []
    assert qa["id"] not in calls[-1]["system"]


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
            "materials": _extract_json_section(spawn_kwargs["system_prompt"], "roundtable_materials"),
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
        prompts.append(kwargs["system_prompt"])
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
        prompts.append((sent_prompt, spawn_kwargs["system_prompt"]))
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
    current_body = prompts[1][0]
    assert current_body == "补充条件"
    assert "<revision_request>" not in current_body
    materials = _extract_json_section(prompts[1][1], "roundtable_materials")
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
            "materials": _extract_json_section(spawn_kwargs["system_prompt"], "roundtable_materials"),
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
            "system": spawn_kwargs["system_prompt"],
            "each_turn": spawn_kwargs.get("system_prompt_each_turn", False),
            "prompt": sent_prompt,
            "materials": _extract_json_section(spawn_kwargs["system_prompt"], "roundtable_materials"),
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
    assert "<roundtable_board>" in calls[-1]["system"]
    saved_after = await main.project_manager.run_db(project.id, lambda _: store.load(project.id, session)[2]["members"][member["id"]])
    assert saved_after.get("_native_baseline") is not None
    assert "_native_compacted" not in saved_after

    await _send_and_wait(client, project, session, "第4轮恢复正常增量", "cmp-4", target_agent_id=member["id"])
    assert calls[-1]["session_id"] == "compact-native-1"
    assert calls[-1]["each_turn"] is False
    assert calls[-1]["materials"] is None


@pytest.mark.anyio
async def test_redundant_follow_up_to_scheduled_downstream_is_skipped_and_coordinator_alias_triggers_summary(
    roundtable_api, monkeypatch,
):
    import main

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "tau",
    }))["id"]
    member_calls = []
    summary_seen = []

    async def model(_project, _session, member, instruction, materials, _budget, stage):
        if stage == "host":
            return {
                "action": "discuss",
                "topic": "四步协作",
                "content": "按依赖依次推进并在最后汇总。",
                "board": "目标：四步协作。",
                "assignments": [
                    {"name": "需求设计", "role": "requirements", "task": "输出规格"},
                    {"name": "编码实现", "role": "coding", "task": "按规格实现", "depends_on": ["需求设计"]},
                    {"name": "独立验证", "role": "qa", "task": "验证实现", "depends_on": ["编码实现"]},
                    {"name": "交付说明", "role": "docs", "task": "整理说明并请协调汇总", "depends_on": ["独立验证"]},
                ],
            }
        if stage == "summary":
            summary_seen.append([item["content"] for item in materials["dependencies"]])
            return {"content": "已收到四份成果并汇总完成。", "board": "目标：四步协作。已完成。"}

        member_calls.append(member["name"])
        by_name = {item["name"]: item["id"] for item in materials["available_members"]}
        if member["name"] == "需求设计":
            # Redundant @ to already-scheduled downstream members must NOT create duplicate runs.
            return {
                "content": "规格已完成。",
                "summary": "规格完成",
                "follow_ups": [
                    {"target_agent_id": by_name["编码实现"], "task": "请开始实现"},
                    {"target_agent_id": by_name["独立验证"], "task": "实现后请验证"},
                ],
            }
        if member["name"] == "编码实现":
            return {
                "content": "代码已完成。",
                "summary": "代码完成",
                "follow_ups": [{"target_agent_id": by_name["独立验证"], "task": "请运行测试"}],
            }
        if member["name"] == "独立验证":
            return {"content": "测试全部通过。", "summary": "测试通过"}
        # Model mistakenly emits literal "coordinator_id" instead of "host" for summary request.
        return {
            "content": "交付说明已完成。",
            "summary": "说明完成",
            "follow_ups": [
                {"target_agent_id": "coordinator_id", "task": "总结四份产物和测试结果", "summarize": True},
            ],
        }

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    state = await _send_and_wait(client, project, session, "按四阶段协作并汇总", "four-stage-dedup")

    # Each scheduled member executes exactly once (no duplicate downstream tasks).
    assert member_calls == ["需求设计", "编码实现", "独立验证", "交付说明"]
    # Coordinator summary was triggered and received all four deliverables.
    assert len(summary_seen) == 1
    assert set(summary_seen[0]) == {"规格完成", "代码完成", "测试通过", "说明完成"}
    assert any(m["content"] == "已收到四份成果并汇总完成。" for m in state["messages"])
    # Redundant mentions to already-scheduled downstream are not attached as duplicate assignments,
    # while the normalized coordinator summary mention points to host.
    req_msg = next(m for m in state["messages"] if m["content"] == "规格已完成。")
    assert not req_msg.get("assignments")
    docs_msg = next(m for m in state["messages"] if m["content"] == "交付说明已完成。")
    assert docs_msg["assignments"] == [{"agent_id": "host", "name": "主持人", "task": "总结四份产物和测试结果"}]


@pytest.mark.anyio
async def test_member_or_disabled_member_id_with_summarize_true_never_redirects_to_host(
    roundtable_api, monkeypatch,
):
    import main

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "tau",
    }))["id"]
    worker = successful(await client.post(f"{route(session)}/members", json={
        "project_id": project.id, "name": "发起员",
    }))["members"][-1]
    enabled_peer = successful(await client.post(f"{route(session)}/members", json={
        "project_id": project.id, "name": "复核员",
    }))["members"][-1]
    disabled_peer = successful(await client.post(f"{route(session)}/members", json={
        "project_id": project.id, "name": "停用员",
    }))["members"][-1]
    successful(await client.patch(f"{route(session)}/members/{disabled_peer['id']}", json={
        "project_id": project.id, "version": disabled_peer["version"], "enabled": False,
    }))

    stages = []
    member_runs = []

    async def model(_project, _session, member, instruction, materials, _budget, stage):
        stages.append((stage, member["id"]))
        if stage == "host":
            return {
                "action": "discuss", "topic": "边界验证", "content": "请发起员执行。",
                "board": "目标：边界验证。",
                "assignments": [{"name": "发起员", "role": "participant", "task": "检查路由"}],
            }
        if stage == "summary":
            pytest.fail("Non-host member ID with summarize=true must never trigger coordinator summary")
        member_runs.append(member["id"])
        if member["id"] == worker["id"]:
            return {
                "content": "尝试点名普通成员与停用成员并带 summarize。",
                "follow_ups": [
                    {"target_agent_id": enabled_peer["id"], "task": "请复核", "summarize": True},
                    {"target_agent_id": disabled_peer["id"], "task": "不该送达", "summarize": True},
                ],
            }
        return {"content": "复核员已完成复核。"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    state = await _send_and_wait(client, project, session, "测试误带 summarize 的成员点名", "summarize-guard")

    assert member_runs == [worker["id"], enabled_peer["id"]]
    assert all(stage != "summary" for stage, _ in stages)
    worker_msg = next(m for m in state["messages"] if m["content"] == "尝试点名普通成员与停用成员并带 summarize。")
    assert worker_msg["assignments"] == [{"agent_id": enabled_peer["id"], "name": "复核员", "task": "请复核"}]


@pytest.mark.anyio
@pytest.mark.parametrize("legacy_entry_without_report", [False, True], ids=["new-entry", "legacy-db-hydrate"])
async def test_resumed_downstream_receives_full_upstream_report_not_just_summary(
    roundtable_api, monkeypatch, legacy_entry_without_report,
):
    import main
    from agent_assistants import roundtable_store as store

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "tau",
    }))["id"]
    downstream_attempts = 0
    seen_dependencies = []

    async def model(_project, _session, member, instruction, materials, _budget, stage):
        nonlocal downstream_attempts
        if stage == "host":
            return {
                "action": "discuss", "topic": "流中断续跑", "content": "先上游后下游。",
                "board": "目标：流中断续跑。",
                "assignments": [
                    {"name": "上游", "role": "producer", "task": "交付回执"},
                    {"name": "下游", "role": "verifier", "task": "核验上游回执", "depends_on": ["上游"]},
                ],
            }
        if member["name"] == "上游":
            return {"content": "PRE-21d625e5", "summary": "已交付上游回执。"}
        downstream_attempts += 1
        seen_dependencies.append(materials["dependencies"])
        if downstream_attempts == 1:
            raise RuntimeError("stream disconnected before completion")
        return {"content": "已核验 PRE-21d625e5。"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    await send(client, project, session, "执行上下游验收", "stream-reset-resume")
    partial = await wait_for_round(client, project, session, "partial")
    assert partial["resume_from_round_id"] is not None

    if legacy_entry_without_report:
        # Simulate an older persisted DB whose topic entry only stored summary content.
        def strip_report(_session, state):
            for entry in state["topics"][state["topic_id"]]["entries"]:
                entry.pop("report", None)
        await main.project_manager.run_db(project.id, lambda _: store.update(project.id, session, strip_report))

    resumed = successful(await client.post(f"{route(session)}/resume", json={
        "project_id": project.id, "from_round_id": partial["resume_from_round_id"],
    }))
    assert resumed["paused"] is False
    async with asyncio.timeout(5):
        while True:
            done = await snapshot(client, project, session)
            if done["rounds"][-1]["status"] not in {"queued", "running"}:
                break
            await asyncio.sleep(0.01)
    assert done["rounds"][-1]["status"] == "succeeded", done["rounds"]
    assert downstream_attempts == 2
    resumed_dep = seen_dependencies[-1][0]
    assert resumed_dep["content"] == "已交付上游回执。"
    assert resumed_dep.get("report") == "PRE-21d625e5"


@pytest.mark.anyio
@pytest.mark.parametrize("error_text", [
    "Quota exceeded. Check your plan and billing details.",
    "HTTP 429 insufficient_quota: You exceeded your current quota.",
    "HTTP 402 Payment Required",
    "HTTP 429 Too Many Requests: rate limit exceeded",
    "Connection refused",
    "upstream closed the stream\nbefore the response completed",
])
async def test_roundtable_exposes_original_coordinator_error(
    roundtable_api, monkeypatch, error_text,
):
    import main

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "tau",
    }))["id"]

    async def failing_host(*_args, **_kwargs):
        raise RuntimeError(error_text)

    monkeypatch.setattr(main.roundtable_module, "_model_turn", failing_host)
    await send(client, project, session, "触发协调错误", "host-error")
    failed = await wait_for_round(client, project, session, "failed")
    assert failed["rounds"][-1]["error"] == error_text


@pytest.mark.anyio
@pytest.mark.parametrize(("event_payload", "expected"), [
    ({"message": "Process exited with code 1", "stderr": "connection refused\nupstream closed"},
     "connection refused\nupstream closed"),
    ({"message": "Process exited with code 1", "stderr": "thread already has an active writer"},
     "HTTP 500 from [redacted]\nthread already has an active writer"),
    ({"message": "Process exited with code 1", "stderr": ""}, "Process exited with code 1"),
    ({"message": {"message": "upstream error"}, "stderr": "unrelated diagnostic"}, "upstream error"),
    ({"message": "Process exited with code 1", "stderr": "Rejected credential sample-roundtable-key"},
     "Rejected credential [redacted]"),
])
async def test_roundtable_uses_the_engine_error_detail(roundtable_api, monkeypatch, event_payload, expected):
    from agent_assistants import roundtable_model
    from engines.core.events import InternalEvent

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "codex",
    }))["id"]

    async def fake_invoke(engine_id, model, cwd, prompt, session_id, on_event, **kwargs):
        await on_event(InternalEvent(type="status", data={"status": "retrying", "message": "HTTP 500 from sample-roundtable-key"}))
        event = InternalEvent(type="error", data=dict(event_payload))
        await on_event(event)
        raise RuntimeError(event.data["message"])

    async def resolve_provider(*_args):
        return "sample-provider", None

    monkeypatch.setattr(roundtable_model.RoundtableModelRuntime, "_resolve_turn_provider", resolve_provider)
    monkeypatch.setattr(roundtable_model.config_store, "get_provider", lambda _: {"api_key": "sample-roundtable-key"})
    monkeypatch.setattr(roundtable_model, "invoke_engine", fake_invoke)
    await send(client, project, session, "触发引擎错误", "engine-error")
    failed = await wait_for_round(client, project, session, "failed")
    assert failed["rounds"][-1]["error"] == expected


@pytest.mark.parametrize("template", ["{}", "```json\n{}\n```", "说明\n<json>\n{}\n</json>\n结束"])
def test_result_envelope_preserves_literal_tags_in_content(template):
    from agent_assistants.roundtable_model import ModelResult
    from services.llm_json import response_payload

    content = '示例 <json>{"answer": 1}</json>，保留原文。'
    raw = template.format(json.dumps({"content": content}, ensure_ascii=False))
    assert ModelResult.model_validate_json(response_payload(raw)).content == content


@pytest.mark.anyio
@pytest.mark.parametrize("kind", ["validation", "envelope"])
async def test_coordinator_parse_error_preserves_reason_without_raw_or_secret_input(roundtable_api, monkeypatch, kind):
    import main
    from agent_assistants.roundtable_model import ModelResult
    from services.llm_json import JsonEnvelopeError
    from services.memory_secrets import REDACTED

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    secret = "wsm_" + "x" * 43
    calls = []

    async def failing_host(*_args, **_kwargs):
        calls.append(True)
        if kind == "validation":
            ModelResult.model_validate_json('{"content":"PRIVATE_RAW_INPUT ' + secret + '","action":')
        raise JsonEnvelopeError("Invalid roundtable control JSON: rejected " + secret)

    monkeypatch.setattr(main.roundtable_module, "_model_turn", failing_host)
    await send(client, project, session, "核对错误原因。", "parse-error-redaction")
    state = await wait_for_round(client, project, session, "partial")
    error = state["rounds"][-1]["error"]
    assert len(calls) == 2
    assert secret not in error and "PRIVATE_RAW_INPUT" not in error and "input_value" not in error
    if kind == "validation":
        assert error.startswith("Invalid JSON:") and "EOF" in error
    else:
        assert error == "Invalid roundtable control JSON: rejected " + REDACTED


@pytest.mark.anyio
@pytest.mark.parametrize("recovers", [True, False])
@pytest.mark.parametrize("broken", ["duplicate_bare", "duplicate_tagged", "unclosed"])
async def test_coordinator_retries_trailing_json_once(roundtable_api, monkeypatch, recovers, broken):
    from agent_assistants import roundtable_model
    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    prompts = []
    question = "What is our goal?"
    answer = json.dumps(direct_answer(question, "Build the client."))

    tagged = f"<json>\n{answer}\n</json>"
    corrected_control = direct_answer(question, "Build the client.")
    corrected_control.pop("content")
    corrected = "Build the client.\n<json>\n" + json.dumps(corrected_control) + "\n</json>"
    invalid = {
        "duplicate_bare": answer + answer,
        "duplicate_tagged": tagged + "\n" + tagged,
        "unclosed": "<json>\n" + answer,
    }[broken]

    async def invoke(_engine, _model, _cwd, prompt, *_args, **_kwargs):
        prompts.append(_kwargs["system_prompt"])
        return (corrected if recovers and len(prompts) == 2 else invalid), [], None

    monkeypatch.setattr(roundtable_model, "invoke_engine", invoke)
    await send(client, project, session, question, "check-goal")
    state = await wait_for_round(client, project, session, "succeeded" if recovers else "partial")
    assert len(prompts) == 2 and "format_correction" in prompts[1]
    replies = [message for message in state["messages"] if message["content"] == "Build the client."]
    assert [message["status"] for message in replies] == ["failed", "succeeded" if recovers else "failed"]


@pytest.mark.anyio
async def test_roundtable_exposes_each_member_error_on_partial_round(
    roundtable_api, monkeypatch,
):
    import main

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "tau",
    }))["id"]

    async def model(_project, _session, member, _instruction, _materials, _budget, stage):
        if stage == "host":
            return {
                "action": "discuss", "topic": "成员额度", "content": "派给成员。",
                "board": "目标：成员额度。",
                "assignments": [
                    {"name": "开发", "role": "engineering", "task": "执行"},
                    {"name": "验证", "role": "tester", "task": "验证"},
                ],
            }
        if member["name"] == "开发":
            raise RuntimeError("Quota exceeded. Check your plan and billing details.")
        raise TimeoutError("Upstream stream timed out")

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    await send(client, project, session, "触发成员额度耗尽", "member-quota")
    partial = await wait_for_round(client, project, session, "partial")
    error = partial["rounds"][-1]["error"]
    assert sorted(error.splitlines()) == [
        "开发 · Quota exceeded. Check your plan and billing details.",
        "验证 · Upstream stream timed out",
    ]


@pytest.mark.anyio
async def test_legacy_native_session_without_profile_starts_fresh_instead_of_resuming(
    roundtable_api, monkeypatch,
):
    import main
    from agent_assistants import roundtable_model, roundtable_store as store
    from engines.core.events import InternalEvent

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "tau",
    }))["id"]
    created_snapshot = successful(await client.post(f"{route(session)}/members", json={
        "project_id": project.id, "name": "开发", "role": "engineering",
    }))
    member_id = next(item["id"] for item in created_snapshot["members"] if item["name"] == "开发")

    # Simulate pre-refactor persisted native threads that only stored _native_stage
    # (no _native_profile, so the saved native thread lacks unified mode rules / result_schema).
    def seed_legacy(_session, state):
        state["members"]["host"].update(
            _native_id="legacy-intervention-thread",
            _native_stage="intervention",
            _native_calls=1,
        )
        state["members"]["host"].pop("_native_profile", None)
        state["members"][member_id].update(
            _native_id="legacy-member-thread",
            _native_stage="member",
            _native_calls=1,
        )
        state["members"][member_id].pop("_native_profile", None)

    await main.project_manager.run_db(project.id, lambda _: store.update(project.id, session, seed_legacy))

    calls = []

    class FakeResumeEngine:
        supports_resume = True

        def spawn_with_retry(self, prompt, cwd, **kwargs):
            return prompt, kwargs

    async def fake_invoke(engine_id, model, cwd, prompt, session_id, on_event, *, spawner, **kwargs):
        sent_prompt, spawn_kwargs = spawner(FakeResumeEngine())
        system = spawn_kwargs["system_prompt"]
        await on_event(InternalEvent(type="prompt_input", data={"prompt": sent_prompt, "system_prompt": system}))
        instruction = sent_prompt
        materials = _extract_json_section(spawn_kwargs["system_prompt"], "roundtable_materials")
        calls.append({
            "session_id": spawn_kwargs["session_id"],
            "system": system,
            "prompt": sent_prompt,
            "instruction": instruction,
            "materials": materials,
        })
        if instruction == "加一个客户端架构师先出方案":
            result = {
                "action": "discuss", "topic": "移动端客户端", "content": "安排开发继续核验。",
                "board": "目标：移动端客户端。",
                "assignments": [{"name": "开发", "role": "engineering", "task": "核验接口"}],
            }
            native = "fresh-host-thread"
        elif instruction == "核验接口":
            result = {"content": "接口核验完成。", "summary": "接口已核验"}
            native = "fresh-member-thread"
        else:
            result = direct_answer(instruction, "已确认。")
            native = "fresh-host-thread"
        return json.dumps(result, ensure_ascii=False), [], native

    monkeypatch.setattr(roundtable_model, "invoke_engine", fake_invoke)

    await _send_and_wait(client, project, session, "加一个客户端架构师先出方案", "legacy-turn-1")
    await _send_and_wait(client, project, session, "只需要回复确认状态", "legacy-turn-2")

    assert len(calls) == 3
    host_turn_1, member_turn_1, host_turn_2 = calls
    # Legacy pre-refactor threads MUST NOT be resumed.
    assert host_turn_1["session_id"] is None
    assert "<result_schema>" in host_turn_1["system"]
    assert host_turn_1["materials"]["mode"] == "host"
    assert member_turn_1["session_id"] is None
    assert "<result_schema>" in member_turn_1["system"]
    # Once migrated to _native_profile, subsequent turns resume the fresh thread normally.
    assert host_turn_2["session_id"] == "fresh-host-thread"


@pytest.mark.anyio
async def test_invalid_roundtable_result_logs_warning_reason(roundtable_api, monkeypatch, caplog):
    import logging
    import main

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "tau",
    }))["id"]

    async def bad_host(*_args, **_kwargs):
        return {"action": "adjust", "content": "试图在 host 阶段使用 adjust"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", bad_host)
    with caplog.at_level(logging.WARNING, logger="agent_assistants.roundtable"):
        await send(client, project, session, "触发非法 host 决策", "bad-host-result")
        partial = await wait_for_round(client, project, session, "partial")

    assert partial["rounds"][-1]["error"] == "Only an active intervention can cancel assignments"
    assert any("Only an active intervention can cancel assignments" in rec.message for rec in caplog.records)


@pytest.mark.anyio
async def test_long_upstream_report_passes_saved_report_path_in_handoff(
    roundtable_api, monkeypatch,
):
    import main

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "tau",
    }))["id"]

    long_tail = "TAIL-VERIFICATION-TOKEN-98765"
    long_report = ("## 总体方案\n" + ("客户端架构设计细节。" * 80) + "\n" + long_tail)
    assert len(long_report) > 500
    seen_dev_calls = []

    async def model(_project, _session, member, _instruction, materials, _budget, stage):
        if stage == "host":
            return {
                "action": "discuss", "topic": "客户端架构", "content": "先出方案再开发。",
                "board": "目标：客户端架构与开发。",
                "assignments": [
                    {"name": "架构师", "role": "architecture", "task": "输出客户端总体方案"},
                    {"name": "开发", "role": "engineering", "task": "按方案开发", "depends_on": ["架构师"]},
                ],
            }
        if member["name"] == "架构师":
            return {
                "content": long_report,
                "summary": "已交付客户端总体方案，详见 docs/client.md。",
            }
        seen_dev_calls.append(materials["dependencies"][0])
        return {"content": "收到报告路径 docs/client.md。"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    await send(client, project, session, "设计并实现客户端", "long-report-handoff")
    done = await wait_for_round(client, project, session, "succeeded")

    assert len(seen_dev_calls) == 1
    assert "docs/client.md" in seen_dev_calls[0]["content"]
    assert any(long_tail in msg["content"] and msg["author_name"] == "架构师" for msg in done["messages"])


@pytest.mark.anyio
@pytest.mark.parametrize("legacy_entry", [False, True])
async def test_long_upstream_report_resumed_after_interruption_keeps_summary_and_message_id(
    roundtable_api, monkeypatch, legacy_entry,
):
    import main
    from agent_assistants import roundtable_store as store

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "tau",
    }))["id"]

    long_report = "完整方案开头。" + ("实现细节说明。" * 90) + "END-MARKER"
    assert len(long_report) > 500
    seen_deps = []
    dev_attempts = 0

    async def model(_project, _session, member, _instruction, materials, _budget, stage):
        nonlocal dev_attempts
        if stage == "host":
            return {
                "action": "discuss", "topic": "恢复长报告", "content": "依次执行。",
                "board": "目标：恢复长报告。",
                "assignments": [
                    {"name": "架构师", "role": "architecture", "task": "产出长方案"},
                    {"name": "开发", "role": "engineering", "task": "按方案核验", "depends_on": ["架构师"]},
                ],
            }
        if member["name"] == "架构师":
            return {"content": long_report, "summary": "长方案已完成。"}
        dev_attempts += 1
        seen_deps.append(materials["dependencies"])
        if dev_attempts == 1:
            raise RuntimeError("stream disconnected")
        return {"content": "恢复完成。"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    await send(client, project, session, "测试长报告恢复", f"long-resume-{legacy_entry}")
    partial = await wait_for_round(client, project, session, "partial")

    if legacy_entry:
        def strip_flags(_session, state):
            for entry in state["topics"][state["topic_id"]]["entries"]:
                entry.pop("report", None)
                entry.pop("full_report_available", None)
        await main.project_manager.run_db(project.id, lambda _: store.update(project.id, session, strip_flags))

    successful(await client.post(f"{route(session)}/resume", json={
        "project_id": project.id, "from_round_id": partial["resume_from_round_id"],
    }))
    async with asyncio.timeout(5):
        while True:
            done = await snapshot(client, project, session)
            if done["rounds"][-1]["status"] not in {"queued", "running"}:
                break
            await asyncio.sleep(0.01)
    assert done["rounds"][-1]["status"] == "succeeded"
    resumed_dep = seen_deps[-1][0]
    assert resumed_dep["content"] == "长方案已完成。"
    assert "report" not in resumed_dep
    assert resumed_dep.get("full_report_available") is True
    assert resumed_dep.get("message_id")


@pytest.mark.anyio
async def test_same_topic_followup_preserves_original_user_goal_while_new_topic_updates_it(
    roundtable_api, monkeypatch,
):
    import main

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "tau",
    }))["id"]

    seen_goals = {}

    async def model(_project, _session, member, instruction, materials, _budget, stage):
        if stage == "host":
            if "原生移动客户端" in instruction:
                return {
                    "action": "discuss", "topic": "移动客户端", "content": "先核验接口。",
                    "board": "目标：移动客户端。",
                    "assignments": [{"name": "接口核验", "role": "protocol", "task": "核验接口"}],
                }
            if "加多一个客户端架构师" in instruction:
                return {
                    "action": "discuss", "topic": "移动客户端", "content": "新增架构师出方案。",
                    "board": "目标：移动客户端。新增架构师。",
                    "assignments": [{"name": "客户端架构师", "role": "architecture", "task": "输出技术方案"}],
                }
            return {
                "action": "discuss", "topic": "官网改版", "new_topic": True, "content": "启动官网改版。",
                "board": "目标：官网改版。",
                "assignments": [{"name": "视觉设计", "role": "design", "task": "设计首页"}],
            }
        seen_goals[member["name"]] = materials.get("user_goal")
        return {"content": f"{member['name']}完成。"}

    monkeypatch.setattr(main.roundtable_module, "_model_turn", model)
    await _send_and_wait(client, project, session, "做一套 Android 和 iOS 原生移动客户端，兼顾鸿蒙", "goal-1")
    await _send_and_wait(client, project, session, "一个开发不够，加多一个客户端架构师先出技术方案", "goal-2")
    await _send_and_wait(client, project, session, "换个话题，把官网首页重新设计一下", "goal-3")

    assert seen_goals["接口核验"] == "做一套 Android 和 iOS 原生移动客户端，兼顾鸿蒙"
    # Same-topic follow-up MUST preserve the original topic goal instead of overwriting it.
    assert seen_goals["客户端架构师"] == "做一套 Android 和 iOS 原生移动客户端，兼顾鸿蒙"
    # A new topic updates user_goal to the new topic's request.
    assert seen_goals["视觉设计"] == "换个话题，把官网首页重新设计一下"


@pytest.mark.anyio
@pytest.mark.parametrize("profile", ["member", "coordinator"])
@pytest.mark.parametrize("old_marker", [None, "prose_json"])
async def test_existing_native_context_gets_the_prose_protocol_once_without_reset(roundtable_api, monkeypatch, profile, old_marker):
    import main
    from agent_assistants import roundtable_model, roundtable_store as store

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "codex",
    }))["id"]
    member = successful(await client.post(f"{route(session)}/members", json={
        "project_id": project.id, "name": "开发",
    }))["members"][-1]
    calls = []

    class FakeCodex:
        supports_resume = True
        def spawn_with_retry(self, prompt, cwd, **kwargs):
            calls.append(kwargs)
            return kwargs

    async def invoke(_engine, _model, _cwd, prompt, _session_id, _on_event, *, spawner, **kwargs):
        spawner(FakeCodex())
        body = "已经完成本次工作。"
        result = json.dumps(direct_answer(prompt, body), ensure_ascii=False)
        return (result if profile == "coordinator" else body), [], "preserved-context"

    monkeypatch.setattr(roundtable_model, "invoke_engine", invoke)
    target = member["id"] if profile == "member" else None
    await _send_and_wait(client, project, session, "第一轮", "protocol-first", target_agent_id=target)
    def old_protocol(_project):
        _, row, state = store.load(project.id, session)
        saved = state["members"][target or "host"]
        if old_marker is None:
            saved.pop("_native_reply_protocol", None)
        else:
            saved["_native_reply_protocol"] = old_marker
        store.put(row, state)
    await main.project_manager.run_db(project.id, old_protocol)
    await _send_and_wait(client, project, session, "第二轮", "protocol-migrate", target_agent_id=target)
    assert calls[-1]["session_id"] == "preserved-context"
    assert calls[-1]["system_prompt_each_turn"] is True
    assert "ordinary Markdown" in calls[-1]["system_prompt"]
    assert "Status questions and progress checks are immediate requests" in calls[-1]["system_prompt"]
    await _send_and_wait(client, project, session, "第三轮", "protocol-resume", target_agent_id=target)
    assert calls[-1]["session_id"] == "preserved-context"
    assert calls[-1]["system_prompt_each_turn"] is False


@pytest.mark.parametrize("length", [501, 4096])
def test_long_assignment_and_follow_up_preserve_instruction(length):
    from agent_assistants.roundtable_model import ModelResult

    task = "核" * (length - 4) + "\n  验"
    result = ModelResult.model_validate({
        "assignments": [{"name": "验证", "role": "测试", "task": task}],
        "follow_ups": [{"target_agent_id": "member-b", "task": task}],
    })
    assert result.assignments[0].task == result.follow_ups[0].task == task


def test_historical_handoff_errors_keep_other_member_failure():
    from agent_assistants.roundtable_store import round_data

    issue = ("测试 · 1 validation error for ModelResult\nfollow_ups.0.task\n"
             "  String should have at most 500 characters [type=string_too_long, input_value='PRIVATE', input_type=str]\n"
             "    For further information visit https://errors.pydantic.dev/2.13/v/string_too_long")
    row = SimpleNamespace(id="r", status="partial", target_agent_id=None, message_id="m", topic_id=None,
                          error="\n".join([issue, issue, "安卓 · Connection reset by peer"]))
    error = round_data(row)["error"]
    assert error.count("测试") == 1 and "500" in error and "安卓 · Connection reset by peer" in error
    assert "PRIVATE" not in error and "pydantic" not in error


@pytest.mark.anyio
async def test_oversize_member_handoff_preserves_progress_and_can_resume(roundtable_api, monkeypatch):
    from agent_assistants import roundtable_model

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    members = {}
    for name in ("测试", "客户端"):
        state = successful(await client.post(f"{route(session)}/members", json={
            "project_id": project.id, "name": name,
        }))
        members[name] = next(m["id"] for m in state["members"] if m["name"] == name)
    instruction = "核" * 4093 + "\n  验"  # Deliberately exceeds the limit by one on the first attempt.
    corrected = instruction[1:]
    calls = []

    async def invoke(_engine, _model, _cwd, prompt, *_args, **_kwargs):
        calls.append(prompt)
        if prompt == "开始验收":
            body, control = "安排测试。", {"action": "discuss", "topic": "验收", "assignments": [
                {"name": "测试", "role": "验收", "task": "核实设备。"}]}
        elif prompt == "核实设备。":
            body, control = "设备已核实。", {"follow_ups": [{"target_agent_id": members["客户端"],
                "task": instruction if calls.count(prompt) == 1 else corrected}]}
        else:
            assert prompt == corrected
            body, control = "交付完成。", {}
        return body + "\n<json>\n" + json.dumps(control, ensure_ascii=False) + "\n</json>", [], None

    monkeypatch.setattr(roundtable_model, "invoke_engine", invoke)
    await send(client, project, session, "开始验收", "long-handoff")
    failed = await wait_for_round(client, project, session, "partial")
    assert failed["rounds"][-1]["error"] == "测试 · 交接任务过长（最多 4096 字），请让成员把详细说明写入共享文件，再用路径交接。"
    assert calls == ["开始验收", "核实设备。"]
    successful(await client.post(f"{route(session)}/resume", json={
        "project_id": project.id, "from_round_id": failed["resume_from_round_id"],
    }))
    final = await wait_for_round(client, project, session, "succeeded")
    assert calls == ["开始验收", "核实设备。", "核实设备。", corrected]
    assert sum(row["content"] == "交付完成。" for row in final["messages"]) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("metadata", [
    {"finding_kind": "blocker"},
    {"summary": "核验结果" * 150},
    {"finding_kind": "blocker", "summary": "核验结果" * 150},
])
async def test_invalid_optional_metadata_preserves_report_and_dispatches_follow_up_once(
    roundtable_api, monkeypatch, metadata,
):
    from agent_assistants import roundtable_model

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    members = {}
    for name in ("测试", "复核"):
        state = successful(await client.post(f"{route(session)}/members", json={
            "project_id": project.id, "name": name,
        }))
        members[name] = next(m["id"] for m in state["members"] if m["name"] == name)

    calls = []
    report = "## 核验报告\n\n详细结果见 reports/mobile.md。"
    follow_up_task = "复核 reports/mobile.md。"

    async def invoke(_engine, _model, _cwd, prompt, *_args, **_kwargs):
        calls.append(prompt)
        if prompt == follow_up_task:
            return "复核完成。", [], None
        control = {
            **metadata,
            "follow_ups": [{"target_agent_id": members["复核"], "task": follow_up_task}],
        }
        return f"{report}\n\n<json>\n{json.dumps(control, ensure_ascii=False)}\n</json>", [], None

    monkeypatch.setattr(roundtable_model, "invoke_engine", invoke)
    final = await _send_and_wait(client, project, session, "开始核验", "invalid-optional-metadata",
                                 target_agent_id=members["测试"])
    assert calls == ["开始核验", follow_up_task]
    assert sum(row["content"] == report for row in final["messages"]) == 1
    assert sum(row["content"] == "复核完成。" for row in final["messages"]) == 1
