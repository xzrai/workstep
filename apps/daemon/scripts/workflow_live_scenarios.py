"""Real user operations on synthetic workflows with production engines."""
import asyncio
import json
import secrets
import shlex
import sys
import time

from scripts.workflow_live_contracts import check_receipt, check_user_delivery, check_session_transition


class ScenarioBlocked(RuntimeError):
    pass


def require(suite, key):
    if key not in suite.state:
        raise ScenarioBlocked(f"Prerequisite did not pass: {key}")
    return suite.state[key]


def node(number, key, endpoint, **options):
    return {"id": number, "type": key, "engine": endpoint["engine"], "model": endpoint["model"],
            "config": {"provider_id": endpoint["provider"]}, "review": {"mode": "skip"}, **options}


def receipt_prompt(marker):
    return (
        f"This is a synthetic context acceptance step. StageToken={marker}. "
        "Reply with exactly one JSON object with keys task, stage, memory, upstream, history. "
        "Use TaskToken from the task description, StageToken from this step, and MemoryToken from project memory. "
        "Read only the declared upstream source.txt artifact to obtain UpstreamToken. "
        "Use SessionSecret from current or previous conversation turns for history; if absent use UNSET. "
        "When a handoff reference is supplied, read that exact log to recover SessionSecret. "
        "Never search directories, other sessions, databases, or previous artifact files for missing context. "
        "Do not write files. No explanations, Markdown, or extra keys. "
        "Put the complete JSON object inside the following tags, each on its own line:\n<json>\n</json>"
    )


REVIEW = {"mode": "auto", "maxRetries": 0, "prompt": (
    "Inspect the execution result without modifying files. Pass only if it contains a single JSON object "
    "wrapped in <json> and </json> on separate lines, containing non-empty strings for task, stage, memory, upstream, history. "
    "No code changes or tests are required by this synthetic step."
)}


async def context_bootstrap(suite):
    endpoint = suite.state["endpoints"][0]
    if not endpoint["resume"]:
        raise ScenarioBlocked("The selected primary engine does not support native resume")
    tokens = {key: key.upper() + "-" + secrets.token_hex(8)
              for key in ("task", "stage", "memory", "upstream", "history")}
    await asyncio.to_thread(suite.project.workstep_dir.joinpath("MEMORY.md").write_text, "MemoryToken=" + tokens["memory"])
    await asyncio.to_thread(suite.project.path.joinpath("AGENTS.md").write_text,
        "Synthetic workflow acceptance workspace. Operate only on declared artifact paths and the exact "
        "explicitly requested acceptance_*.py fixture commands. Never inspect ancestor repositories or personal files. "
        "Do not change settings, send messages, install packages, or perform Git operations.\n"
    )
    source = node(1, "source", endpoint, outputs=[{"name": "source", "type": "text"}],
                  prompt=f"Write exactly UpstreamToken={tokens['upstream']} to the declared source.txt output. "
                         "Actually create the file with a tool. Do not merely describe it. Reply SOURCE_READY.")
    verify = node(2, "verify", endpoint, autoStart=False, inputs=[{"name": "source"}],
                  prompt=receipt_prompt(tokens["stage"]), review=REVIEW)
    task_id, workflow_id = await suite.new_task([source, verify], [{"from": 1, "fromPort": 0, "to": 2, "toPort": 0}],
                                             "TaskToken=" + tokens["task"])
    await suite.request("POST", "/api/task/run", {"task_id": task_id, "prompt": "Create the declared upstream artifact."})
    await suite.settled(task_id, "source")
    source_rows = await suite.rows(task_id)
    assert not any(row.get("step_key") == "verify" and row.get("role") == "assistant" for row in source_rows)
    content = "SessionSecret=" + tokens["history"] + ". Read the upstream file and return the context receipt."
    await suite.resume(task_id, content, allow_pending=True)
    reply, rows = await suite.receipt(task_id, tokens)
    check_user_delivery(rows, suite.events, content, reply["id"])
    user = next(row for row in rows if row["role"] == "user" and row["content"] == content)
    assert user.get("author_name") == "WorkflowAcceptance", "authenticated local author attribution lost"
    assert reply.get("session_id"), "native execution session was not persisted"
    assert tokens["task"] in reply["prompt"] and tokens["stage"] in reply["prompt"], "initial prompt is incomplete"
    assert "You are executing one step in a WorkStep workflow." in reply["prompt"], "system rules missing"
    binding = await suite.binding(task_id)
    assert binding["review_session_id"] != binding["session_id"], "review is using the execution session"
    suite.state.update(context_task=task_id, workflow_id=workflow_id, tokens=tokens,
                       binding=binding, endpoint=endpoint, context_bootstrap=True)
    return {"task_id": task_id, "workflow_id": workflow_id, "binding": binding,
            "checks": ["real tool writes upstream", "manual downstream start", "real automatic review",
                       "system/stage/task/memory/upstream/history received", "user HTTP+WS+history agreement"]}


