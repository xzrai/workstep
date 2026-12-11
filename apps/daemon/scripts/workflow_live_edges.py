"""Additional live API/model scenarios. All task state is produced by public operations."""
import asyncio
import copy
from datetime import datetime, timedelta, timezone
import json
import secrets
import time

from scripts.workflow_live_scenarios import node, require, switch_endpoint, receipt_prompt, ScenarioBlocked
from scripts.workflow_live_contracts import check_user_delivery
from scripts.workflow_live_matrix import COVERAGE


def marker():
    return "ACCEPT_" + secrets.token_hex(8)


async def simple(suite, **options):
    token = marker()
    task, workflow = await suite.new_task([node(1, "verify", suite.state["endpoints"][0],
        prompt="Reply exactly " + token + ". Later user instructions take precedence.", **options)])
    return task, workflow, token


async def start(suite, task):
    return await suite.request("POST", "/api/task/run", {"task_id": task, "prompt": "Execute the declared stage requirement."})


async def reply(suite, task, token, wanted=("passed",)):
    detail = await suite.settled(task, "verify", wanted=wanted)
    rows = await suite.rows(task)
    result = next(row for row in reversed(rows) if row["role"] == "assistant" and row["channel"] == "execution")
    assert result["content"].strip() == token, f"Wrong actual model reply: {result['content'][:300]}"
    return detail, result, rows


async def creation_guards(suite):
    empty, _ = await suite.new_task([])
    await suite.request("POST", "/api/task/run", {"task_id": empty, "prompt": "must reject"}, expected=404)
    await suite.request("POST", "/api/task/run", {}, expected=422)
    await suite.request("POST", "/api/workflow/create", {"name": "InvalidGraph", "steps": {
        "nodes": [node(1, "verify", suite.state["endpoints"][0])],
        "connections": [{"from": 1, "to": 99}],
    }}, expected=422)
    task, _, token = await simple(suite)
    first = await start(suite, task)
    await suite.request("POST", "/api/task/run", {"task_id": task, "prompt": "duplicate"}, expected=409)
    detail, _, rows = await reply(suite, task, token)
    assert detail["status"] == "completed"
    assert len([r for r in rows if r["role"] == "assistant" and r["channel"] == "execution"]) == 1
    return {"task_id": task, "run_id": first["run_id"], "checks": ["empty/invalid definitions rejected", "duplicate start rejected", "one real execution"]}


async def configuration_guards(suite):
    task, _, token = await simple(suite)
    await suite.request("PATCH", f"/api/task/{task}/step/verify/config", {"engine": "acceptance_missing_engine"}, expected=422)
    await suite.request("PATCH", f"/api/task/{task}/step/verify/config", {}, expected=422)
    await suite.request("PATCH", f"/api/task/{task}/step/verify/config", {
        "engine": suite.state["endpoints"][0]["engine"], "config": {"not_a_supported_field": "x"}}, expected=422)
    await start(suite, task)
    await reply(suite, task, token)
    return {"task_id": task, "checks": ["unknown engine rejected", "missing engine rejected", "unknown config fields rejected", "valid original still executes"]}


async def engine_switch_back(suite):
    return await switch_endpoint(suite, suite.state["endpoints"][0])


async def provider_switch_back(suite):
    primary = suite.state["endpoints"][0]
    target = {**primary, "provider": suite.state["switch_provider"], "model": suite.state["switch_model"]}
    if require(suite, "endpoint") != target:
        await switch_endpoint(suite, target)
    return await switch_endpoint(suite, primary)


async def reset_default(suite):
    from scripts.workflow_live_scenarios import reset_session
    require(suite, "context_bootstrap")
    current = suite.state["endpoint"]
    primary = suite.state["endpoints"][0]
    if (current["engine"], current["provider"]) != (primary["engine"], primary["provider"]):
        await switch_endpoint(suite, primary)
    return await reset_session(suite)


async def multiline_followups(suite):
    task, _, token = await simple(suite)
    await start(suite, task)
    await reply(suite, task, token)
    values = []
    for index in range(3):
        new = marker()
        content = f"用户第 {index + 1} 次追加，保留换行与符号 <>&\n" + ("测试长文本。" * (500 if index == 1 else 1)) + "\nReply exactly " + new
        await suite.resume(task, content)
        _, response, rows = await reply(suite, task, new)
        check_user_delivery(rows, suite.events, content, response["id"])
        values.append(response["id"])
    return {"task_id": task, "response_ids": values, "checks": ["three sequential followups", "multiline unicode exact original", "long text delivered"]}


