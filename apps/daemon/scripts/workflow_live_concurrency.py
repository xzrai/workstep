"""Real submission races, SQLite contention and task/project isolation."""
import asyncio
import copy
import json
import sqlite3
import threading
import time

from scripts.workflow_live_edges import marker, simple, start, reply
from scripts.workflow_live_scenarios import node, hold_task
from scripts.workflow_live_matrix import COVERAGE


async def same_flow_isolation(suite):
    task, workflow, token = await simple(suite)
    second = await suite.request("POST", "/api/task/create", {"title": "SameFlow" + marker(), "workflow_id": workflow,
        "description": "Second task marker " + marker(), "auto_start": False})
    await asyncio.gather(start(suite, task), start(suite, second["id"]))
    await reply(suite, task, token)
    await reply(suite, second["id"], token)
    first_binding, second_binding = await suite.binding(task), await suite.binding(second["id"])
    assert first_binding["session_id"] != second_binding["session_id"]
    return {"task_id": task, "second_task": second["id"], "checks": ["same exact workflow and stage", "simultaneous submissions", "distinct native sessions"]}


async def different_projects(suite):
    first = suite.project
    memory_path = first.workstep_dir / "MEMORY.md"
    previous_memory = await asyncio.to_thread(lambda: memory_path.read_text() if memory_path.exists() else None)
    other = await asyncio.to_thread(suite.manager.init_project, suite.output / "other-project", "OtherAcceptance")
    await asyncio.to_thread(other.path.joinpath("AGENTS.md").write_text,
        "Synthetic workflow acceptance only. Operate only on declared artifact files. Never inspect ancestor repositories, other projects, personal files or settings.\n")
    values = [marker(), marker()]
    tasks = []
    try:
        for project, token in zip((first, other), values):
            suite.project = project
            await asyncio.to_thread(project.workstep_dir.joinpath("MEMORY.md").write_text, "IsolationSecret=" + token)
            task, workflow = await suite.new_task([node(1, "verify", suite.state["endpoints"][0],
                outputs=[{"name": "same", "type": "text"}], prompt="Read IsolationSecret from this project's memory. "
                "Actually write it to declared same.txt. Reply exactly with IsolationSecret. Never inspect other projects.")])
            await start(suite, task)
            tasks.append((project, task, workflow, token))
        sessions = []
        for project, task, workflow, token in tasks:
            suite.project = project
            _, _, rows = await reply(suite, task, token)
            sessions.append((await suite.binding(task))["session_id"])
            assert not any(other_token in r.get("content", "") for other_token in values if other_token != token for r in rows)
            def files():
                return [p.read_text() for p in project.workstep_dir.joinpath("artifacts", workflow, task).rglob("same.txt")]
            assert await asyncio.to_thread(files) == [token]
        assert len(set(sessions)) == 2
        return {"task_id": tasks[0][1], "projects": [p.id for p, *_ in tasks], "sessions": sessions,
            "checks": ["two real project databases", "same stage/output filename", "concurrent native sessions", "project memory and output secrets do not cross"]}
    finally:
        suite.project = first
        if previous_memory is None:
            await asyncio.to_thread(memory_path.unlink, missing_ok=True)
        else:
            await asyncio.to_thread(memory_path.write_text, previous_memory)


async def simultaneous_followups(suite):
    task, _, token = await simple(suite)
    await start(suite, task)
    await reply(suite, task, token)
    requests = [{"content": "Reply exactly " + marker(), "request_id": marker()} for _ in range(3)]
    accepted = await asyncio.gather(*(suite.resume(task, **body) for body in requests))
    await suite.settled(task, "verify")
    rows = await suite.rows(task)
    users = [r for r in rows if r["role"] == "user" and r["content"] in {b["content"] for b in requests}]
    assert len(users) == 3 and len({r["id"] for r in users}) == 3, "concurrent followup original lost or duplicated"
    final = next(r for r in reversed(rows) if r["role"] == "assistant" and r["channel"] == "execution")
    latest = max(users, key=lambda row: row["sequence"])
    assert final["content"].strip() == latest["content"].removeprefix("Reply exactly "), "latest accepted requirement was lost"
    return {"task_id": task, "receipts": accepted, "user_ids": [r["id"] for r in users], "checks": ["three different request keys", "each original exactly once", "latest accepted instruction wins"]}