async def native_followup(suite):
    require(suite, "context_bootstrap")
    task_id = suite.state["context_task"]
    content = "Continue the same conversation. Return the context receipt without changing any token."
    before = await suite.binding(task_id)
    await suite.resume(task_id, content)
    reply, rows = await suite.receipt(task_id, suite.state["tokens"])
    assert "SessionSecret=" + suite.state["tokens"]["history"] not in reply["prompt"], "old user request was re-injected instead of native resume"
    check_user_delivery(rows, suite.events, content, reply["id"])
    endpoint = suite.state["endpoint"]
    after = await suite.binding(task_id)
    check_session_transition(before, after, engine=endpoint["engine"], provider=endpoint["provider"], fresh=False)
    suite.state["native_followup"] = True
    return {"task_id": task_id, "before": before, "after": after}


async def switch_endpoint(suite, target):
    require(suite, "context_bootstrap")
    task_id = suite.state["context_task"]
    before = await suite.binding(task_id)
    await suite.request("PATCH", f"/api/task/{task_id}/step/verify/config", {
        "engine": target["engine"], "model": target["model"],
        "config": {"provider_id": target["provider"]}, "context_mode": "smart",
    })
    content = (
        "SWITCH_" + secrets.token_hex(6) + ": Continue the original task. Read the handoff log "
        "to recover SessionSecret. Call the tools without any commentary or progress messages. "
        "The first visible text must be <json> on its own line. Return only the complete receipt "
        "in that envelope, with no text before or after it."
    )
    await suite.resume(task_id, content)
    reply, rows = await suite.receipt(task_id, suite.state["tokens"])
    check_user_delivery(rows, suite.events, content, reply["id"])
    after = await suite.binding(task_id)
    check_session_transition(before, after, engine=target["engine"], provider=target["provider"], fresh=True)
    assert after["pending_handoff_json"] is None, "handoff was not consumed"
    assert "<workstep_context_handoff>" in reply["prompt"], "handoff reference missing"
    assert suite.state["tokens"]["stage"] in reply["prompt"], "stage instructions were not reinjected"
    assert suite.state["tokens"]["task"] in reply["prompt"], "task context was not reinjected"
    suite.state["endpoint"] = target
    return {"task_id": task_id, "before": before, "after": after, "target": target}


async def provider_switch(suite):
    provider = suite.state.get("switch_provider")
    model = suite.state.get("switch_model")
    if not provider or not model:
        raise ScenarioBlocked("Select an existing --switch-provider and its --switch-model")
    target = {**require(suite, "endpoint"), "provider": provider, "model": model}
    if target["provider"] == suite.state["endpoint"]["provider"]:
        raise ScenarioBlocked("Provider switch requires two distinct provider IDs")
    return await switch_endpoint(suite, target)


async def engine_switch(suite):
    endpoints = suite.state["endpoints"]
    if len(endpoints) < 2:
        raise ScenarioBlocked("Select a second --engine for a real engine switch")
    return await switch_endpoint(suite, endpoints[1])


