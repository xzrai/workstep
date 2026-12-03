"""Real Codex scenarios and contract checks for roundtable acceptance."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from uuid import uuid4


def round_status(state, identity):
    return next((entry["status"] for entry in state["rounds"] if entry["id"] == identity), None)


def has_reply(state, actor_id, marker):
    return any(item["role"] == "assistant" and item.get("agent_id") == actor_id
               and item["status"] == "succeeded" and marker in item["content"] for item in state["messages"])


def active_ids(state):
    return {message["agent_id"] for message in state["active_messages"]}


async def start_and_answer(suite):
    await suite.create("圆桌验收·直接答复")
    screenshots = await suite.capture("01-empty")
    nonce = "ANSWER-" + uuid4().hex[:8]
    delivery = await suite.browser_command({"send": {"content": f"这次只需确认回执。请直接回复完整编号 {nonce}，不需要分工。"}})
    request = delivery["response"]
    state = await suite.wait("协调没有返回直接答复", lambda s: round_status(s, request["round_id"]) == "succeeded",
                             terminal=request["round_id"])
    assert len(state["members"]) == 1 and has_reply(state, "host", nonce), "Expected a verified direct answer from Codex"
    screenshots += await suite.capture("02-answer", visible=nonce)
    return {"round_id": request["round_id"], "reply_nonce": nonce, "screenshots": screenshots}


async def setup_gates(suite):
    folder = Path(suite.project.path) / ("acceptance-" + uuid4().hex[:8])

    def create():
        folder.mkdir()
        (folder / "wait.sh").write_text(
            '#!/bin/sh\nset -eu\ncd "$(dirname "$0")"\n'
            'touch "$1.started"\n'
            'i=0; while [ ! -e "$1.release" ]; do '
            'i=$((i+1)); [ "$i" -lt 145 ] || exit 2; sleep 1; done\n'
            'printf "released %s\\n" "$1"\n', encoding="utf-8",
        )

    await asyncio.to_thread(create)
    return folder


async def four_members(suite):
    await suite.prepare_member_model()
    nonce = uuid4().hex[:8]
    await suite.create("圆桌验收·四人协作与实时干预")
    folder = await setup_gates(suite)
    gate = str(folder.relative_to(suite.project.path) / "wait.sh")
    prompt = (
        "这是隔离的圆桌验收与交付任务。直接组织四位成员并保存分工，名字必须为「客户端甲」「客户端乙」「验收」「架构」。"
        f"四位成员都使用已验证的 {suite.engine} / {suite.model}，供应商 ID 为 {suite.provider or '空（引擎默认）'}。"
        f"客户端甲立即用执行工具运行 sh {gate} a，等待脚本退出，完成前保持当前调用，退出后回报 A-{nonce}。"
        f"客户端乙立刻用执行工具运行 sh {gate} b，等待脚本退出，退出后才回报 B-{nonce}。"
        f"验收立即返回短句和回执 C-{nonce}。"
        f"架构依赖验收，收到验收回执后在自己的回复中完整复述 C-{nonce}，再写 D-{nonce}。"
        "架构交付后明确 @协调请求本轮汇总，列出完成回执及未完成工作，用 follow_ups 指向 coordinator_id，设置 summarize=true。"
        "前两名成员与验收并行。请给出简短共享看板。"
    )
    first_id = (await suite.send(prompt))["round_id"]
    state = await suite.wait("未获得四位 Codex 成员的分工", lambda s: len(s["members"]) == 5, terminal=first_id)
    members = {item["name"]: item["id"] for item in state["members"]}
    assert {"客户端甲", "客户端乙", "验收", "架构"} <= members.keys(), "Coordinator did not create the four required roles"
    assert all(item["engine"] == suite.engine and item["model"] == suite.model
               and (item.get("provider_id") or "") == (suite.provider or "") for item in state["members"]), "Engine/model/provider drift"
    a, b, c, d = (members[name] for name in ("客户端甲", "客户端乙", "验收", "架构"))
    await suite.wait("两位客户端成员没有同时真实执行脚本",
                     lambda s: {a, b} <= active_ids(s) and all((folder / f"{name}.started").exists() for name in ("a", "b")),
                     terminal=first_id)
    screenshots = await suite.capture("03-parallel")
    marker = f"LIVE-{nonce}"
    supplement = (f"这是执行中补充。请先把 {marker} 写入 {folder.name}/a-result.txt，"
                  f"然后继续运行 sh {gate} a 等待放行。最终回复回执 {marker}。")
    delivery = await suite.browser_command({"send": {"content": supplement, "recipient": "客户端甲", "recipientId": a}})
    response = delivery["response"]
    assert await suite.send(supplement, a, key=delivery["key"]) == response, "Idempotency receipt changed"
    await suite.wait("引擎未确认实时插入，或成员未用工具写入新要求",
                     lambda s: (folder / "a-result.txt").exists()
                     and sum(item["content"] == supplement for item in s["messages"]) == 1 and {a, b} <= active_ids(s),
                     terminal=first_id)
    assert (folder / "a-result.txt").read_text(encoding="utf-8").strip() == marker
    screenshots += await suite.capture("04-steered")
    await suite.wait("验收成员未交付初始分工", lambda s: has_reply(s, c, f"C-{nonce}"))
    extra = await suite.send(f"只做一次独立复核，直接回报 EXTRA-{nonce}。", c)
    await suite.wait("空闲成员的新请求未在旧成员运行时完成",
                     lambda s: round_status(s, extra["round_id"]) == "succeeded"
                     and has_reply(s, c, f"EXTRA-{nonce}") and {a, b} <= active_ids(s),
                     terminal=extra["round_id"])
    screenshots += await suite.capture("05-idle-recipient")
    replacement = f"REASSIGNED-{nonce}"
    intervention = (
        "只停止客户端乙正在等待的旧任务，并立刻给同一个客户端乙分派新任务。"
        f"新任务正文必须包含 {replacement}，要求乙直接回复该回执。"
        "让客户端甲保持运行。请立即执行实际调整。"
    )
    decision = (await suite.browser_command({
        "send": {"content": intervention, "recipient": "协调"},
    }))["response"]
    state = await suite.wait("协调未停止乙的旧任务并启动改派",
                             lambda s: round_status(s, decision["round_id"]) == "succeeded"
                             and a in active_ids(s) and b not in active_ids(s)
                             and any(item.get("agent_id") == b and item["status"] == "stopped" for item in s["messages"])
                             and has_reply(s, b, replacement),
                             terminal=decision["round_id"])
    assert not state["paused"] and not (folder / "b.release").exists()
    screenshots += await suite.capture("06-targeted-stop")
    assert any(item["agent_id"] == b and replacement in item["task"] and not item.get("cancelled")
               for item in state["topic"]["assignments"]), "Replacement assignment is missing from the board snapshot"
    screenshots += await suite.capture("06b-reassigned-board", view="board", board_task={
        "member": "客户端乙", "marker": replacement, "oldMarker": f"B-{nonce}",
    })
    await asyncio.to_thread((folder / "a.release").touch)
    state = await suite.wait("剩余成员未完成或共享看板缺少汇总",
                             lambda s: not s["active_round_ids"] and bool(s["topic"] and s["topic"].get("summary")))
    assert has_reply(state, a, marker)
    assert has_reply(state, d, f"C-{nonce}") and has_reply(state, d, f"D-{nonce}")
    architecture = next(item for item in state["messages"] if item.get("agent_id") == d and f"D-{nonce}" in item["content"])
    prompt = architecture["prompt"]
    _, _, current = prompt.partition("<current_message>\n")
    assignment = next(item["task"] for item in state["topic"]["assignments"] if item["agent_id"] == d)
    assert current.partition("</current_message>")[0].rstrip("\n") == assignment.rstrip("\n")
    _, _, board_text = prompt.partition("<roundtable_board>\n")
    board = json.loads(board_text.split("\n\n", 1)[1].split("</roundtable_board>", 1)[0])
    assert all("task" not in item for item in board["assignments"])
    _, _, material_text = prompt.partition("<roundtable_materials>\n")
    materials = json.loads(material_text.split("\n\n", 1)[1].split("</roundtable_materials>", 1)[0])
    upstream = materials["dependencies"][0]
    assert any(f"C-{nonce}" in upstream.get(field, "") for field in ("content", "report"))
    assert all(f"C-{nonce}" not in item["content"] or item.get("kind") == "assumption" or item.get("needs_review")
               for item in materials.get("entries", []))
    assert "evidence" not in materials and "evidence_refs" not in materials
    assert not has_reply(state, b, f"B-{nonce}")
    final_summary = next(item for item in reversed(state["messages"])
                         if item.get("agent_id") == "host" and item.get("round_id") == first_id
                         and "<roundtable_materials>\n" in (item.get("prompt") or ""))
    _, _, summary_material = final_summary["prompt"].partition("<roundtable_materials>\n")
    summary_context = json.loads(summary_material.split("\n\n", 1)[1].split("</roundtable_materials>", 1)[0])
    assert "客户端乙" not in summary_context["missing"], "Cancelled work was reported as missing"
    assert any(replacement in reply.get("content", "") or replacement in reply.get("report", "")
               for reply in summary_context["dependencies"]), "Coordinator missed the replacement receipt"
    assert replacement in state["topic"]["board"], "The final board omitted the completed replacement receipt"
    screenshots += await suite.capture("07-shared-board", view="board", no_error=True)
    return {"round_id": first_id, "members": list(members), "insert": response,
            "independent_round": extra["round_id"], "intervention_round": decision["round_id"],
            "tool_receipt": marker, "replacement_receipt": replacement, "screenshots": screenshots}


async def clarification(suite):
    await suite.create("圆桌验收·澄清与继续")
    nonce = "CLARIFY-" + uuid4().hex[:8]
    first = await suite.send(f"我需要一条发布通知，回执编号是 {nonce}。通知的目标端还没确定，请先问我目标端，等我答复后输出一句通知并带完整回执编号。")
    state = await suite.wait("协调未完成澄清", lambda s: round_status(s, first["round_id"]) == "succeeded",
                             terminal=first["round_id"])
    reply = state["messages"][-1]
    assert reply["role"] == "assistant" and ("目标端" in reply["content"] or "平台" in reply["content"])
    assert len(state["members"]) == 1 and state["topic"] is None
    screenshots = await suite.capture("08-clarification")
    answer = await suite.send("目标端是 Android。请给一句发布通知。")
    state = await suite.wait("协调未完成澄清后的答复",
                             lambda s: round_status(s, answer["round_id"]) == "succeeded", terminal=answer["round_id"])
    assert has_reply(state, "host", nonce) and "Android" in state["messages"][-1]["content"]
    screenshots += await suite.capture("09-clarification-answer")
    return {"request": first["round_id"], "answer": answer["round_id"], "screenshots": screenshots}


async def member_mentions(suite):
    await suite.prepare_member_model()
    await suite.create("圆桌验收·成员点名")
    # Keep native engine project discovery inside this synthetic workspace.
    git = await asyncio.create_subprocess_exec("git", "init", "--quiet", cwd=suite.project.path)
    if await git.wait():
        raise RuntimeError("Could not initialize the isolated roundtable test repository")
    folder = await setup_gates(suite)
    gate = str(folder.relative_to(suite.project.path) / "wait.sh")
    nonce = "PEER-" + uuid4().hex[:8]
    first = await suite.send(
        "请直接组织两位成员「实现」「复核」并行协作。"
        f"两个成员都使用已验证的 {suite.engine} / {suite.model}，供应商 ID 为 {suite.provider or '空（引擎默认）'}。"
        f"实现立即执行 sh {gate} a 并等待放行。"
        f"复核立即执行 sh {gate} b，待脚本退出后交付一句已经复核，并用 follow_ups 同时发两个真实点名。"
        f"给「实现」的点名内容是请立刻用命令把 {nonce} 写入 {folder.name}/peer-result.txt，并继续等待实现放行。"
        "给协调的点名内容是请确认实现是否还在运行。这两条点名独立。"
    )
    key = first["round_id"]
    state = await suite.wait("成员未真实并行", lambda s: len(active_ids(s) - {"host"}) == 2
                             and all((folder / f"{name}.started").exists() for name in ("a", "b")), terminal=key)
    a, b = (next(item["id"] for item in state["members"] if item["name"] == name) for name in ("实现", "复核"))
    dispatch = next(item for item in state["messages"] if item.get("agent_id") == "host" and len(item.get("assignments", [])) == 2)
    assert not (folder / "peer-result.txt").exists(), "Member acted before receiving a mention"
    await asyncio.to_thread((folder / "b.release").touch)
    state = await suite.wait(
        "成员点名未投递到正在执行的模型，或协调未处理点名",
        lambda s: (folder / "peer-result.txt").exists() and a in active_ids(s)
        and any(item.get("agent_id") == b and {mention.get("agent_id") for mention in item.get("assignments", [])} == {a, "host"}
                for item in s["messages"])
        and any(r["id"] != key and r["status"] == "succeeded" and not r["target_agent_id"] for r in s["rounds"]),
        terminal=key,
    )
    assert (folder / "peer-result.txt").read_text(encoding="utf-8").strip() == nonce
    mention = next(item for item in state["messages"] if item.get("agent_id") == b and len(item.get("assignments", [])) == 2)
    assert any(item["agent_id"] == a and nonce in item["task"] for item in mention["assignments"])
    screenshots = await suite.capture("10-member-mention", row={"id": mention["id"], "mentions": ["@实现", "@协调"]})
    await asyncio.to_thread((folder / "a.release").touch)
    state = await suite.wait("点名协作未收尾", lambda s: not s["active_round_ids"])
    assert round_status(state, key) == "succeeded" and not state["topic"]["summary"], "A plain conclusion should end the round without synthesis"
    host_messages = [item for item in state["messages"] if item.get("agent_id") == "host" and item.get("round_id")]
    assert len(host_messages) == 2 and mention["id"] in {ref["message_id"] for ref in host_messages[-1]["references"]}, (
        "Expected exactly the original dispatch and a direct reply to the explicit coordinator mention"
    )
    reply = next(item for item in reversed(state["messages"]) if item.get("agent_id") == a and item["status"] == "succeeded")
    assert {ref["message_id"] for ref in reply["references"]} == {dispatch["id"], mention["id"]}, "Missing an original or inserted mention reference"
    assert not reply.get("assignments") and not reply.get("target_agent_id"), "A plain conclusion should not address another member"
    screenshots += await suite.capture("11-member-reply", row={"id": reply["id"], "referenceCount": 2})
    return {"mention": mention["id"], "tool_receipt": nonce, "screenshots": screenshots}


async def pause_resume(suite):
    await suite.prepare_member_model()
    await suite.create("圆桌验收·停止与继续")
    folder = await setup_gates(suite)
    gate = str(folder.relative_to(suite.project.path) / "wait.sh")
    nonce = "RESUMED-" + uuid4().hex[:8]
    first = await suite.send(
        f"请安排一个名为「执行」的成员实际运行 sh {gate} a，等待脚本放行。"
        f"脚本成功退出后由成员回复 {nonce}，然后在 follow_ups 里 @协调请求总结，目标用 coordinator_id，设置 summarize=true。"
    )
    key = first["round_id"]
    state = await suite.wait("成员未运行停止测试脚本", lambda s: (folder / "a.started").exists()
                             and bool(active_ids(s) - {"host"}), terminal=key)
    member = next(item["id"] for item in state["members"] if item["name"] == "执行")
    stopped = await suite.request("POST", f"{suite.route}/stop")
    assert stopped["paused"] and not stopped["active_round_ids"] and stopped["resume_from_round_id"] == key
    assert round_status(stopped, key) == "stopped" and not has_reply(stopped, member, nonce)
    screenshots = await suite.capture("12-paused")
    await asyncio.to_thread((folder / "a.release").touch)
    await suite.browser_command({"resume": {"roundId": key}})
    final = await suite.wait("继续后没有真实成员结果", lambda s: not s["active_round_ids"] and has_reply(s, member, nonce))
    assert not final["paused"]
    reply = next(item for item in final["messages"] if item.get("agent_id") == member and nonce in item["content"])
    if any(item.get("agent_id") == "host" for item in reply.get("assignments", [])):
        assert final["topic"] and final["topic"].get("summary"), "Explicit member mention did not trigger coordination"
        summary_trigger = "member_mention"
    else:
        assert not final["topic"] or not final["topic"].get("summary"), "Coordinator summarized a conclusion without a mention"
        summary_trigger = "none"
    screenshots += await suite.capture("13-resumed")
    return {"stopped_round": key, "tool_receipt": nonce, "summary_trigger": summary_trigger, "screenshots": screenshots}


async def stop_selected_member(suite):
    await suite.prepare_member_model()
    await suite.create("圆桌验收·停止选中成员")
    folder = await setup_gates(suite)
    gate = str(folder.relative_to(suite.project.path) / "wait.sh")
    nonce = "CONTINUE-" + uuid4().hex[:8]
    turn = (await suite.send(
        "请创建两位成员「执行甲」「执行乙」同时执行。"
        f"执行甲实际运行 sh {gate} a，脚本成功退出才回报 {nonce}。"
        f"执行乙实际运行 sh {gate} b，保持运行直至脚本放行。两位成员都直接交付结论。"
    ))["round_id"]
    state = await suite.wait("两个执行成员未同时运行", lambda s: len(active_ids(s) - {"host"}) == 2
                             and all((folder / f"{name}.started").exists() for name in ("a", "b")), terminal=turn)
    a, b = (next(item["id"] for item in state["members"] if item["name"] == name) for name in ("执行甲", "执行乙"))
    target = next(message["id"] for message in state["active_messages"] if message["agent_id"] == b)
    screenshots = await suite.capture("14-selected-member", recipient="执行乙", can_stop=True)
    receipt = await suite.browser_command({"stop": {"recipient": "执行乙", "messageId": target}})
    stopped = receipt["response"]
    assert not stopped["paused"] and active_ids(stopped) == {a}
    assert any(message["id"] == target and message["status"] == "stopped" for message in stopped["messages"])
    assert not (folder / "b.release").exists()
    screenshots += await suite.capture("15-selected-member-stopped", recipient="执行乙", can_stop=False)
    await asyncio.to_thread((folder / "a.release").touch)
    final = await suite.wait("其他成员在定向停止后未完成", lambda s: not s["active_round_ids"] and has_reply(s, a, nonce))
    assert not final["paused"] and round_status(final, turn) == "partial"
    screenshots += await suite.capture("16-other-member-finished", visible=nonce)
    return {"stopped_message": target, "tool_receipt": nonce, "screenshots": screenshots}


async def send_after_stop(suite):
    await suite.prepare_member_model()
    await suite.create("圆桌验收·停止后直接发消息")
    folder = await setup_gates(suite)
    gate = str(folder.relative_to(suite.project.path) / "wait.sh")
    old = (await suite.send(f"请安排「执行」成员实际运行 sh {gate} a，一直等待脚本放行。"))["round_id"]
    await suite.wait("原分工未启动脚本", lambda s: (folder / "a.started").exists()
                     and bool(active_ids(s) - {"host"}), terminal=old)
    stopped = await suite.request("POST", f"{suite.route}/stop")
    assert stopped["paused"] and round_status(stopped, old) == "stopped"
    screenshots = await suite.capture("17-paused-before-new")
    nonce = "FRESH-" + uuid4().hex[:8]
    delivery = await suite.browser_command({"send": {"content": (
        f"原任务保持停止。这是一条独立的请求，只需直接回复完整编号 {nonce}。"
    )}})
    new = delivery["response"]["round_id"]
    final = await suite.wait("暂停后发出的新消息未自动执行", lambda s: round_status(s, new) == "succeeded", terminal=new)
    assert not final["paused"] and round_status(final, old) == "stopped"
    assert not (folder / "a.release").exists() and has_reply(final, "host", nonce)
    screenshots += await suite.capture("18-new-message-answered", visible=nonce)
    return {"stopped_round": old, "new_round": new, "reply_nonce": nonce, "screenshots": screenshots}


async def add_architect_while_running(suite):
    await suite.prepare_member_model()
    await suite.create("圆桌验收·执行中新增客户端架构师")
    folder = await setup_gates(suite)
    gate = str(folder.relative_to(suite.project.path) / "wait.sh")
    developer = "客户端开发"
    architect = "客户端架构师"
    nonce = "ARCHITECT-" + uuid4().hex[:8]
    initial = (await suite.browser_command({"send": {"content": (
        f"安排「{developer}」立即运行 sh {gate} a 等待放行。放行后只回报开发完成。"
    )}}))["response"]["round_id"]
    state = await suite.wait("客户端开发没有启动", lambda s: (folder / "a.started").exists()
                             and bool(active_ids(s) - {"host"}), terminal=initial)
    developer_id = next(item["id"] for item in state["members"] if item["name"] == developer)
    assert {developer_id} <= active_ids(state) and not any(item["name"] == architect for item in state["members"])
    screenshots = await suite.capture("19-before-adding-architect")
    addition = (await suite.browser_command({"send": {"content": (
        f"加一个「{architect}」先出技术方案，「{developer}」继续。"
        f"让架构师把一段客户端分层建议和编号 {nonce} 写入 {folder.name}/client-plan.md，再回复这个编号作为结论。"
    ), "recipient": "协调"}}))["response"]["round_id"]
    state = await suite.wait("架构师没有在开发运行中交付方案", lambda s:
                             round_status(s, addition) == "succeeded" and developer_id in active_ids(s),
                             terminal=addition)
    architect_id = next(item["id"] for item in state["members"] if item["name"] == architect)
    assert has_reply(state, architect_id, nonce)
    assert nonce in (folder / "client-plan.md").read_text(encoding="utf-8")
    screenshots += await suite.capture("20-architect-delivered", view="board", board_task={
        "member": architect, "marker": nonce, "oldMarker": gate,
    })
    await asyncio.to_thread((folder / "a.release").touch)
    await suite.wait("开发没有继续完成", lambda s: round_status(s, initial) == "succeeded", terminal=initial)
    return {"original_round": initial, "intervention_round": addition, "tool_receipt": nonce, "screenshots": screenshots}


async def five_member_discussion(suite):
    await suite.create("圆桌验收·五人讨论弱网重试")
    git = await asyncio.create_subprocess_exec("git", "init", "--quiet", cwd=suite.project.path)
    if await git.wait():
        raise RuntimeError("Could not initialize the isolated roundtable test repository")
    roles = [
        ("需求", "给出弱网重连时用户最需要的体验，区分只读请求和提交操作。"),
        ("架构", "先回应需求，再提出如何区分查询重试和写入重试，并说明幂等键的作用。"),
        ("开发", "先回应架构，再给出客户端何时显示待确认、何时可以重试的做法。"),
        ("测试", "先回应开发，再指出一个会触发重复提交的场景和对应验收标准。"),
        ("运维", "先回应测试，再提出上线观测指标，并点名协调助手汇总这次讨论。"),
    ]
    for index, (name, role) in enumerate(roles):
        if index == len(roles) - 1:
            handoff = ("写完后只在 follow_ups 中点名 coordinator_id，设置 summarize=true，"
                       "请求汇总五位成员的结论和上线验收标准。")
        else:
            next_name, next_role = roles[index + 1]
            handoff = (f"写完后只在 follow_ups 中点名可用成员「{next_name}」一次。"
                       f"请在点名任务里传一句你的结论，并请对方{next_role}")
        await suite.request("POST", f"{suite.route}/members", {
            "name": name, "engine": suite.engine, "model": suite.model,
            "provider_id": suite.provider, "thinking_effort": "low",
            "prompt": f"只做本轮的讨论，不改文件。用两三句话发言。{role}{handoff}",
        })
    state = await suite.snapshot()
    ids = {item["name"]: item["id"] for item in state["members"]}
    assert len(ids) == 6 and all(name in ids for name, _ in roles)

    delivery = await suite.browser_command({"send": {"content": (
        "讨论手机弱网重连后哪些请求可以自动重试、哪些情况需要用户确认。"
        "五位现有成员按需求、架构、开发、测试、运维的顺序接力。"
        "请只给「需求」一个分工，让他们按自己的讨论职责互相点名，最后由运维点名你总结。"
    )}})
    request = delivery["response"]
    key = request["round_id"]
    state = await suite.wait("五位成员的讨论尚未完成",
                             lambda s: round_status(s, key) == "succeeded" and not s["active_round_ids"],
                             timeout=170, terminal=key)
    actors = ["host", *(ids[name] for name, _ in roles)]
    replies = [item for item in state["messages"] if item.get("round_id") == key and item["role"] == "assistant"]
    assert [item.get("agent_id") for item in replies[:6]] == actors, "Expected five distinct speakers in handoff order"
    request_row = next(item for item in state["messages"] if item["id"] == request["message_id"])
    steps = [{"id": request_row["id"], "from": "", "mentions": []}]
    speaker_names = [request_row["author_name"], "协调", *(name for name, _ in roles)]
    previous = request_row
    for index, item in enumerate(replies):
        assert previous["id"] in {reference.get("message_id") for reference in item.get("references", [])}, (
            f"Message from {item.get('author_name')} did not cite the preceding speaker"
        )
        expected_target = [actors[index + 1]] if index < len(actors) - 1 else []
        if index == len(actors) - 1 and len(replies) > len(actors):
            expected_target = ["host"]
        assert [mention.get("agent_id") for mention in item.get("assignments", [])] == expected_target
        mentions = ["协调" if target == "host" else speaker_names[actors.index(target) + 1] for target in expected_target]
        steps.append({"id": item["id"], "from": speaker_names[index], "mentions": mentions})
        previous = item
    screenshots = await suite.capture("21-five-member-discussion", discussion=steps)
    assert len(replies) == 7 and replies[-1].get("agent_id") == "host", "The fifth member could not request coordinator synthesis"
    assert state["topic"] and state["topic"].get("summary"), "The coordinator did not save a discussion summary"
    screenshots += await suite.capture("22-five-member-summary", view="board")
    return {"round_id": key, "speaker_order": [*speaker_names, "协调"], "message_order": [step["id"] for step in steps],
            "screenshots": screenshots}


SCENARIOS = {
    "start_and_answer": start_and_answer,
    "clarification": clarification,
    "four_members": four_members,
    "member_mentions": member_mentions,
    "pause_resume": pause_resume,
    "stop_selected_member": stop_selected_member,
    "send_after_stop": send_after_stop,
    "add_architect_while_running": add_architect_while_running,
    "five_member_discussion": five_member_discussion,
}