async def active_workflow_edit(suite):
    task, _ = await hold_task(suite, 30)
    configuration = await suite.request("GET", f"/api/task/{task}/workflow")
    await suite.request("PUT", f"/api/task/{task}/workflow", {"workflow": configuration["workflow"], "revision": configuration["revision"]}, expected=409)
    await suite.request("POST", f"/api/task/{task}/step/verify/cancel")
    await suite.settled(task, "verify", wanted=("cancelled", "stopped"))
    configuration = await suite.request("GET", f"/api/task/{task}/workflow")
    invalid = copy.deepcopy(configuration["workflow"])
    invalid["nodes"] = []
    await suite.request("PUT", f"/api/task/{task}/workflow", {"workflow": invalid, "revision": configuration["revision"]}, expected=422)
    renamed = copy.deepcopy(configuration["workflow"])
    renamed["nodes"][0]["type"] = "renamed"
    await suite.request("PUT", f"/api/task/{task}/workflow", {"workflow": renamed, "revision": configuration["revision"]}, expected=422)
    valid = copy.deepcopy(configuration["workflow"])
    token = marker()
    valid["nodes"][0].update(prompt="Reply exactly " + token, review={"mode": "manual"})
    await suite.request("PUT", f"/api/task/{task}/workflow", {"workflow": valid, "revision": configuration["revision"]})
    await suite.resume(task, "SKIP_HOLD. Follow the updated task-local stage requirement.", reset_step=True)
    await reply(suite, task, token, wanted=("awaiting_review",))
    reviews = (await suite.request("GET", f"/api/task/{task}/reviews"))["reviews"]
    pending = next(r for r in reviews if r["status"] == "pending")
    await suite.request("POST", f"/api/task/{task}/steps/verify/review/approve", {"review_run_id": pending["id"]})
    await suite.settled(task, "verify")
    return {"task_id": task, "checks": ["real active tool blocks flow editing", "source step identity protected against delete/rename", "stopped flow can change prompt and review mode", "real re-execution enters new manual review"]}


async def sqlite_contention(suite):
    from models.base import db_proxy
    database_path = await suite.manager.run_db(suite.project.id, lambda _p: db_proxy.current_database.database)
    task, _, token = await simple(suite)
    entered, release = threading.Event(), threading.Event()
    def lock():
        with sqlite3.connect(database_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            entered.set()
            release.wait(5)
            connection.rollback()
    locking = asyncio.create_task(asyncio.to_thread(lock))
    assert await asyncio.to_thread(entered.wait, 2)
    writing = asyncio.create_task(suite.request("PATCH", f"/api/task/{task}", {"description": "Actual SQLite contention " + marker()}))
    latencies = []
    try:
        for _ in range(5):
            began = time.monotonic()
            response = await suite.http.get("/api/health")
            latencies.append(time.monotonic() - began)
            assert response.status_code == 200
            await asyncio.sleep(0.05)
        assert not writing.done(), "write did not encounter the actual external SQLite lock"
        assert max(latencies) < 0.3, "database lock blocked event loop health checks"
    finally:
        release.set()
        await locking
        await writing
    await start(suite, task)
    await reply(suite, task, token)
    return {"task_id": task, "health_latency_seconds": latencies, "checks": ["separate sqlite connection owns real write lock", "HTTP writer waits", "health remains responsive", "write and real model succeed after release"]}


def register(scenarios):
    operations = {
        "same_flow_isolation": (same_flow_isolation, ["24.01"]),
        "different_projects": (different_projects, ["24.03", "24.05", "24.06"]),
        "simultaneous_followups": (simultaneous_followups, ["18.02"]),
        "active_workflow_edit": (active_workflow_edit, ["27.01", "27.02", "27.04"]),
        "sqlite_contention": (sqlite_contention, ["28.05"]),
    }
    for name, (operation, cases) in operations.items():
        scenarios[name] = operation
        COVERAGE[name] = cases