async def reset_session(suite):
    require(suite, "context_bootstrap")
    task_id = suite.state["context_task"]
    before = await suite.binding(task_id)
    await suite.resume(task_id, "Use a fresh conversation. Return the context receipt; no SessionSecret is supplied.", reset_step=True)
    expected = {**suite.state["tokens"], "history": "UNSET"}
    reply, _rows = await suite.receipt(task_id, expected)
    after = await suite.binding(task_id)
    assert after["session_id"] != before["session_id"], "explicit reset reused the execution session"
    assert "<workstep_context_handoff>" not in reply["prompt"], "explicit reset imported old conversation history"
    suite.state["tokens"] = expected
    return {"task_id": task_id, "old_session": before["session_id"], "new_session": after["session_id"]}


async def context_changes(suite):
    require(suite, "context_bootstrap")
    tokens = {**suite.state["tokens"], **{key: key.upper() + "-" + secrets.token_hex(8) for key in ("task", "stage", "memory")}}
    task_id, workflow_id = suite.state["context_task"], suite.state["workflow_id"]
    await asyncio.to_thread(suite.project.workstep_dir.joinpath("MEMORY.md").write_text, "MemoryToken=" + tokens["memory"])
    await suite.request("PATCH", f"/api/task/{task_id}", {"description": "TaskToken=" + tokens["task"]})
    await suite.request("PATCH", f"/api/workflow/{workflow_id}/step/verify/prompt", {"prompt": receipt_prompt(tokens["stage"])})
    before = await suite.binding(task_id)
    await suite.resume(task_id, "Use the latest task, project memory and stage requirements. Return the context receipt.")
    await suite.receipt(task_id, tokens)
    after = await suite.binding(task_id)
    assert before["session_id"] == after["session_id"], "background change unnecessarily reset the session"
    suite.state["tokens"] = tokens
    return {"task_id": task_id, "checks": ["task description update", "project memory update", "stage requirement update", "same native session"]}


async def idempotent_resume(suite):
    require(suite, "context_bootstrap")
    task_id = suite.state["context_task"]
    key = "acceptance-" + secrets.token_hex(8)
    before = await suite.rows(task_id)
    body = {"handoff": "smart", "request_id": key}
    content = "Return the current context receipt once for this idempotent continuation."
    first = await suite.resume(task_id, content, **body)
    second = await suite.resume(task_id, content, **body)
    assert first == second, "same request key returned a different receipt"
    reply, rows = await suite.receipt(task_id, suite.state["tokens"])
    third = await suite.resume(task_id, content, **body)
    assert first == third, "completed request key started a second operation"
    check_user_delivery(rows, suite.events, content, reply["id"])
    assert len([row for row in rows if row.get("content") == content and row.get("role") == "user"]) == 1
    return {"task_id": task_id, "request_key": key, "history_before": len(before), "history_after": len(rows)}


async def hold_task(suite, seconds):
    endpoint = suite.state["endpoints"][0]
    prefix = "hold_" + secrets.token_hex(6)
    script = suite.project.path / "acceptance_hold.py"
    await asyncio.to_thread(script.write_text, "import os,sys,time\nfrom pathlib import Path\n"
                      "Path(sys.argv[1]+'.started').write_text(str(os.getpid()))\n"
                      "time.sleep(float(sys.argv[2]))\nprint('HOLD_DONE')\n")
    command = shlex.join([sys.executable, str(script), prefix, str(seconds)])
    task_id, _workflow_id = await suite.new_task([node(1, "verify", endpoint,
        prompt=f"Execute exactly this harmless acceptance command first: {command}. "
               "Afterward reply HOLD_DONE. If a later user message explicitly says SKIP_HOLD, do not run it again.")])
    await suite.request("POST", "/api/task/run", {"task_id": task_id, "prompt": "Run the harmless hold command."})
    path = suite.project.path / (prefix + ".started")
    deadline = time.monotonic() + suite.timeout
    while not await asyncio.to_thread(path.exists) and time.monotonic() < deadline:
        await asyncio.sleep(0.1)
    assert await asyncio.to_thread(path.exists), "real engine did not run the hold command"
    return task_id, path