async def review_races(suite):
    task, _, token = await simple(suite, review={"mode": "manual", "maxRetries": 1})
    await start(suite, task)
    await reply(suite, task, token, wanted=("awaiting_review",))
    await suite.capture(task, "review-awaiting")
    reviews = (await suite.request("GET", f"/api/task/{task}/reviews"))["reviews"]
    old = next(row for row in reviews if row["status"] == "pending")
    revised = marker()
    await suite.request("POST", f"/api/task/{task}/steps/verify/review/reject", {
        "review_run_id": old["id"], "comment": "Reply exactly " + revised})
    await reply(suite, task, revised, wanted=("awaiting_review",))
    await suite.request("POST", f"/api/task/{task}/steps/verify/review/approve", {"review_run_id": old["id"]}, expected=409)
    reviews = (await suite.request("GET", f"/api/task/{task}/reviews"))["reviews"]
    pending = next(row for row in reviews if row["status"] == "pending")
    body = {"review_run_id": pending["id"]}
    await suite.request("POST", f"/api/task/{task}/steps/verify/review/approve", body)
    await suite.settled(task, "verify")
    duplicate = await suite.request("POST", f"/api/task/{task}/steps/verify/review/approve", body)
    assert duplicate["resumed"] is False, "duplicate decision started another run"
    final = (await suite.request("GET", f"/api/task/{task}/reviews"))["reviews"]
    assert len(final) == len(reviews), "duplicate decision created a review"
    return {"task_id": task, "old_review": old["id"], "new_review": pending["id"], "checks": ["stale review rejected", "same decision idempotent without another run"]}


async def review_stop(suite):
    task, _, token = await simple(suite, review={"mode": "manual"})
    await start(suite, task)
    await reply(suite, task, token, wanted=("awaiting_review",))
    await suite.capture(task, "review-before-cancel")
    await suite.request("POST", "/api/task/cancel", {"task_id": task})
    detail = await suite.request("GET", f"/api/task/{task}")
    assert detail["status"] in {"cancelled", "stopped"}, detail["status"]
    reviews = (await suite.request("GET", f"/api/task/{task}/reviews"))["reviews"]
    assert not any(row["status"] == "pending" for row in reviews), "stopped task retained actionable review"
    await suite.request("POST", "/api/task/cancel", {"task_id": task})
    return {"task_id": task, "checks": ["review waiting cancelled", "no pending decisions", "repeat stop safe"]}


async def concurrent_tasks(suite):
    tasks = [await simple(suite) for _ in range(3)]
    await asyncio.gather(*(start(suite, task) for task, _, _ in tasks))
    bindings = []
    for task, _, token in tasks:
        _, _, rows = await reply(suite, task, token)
        assert not any(other in row.get("content", "") for _, _, other in tasks if other != token for row in rows)
        bindings.append((await suite.binding(task))["session_id"])
    assert len(set(bindings)) == 3, "native sessions were shared between tasks"
    return {"task_id": tasks[0][0], "tasks": [task for task, _, _ in tasks], "sessions": bindings,
            "checks": ["three overlapping task submissions", "same stage names", "distinct native sessions and message tokens"]}


async def workflow_revisions(suite):
    task, workflow, old = await simple(suite)
    configuration = await suite.request("GET", f"/api/task/{task}/workflow")
    # The shared source changes before either task starts; both must execute the current source.
    new = marker()
    await suite.request("PATCH", f"/api/workflow/{workflow}/step/verify/prompt", {"prompt": "Reply exactly " + new})
    task2 = await suite.request("POST", "/api/task/create", {"title": "Version" + secrets.token_hex(4), "workflow_id": workflow, "auto_start": False})
    await start(suite, task)
    await reply(suite, task, new)
    await start(suite, task2["id"])
    await reply(suite, task2["id"], new)
    current = await suite.request("GET", f"/api/task/{task}/workflow")
    assert configuration["revision"] != current["revision"], "workflow revision did not reflect source update"
    await suite.request("PUT", f"/api/task/{task}/workflow", {
        "revision": configuration["revision"], "workflow": configuration["workflow"]}, expected=409)
    return {"task_id": task, "second_task": task2["id"], "old_marker": old, "new_marker": new,
            "checks": ["existing unstarted and new task use updated source", "stale revision rejected"]}