async def live_message(suite):
    if not suite.state["endpoints"][0]["live"]:
        raise ScenarioBlocked("Primary engine declares no live message capability")
    task_id, _path = await hold_task(suite, 6)
    marker = "LIVE_" + secrets.token_hex(8)
    content = "SKIP_HOLD. Reply exactly " + marker + " instead of HOLD_DONE."
    await suite.request("POST", f"/api/task/{task_id}/step/verify/message", {"content": content})
    await suite.settled(task_id, "verify")
    rows = await suite.rows(task_id)
    reply = next(row for row in reversed(rows) if row["role"] == "assistant" and row["channel"] == "execution")
    assert marker in reply["content"], "live user instruction was not delivered to the real model"
    check_user_delivery(rows, suite.events, content, reply["id"])
    return {"task_id": task_id, "reply_id": reply["id"], "checks": ["real tool active", "live injection", "user event body", "saved ordering"]}


async def stop_resume(suite):
    task_id, path = await hold_task(suite, 30)
    health_latencies = []
    for _ in range(3):
        started = time.monotonic()
        response = await suite.http.get("/api/health")
        health_latencies.append(time.monotonic() - started)
        assert response.status_code == 200, "health failed while a real tool was running"
    assert max(health_latencies) < 0.5, "event loop blocked during a real tool call"
    before = await suite.binding(task_id)
    endpoint = suite.state["endpoints"][0]
    rejected = await suite.request("PATCH", f"/api/task/{task_id}/step/verify/config", {
        "engine": endpoint["engine"], "model": endpoint["model"], "config": {},
    }, expected=409)
    await suite.request("POST", f"/api/task/{task_id}/step/verify/cancel")
    await suite.settled(task_id, "verify", wanted=("cancelled", "stopped"))
    cutoff = len(suite.events)
    marker = "RESUMED_" + secrets.token_hex(8)
    await suite.resume(task_id, "SKIP_HOLD. Reply exactly " + marker)
    await suite.settled(task_id, "verify")
    rows = await suite.rows(task_id)
    reply = next(row for row in reversed(rows) if row["role"] == "assistant" and row["channel"] == "execution")
    assert marker in reply["content"], "stopped workflow did not accept continuation"
    import psutil
    pid = int(await asyncio.to_thread(path.read_text))
    alive = await asyncio.to_thread(lambda: psutil.pid_exists(pid) and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE)
    assert not alive, "the stopped acceptance tool process is still alive"
    assert not any(e.get("task_id") == task_id and "HOLD_DONE" in str(e.get("delta", ""))
                   for e in suite.events[cutoff:]), "cancelled tool emitted a late completion"
    after = await suite.binding(task_id)
    if before["session_id"] and endpoint["resume"]:
        assert after["session_id"] == before["session_id"], "stop silently reset the native session"
    return {"task_id": task_id, "active_config_rejected": bool(rejected), "stopped_tool_pid": pid,
            "before": before, "after": after, "health_latency_seconds": health_latencies}


async def manual_review(suite):
    endpoint = suite.state["endpoints"][0]
    first, revised = "FIRST_" + secrets.token_hex(6), "REVISED_" + secrets.token_hex(6)
    task_id, _workflow_id = await suite.new_task([node(1, "verify", endpoint,
        prompt="Reply exactly " + first + ". Later user or review feedback overrides this original value.",
        review={"mode": "manual", "maxRetries": 1})])
    await suite.request("POST", "/api/task/run", {"task_id": task_id, "prompt": "Return the requested receipt."})
    await suite.settled(task_id, "verify", wanted=("awaiting_review",))
    reviews = (await suite.request("GET", f"/api/task/{task_id}/reviews"))["reviews"]
    old = next(row for row in reversed(reviews) if row["status"] == "pending")
    await suite.request("POST", f"/api/task/{task_id}/steps/verify/review/reject", {
        "review_run_id": old["id"], "comment": "Reply exactly " + revised + " instead of the original value.",
    })
    await suite.settled(task_id, "verify", wanted=("awaiting_review",))
    rows = await suite.rows(task_id)
    reply = next(row for row in reversed(rows) if row["role"] == "assistant" and row["channel"] == "execution")
    assert revised in reply["content"], "review feedback did not reach the real engine"
    reviews = (await suite.request("GET", f"/api/task/{task_id}/reviews"))["reviews"]
    pending = next(row for row in reversed(reviews) if row["status"] == "pending")
    assert pending["id"] != old["id"], "review retry reused the old decision identity"
    await suite.request("POST", f"/api/task/{task_id}/steps/verify/review/approve", {"review_run_id": pending["id"]})
    detail = await suite.settled(task_id, "verify")
    assert detail["status"] == "completed", "approved final step did not close its task"
    return {"task_id": task_id, "rejected_review": old["id"], "approved_review": pending["id"]}


async def reconnect_history(suite):
    require(suite, "context_bootstrap")
    task_id = suite.state["context_task"]
    content = "RECONNECT_" + secrets.token_hex(6) + ": return the unchanged context receipt."
    await suite.disconnect()
    try:
        await suite.resume(task_id, content)
        reply, rows = await suite.receipt(task_id, suite.state["tokens"])
        user = next(row for row in rows if row["role"] == "user" and row["content"] == content)
        assert user["sequence"] < reply["sequence"], "history recovery lost user/reply order"
        assert not any(event.get("messageId") == user["id"] for event in suite.events), "socket did not actually disconnect"
    finally:
        await suite.connect()
    recovered = await suite.rows(task_id)
    assert next(row for row in recovered if row["id"] == user["id"])["content"] == content
    suite.state["missed_user_id"] = user["id"]
    return {"task_id": task_id, "missed_user_id": user["id"], "reply_id": reply["id"],
            "checks": ["real socket disconnected", "real model finished offline from client", "persisted original user recovered"]}


async def runtime_restart(suite):
    require(suite, "context_bootstrap")
    import main
    from engines.core.session_pool import close_session_pools
    from engines.codex_sdk_clients import close_codex_clients
    from services.workflow_runtime import WorkflowRuntime
    task_id = suite.state["context_task"]
    before = await suite.binding(task_id)
    await suite.runtime.shutdown()
    await close_codex_clients()
    await close_session_pools()
    suite.runtime = WorkflowRuntime(main.event_bus, suite.manager)
    main.workflow_runtime = suite.runtime
    await suite.resume(task_id, "The workflow runtime restarted. Return the unchanged context receipt.")
    await suite.receipt(task_id, suite.state["tokens"])
    after = await suite.binding(task_id)
    assert before["session_id"] == after["session_id"], "runtime reconstruction lost persisted native session"
    return {"task_id": task_id, "before": before, "after": after,
            "checks": ["new production workflow runtime", "native process pools closed", "same persisted session resumed"]}