async def scheduled_trigger(suite):
    import main
    from services.schedule import ScheduleModule
    task, _, token = await simple(suite)
    due = datetime.now(timezone.utc) + timedelta(seconds=2)
    await suite.request("PATCH", f"/api/task/{task}/scheduled-start", {"scheduled_start_at": due.isoformat()})
    scheduler = ScheduleModule(suite.manager, main.task_service, suite.runtime)
    try:
        await scheduler.tick(datetime.now(timezone.utc))
        detail = await suite.request("GET", f"/api/task/{task}")
        assert detail["status"] == "ready", "timer fired early"
        await asyncio.sleep(max(0, (due - datetime.now(timezone.utc)).total_seconds()) + 0.1)
        await scheduler.tick(datetime.now(timezone.utc))
        await reply(suite, task, token)
        await scheduler.tick(datetime.now(timezone.utc))
        rows = await suite.rows(task)
        assert len([r for r in rows if r["role"] == "assistant" and r["channel"] == "execution"]) == 1
    finally:
        await scheduler.shutdown()
    return {"task_id": task, "scheduled_at": due.isoformat(), "checks": ["real wall clock timer", "production scheduler dispatch", "no duplicate on next tick"]}


async def cli_trigger(suite):
    task, _, token = await simple(suite)
    process = await asyncio.create_subprocess_exec(__import__('sys').executable, "-m", "cli", "task", "run", "--task", task,
        "--project", suite.project.id, "--json",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    stdout, stderr = await process.communicate()
    assert process.returncode == 0, stderr.decode(errors="replace")[-1000:] + stdout.decode(errors="replace")[-1000:]
    await reply(suite, task, token)
    return {"task_id": task, "checks": ["actual CLI subprocess", "production task HTTP dispatch", "real model reply"]}


async def history_pagination(suite):
    task = require(suite, "context_task")
    all_rows = await suite.rows(task)
    pages = []
    offset = 0
    while offset < len(all_rows):
        result = await suite.request("GET", f"/api/task/{task}/history?limit=3&offset={offset}")
        batch = result["messages"]
        assert batch, "history pagination ended before all rows"
        pages.extend(batch)
        offset += len(batch)
    assert len({row["id"] for row in pages}) == len(all_rows), "pages lost or duplicated messages"
    assert {row["id"] for row in pages} == {row["id"] for row in all_rows}
    return {"task_id": task, "messages": len(all_rows), "pages": (offset + 2) // 3}


async def repeat_reconnect(suite):
    from scripts.workflow_live_scenarios import reconnect_history
    evidence = []
    for _ in range(3):
        evidence.append(await reconnect_history(suite))
    return {"task_id": suite.state["context_task"], "cycles": evidence}


OPERATIONS = {
    "creation_guards": (creation_guards, ["01.01", "01.03", "01.04", "01.05", "27.06"]),
    "configuration_guards": (configuration_guards, ["06.04"]),
    "engine_switch_back": (engine_switch_back, ["06.02"]),
    "provider_switch_back": (provider_switch_back, ["05.02"]),
    "reset_default": (reset_default, ["08.01"]),
    "multiline_followups": (multiline_followups, ["03.03"]),
    "review_races": (review_races, ["12.04", "12.05"]),
    "review_stop": (review_stop, ["13.03", "13.05", "18.04"]),
    "concurrent_tasks": (concurrent_tasks, ["01.06", "24.02", "24.04"]),
    "workflow_revisions": (workflow_revisions, ["27.05"]),
    "scheduled_trigger": (scheduled_trigger, ["26.01", "26.05"]),
    "cli_trigger": (cli_trigger, ["26.03"]),
    "history_pagination": (history_pagination, ["19.05"]),
    "repeat_reconnect": (repeat_reconnect, ["20.04"]),
}


def register(scenarios):
    for name, (operation, cases) in OPERATIONS.items():
        scenarios[name] = operation
        COVERAGE[name] = cases