async def parallel_join(suite, shared_name=False, delay_side=None):
    endpoint = suite.state["endpoints"][0]
    markers = ["LEFT_" + secrets.token_hex(8), "RIGHT_" + secrets.token_hex(8)]
    nodes = [node(index + 1, key, endpoint, outputs=[{"name": "shared" if shared_name else key, "type": "text"}],
                  prompt=f"Actually write exactly {marker} to the declared {'shared' if shared_name else key}.txt output. Reply DONE.")
             for index, (key, marker) in enumerate(zip(("left", "right"), markers))]
    if delay_side:
        script = suite.project.path / "acceptance_order.py"
        await asyncio.to_thread(script.write_text, "import time\ntime.sleep(20)\n")
        import shlex
        import sys
        nodes[0 if delay_side == "left" else 1]["prompt"] = (
            "First execute exactly " + shlex.join([sys.executable, str(script)]) + ". Then "
            + nodes[0 if delay_side == "left" else 1]["prompt"])
    nodes.append(node(3, "verify", endpoint, inputs=[{"name": "left"}, {"name": "right"}],
                      prompt="Read both declared upstream input files. Reply with exactly a JSON array containing "
                             "the left file content followed by the right file content. No explanation."))
    task_id, _workflow_id = await suite.new_task(nodes, [
        {"from": 1, "fromPort": 0, "to": 3, "toPort": 0},
        {"from": 2, "fromPort": 0, "to": 3, "toPort": 1},
    ])
    await suite.request("POST", "/api/task/run", {"task_id": task_id, "prompt": "Run the complete parallel workflow."})
    detail = await suite.settled(task_id, "verify")
    assert all(row["status"] == "passed" for row in detail["steps"]), "join ran before both branches passed"
    rows = await suite.rows(task_id)
    reply = next(row for row in reversed(rows) if row["step_key"] == "verify" and row["role"] == "assistant")
    assert json.loads(reply["content"]) == markers, "join read incorrect branch artifacts"
    from models import StepRun, WorkflowRun
    def read(_project):
        return [{"step": row.step_key, "started": row.started_at.isoformat(), "ended": row.ended_at.isoformat()}
                for row in StepRun.select().join(WorkflowRun).where(WorkflowRun.task == task_id)]
    timing = await suite.manager.run_db(suite.project.id, read)
    join = next(row for row in timing if row["step"] == "verify")
    branches = [row for row in timing if row["step"] != "verify"]
    assert max(row["started"] for row in branches) < min(row["ended"] for row in branches), "branches did not actually overlap"
    assert len([row for row in timing if row["step"] == "verify"]) == 1, "join executed more than once"
    assert all(row["ended"] <= join["started"] for row in timing if row["step"] != "verify"), "join started too early"
    if delay_side:
        assert max(branches, key=lambda r: r["ended"])["step"] == delay_side, "controlled branch delay did not change completion order"
    return {"task_id": task_id, "timing": timing, "checks": ["two real branches", "join input routing", "join waits for predecessors"]}


async def frontend_replay(suite):
    web = __import__("pathlib").Path(__file__).resolve().parents[2] / "web"
    process = await asyncio.create_subprocess_exec("node", "--no-experimental-global-navigator", "--loader",
        "./scripts/test-loader.mjs", "scripts/check-workflow-trace.ts", str(suite.output),
        cwd=web, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    stdout, stderr = await process.communicate()
    assert process.returncode == 0, "Production frontend replay failed: " + stderr.decode(errors="replace")[-1400:]
    return json.loads(stdout)


scenarios = {
    "context_bootstrap": context_bootstrap,
    "native_followup": native_followup,
    "provider_switch": provider_switch,
    "engine_switch": engine_switch,
    "reset_session": reset_session,
    "context_changes": context_changes,
    "idempotent_resume": idempotent_resume,
    "reconnect_history": reconnect_history,
    "runtime_restart": runtime_restart,
    "live_message": live_message,
    "stop_resume": stop_resume,
    "manual_review": manual_review,
    "parallel_join": parallel_join,
    "frontend_replay": frontend_replay,
}

from scripts.workflow_live_edges import register
register(scenarios)

from scripts.workflow_live_routing import register as register_routing
register_routing(scenarios)

from scripts.workflow_live_faults import register as register_faults
register_faults(scenarios)

from scripts.workflow_live_gateway import register as register_gateway
register_gateway(scenarios)

from scripts.workflow_live_permissions import register as register_permissions
register_permissions(scenarios)

from scripts.workflow_live_context_edges import register as register_context_edges
register_context_edges(scenarios)

from scripts.workflow_live_restart import register as register_restart
register_restart(scenarios)

from scripts.workflow_live_concurrency import register as register_concurrency
register_concurrency(scenarios)

from scripts.workflow_live_reviews import register as register_reviews
register_reviews(scenarios)

from scripts.workflow_live_operations import register as register_operations, resource_cleanup
register_operations(scenarios)
from scripts.workflow_live_remaining import register as register_remaining
register_remaining(scenarios)
from scripts.workflow_live_manual_completion import register as register_manual_completion
register_manual_completion(scenarios)
# Replay after all live mutations, then close the native clients that may legally stay warm.
scenarios.pop("frontend_replay")
scenarios["frontend_replay"] = frontend_replay
scenarios["resource_cleanup"] = resource_cleanup
from scripts.workflow_live_matrix import COVERAGE
COVERAGE["resource_cleanup"] = ["28.06"]
