"""Real artifact routing, missing outputs and feedback rounds."""
import asyncio
from functools import partial
import json

from scripts.workflow_live_edges import marker, start
from scripts.workflow_live_scenarios import node
from scripts.workflow_live_matrix import COVERAGE


async def artifact_case(suite, mode):
    endpoint = suite.state["endpoints"][0]
    token = marker()
    instructions = {
        "missing": "Do not create any output files. Reply NO_FILE.",
        "empty": "Create the declared source.txt file with exactly zero bytes. Reply EMPTY.",
        "large": f"Use a Python tool to write 262144 ASCII x characters followed by {token} to the declared source.txt file. Reply WRITTEN.",
    }
    nodes = [node(1, "source", endpoint, outputs=[{"name": "source", "type": "text"}], prompt=instructions[mode]),
             node(2, "verify", endpoint, inputs=[{"name": "source"}],
                  prompt=f"Use a tool to read only the last {len(token)} bytes of the declared source.txt input. Reply with exactly those bytes.")]
    task, _ = await suite.new_task(nodes, [{"from": 1, "fromPort": 0, "to": 2, "toPort": 0}])
    await start(suite, task)
    detail = await suite.settled(task, "verify", wanted=("failed",) if mode != "large" else ("passed",))
    rows = await suite.rows(task)
    downstream = [r for r in rows if r["role"] == "assistant" and r.get("step_key") == "verify"]
    if mode == "large":
        assert downstream[-1]["content"].strip() == token, "large artifact tail lost"
    else:
        assert not downstream, "model executed despite missing required nonempty input"
        assert detail["status"] == "failed"
    return {"task_id": task, "artifact_mode": mode, "checks": ["real upstream file operation", "production nonempty routing", "downstream eligibility"]}


async def selected_branches(suite, selection):
    endpoint = suite.state["endpoints"][0]
    tokens = {key: marker() for key in ("left", "right")}
    selected = {"left", "right"} if selection == "both" else {selection}
    writes = ' '.join(f"Actually write {tokens[key]} to declared {key}.txt." for key in sorted(selected))
    nodes = [node(1, "choose", endpoint, outputs=[{"name": key, "type": "text"} for key in ("left", "right")],
                  prompt=writes + " Do not create any other output files. Reply CHOSEN.")]
    for number, key in enumerate(("left", "right"), 2):
        nodes.append(node(number, key, endpoint, inputs=[{"name": key}],
            prompt=f"Read the declared {key}.txt input and reply exactly with its content. Do not write any files."))
    task, _ = await suite.new_task(nodes, [{"from": 1, "fromPort": i, "to": i+2, "toPort": 0} for i in range(2)])
    await start(suite, task)
    detail = await suite.settled(task, selection if selection != "both" else "left")
    statuses = {r["step_key"]: r["status"] for r in detail["steps"]}
    rows = await suite.rows(task)
    for key in ("left", "right"):
        results = [r for r in rows if r.get("step_key") == key and r["role"] == "assistant"]
        assert statuses[key] == ("passed" if key in selected else "skipped"), statuses
        assert len(results) == (1 if key in selected else 0)
        if results:
            assert results[0]["content"].strip() == tokens[key]
    return {"task_id": task, "selection": selection, "statuses": statuses, "checks": ["actual output selects branch", "unselected branch never executes", "selected branches run exactly once"]}


async def feedback_rounds(suite):
    endpoint = suite.state["endpoints"][0]
    token = marker()
    nodes = [node(1, "develop", endpoint, maxReturnRounds=1, outputs=[{"name": "result", "type": "text"}],
                  prompt=f"Actually write exactly {token} to the declared result.txt output each time. Reply WRITTEN."),
             node(2, "verify", endpoint, maxReturnRounds=1, inputs=[{"name": "result"}],
                  outputs=[{"name": "feedback", "type": "text"}],
                  prompt="Read the declared result.txt input. Always write FIX_REQUIRED to the declared feedback.txt output. Reply FEEDBACK.")]
    task, _ = await suite.new_task(nodes, [
        {"from": 1, "fromPort": 0, "to": 2, "toPort": 0},
        {"from": 2, "fromPort": 0, "to": 1, "toPort": 0, "kind": "dashed"},
    ])
    await start(suite, task)
    detail = await suite.settled(task, "verify", wanted=("failed",))
    assert detail["status"] == "failed"
    rows = await suite.rows(task)
    executions = [r for r in rows if r["role"] == "assistant" and r["channel"] == "execution"]
    counts = {key: len([r for r in executions if r["step_key"] == key]) for key in ("develop", "verify")}
    assert counts == {"develop": 2, "verify": 2}, counts
    for key in ("develop", "verify"):
        assert {r.get("artifact_round") for r in executions if r["step_key"] == key} == {1, 2}, "round attribution is wrong"
    return {"task_id": task, "counts": counts, "checks": ["real feedback file", "upstream rework", "second round", "configured loop limit stops workflow"]}


async def upstream_update(suite):
    from scripts.workflow_live_scenarios import require
    require(suite, "context_bootstrap")
    task = suite.state["context_task"]
    token = marker()
    await suite.request("POST", f"/api/task/{task}/step/source/resume", {
        "content": f"Replace the previous output. Actually write exactly UpstreamToken={token} to the declared source.txt file. Reply SOURCE_READY."})
    await suite.settled(task, "source")
    suite.state["tokens"]["upstream"] = token
    await suite.resume(task, "Read the updated upstream file and return the context receipt.", allow_pending=True)
    await suite.receipt(task, suite.state["tokens"])
    from models import StepRun, WorkflowRun
    rounds = await suite.manager.run_db(suite.project.id, lambda _p: [r.artifact_round for r in StepRun.select().join(WorkflowRun).where(
        (WorkflowRun.task == task) & (StepRun.step_key == "source"))])
    assert sorted(set(rounds)) == [1, 2], "upstream artifact was not versioned"
    return {"task_id": task, "source_rounds": rounds, "checks": ["real source executes new instruction", "new versioned output", "downstream reads new value instead of stale native context"]}


def register(scenarios):
    from scripts.workflow_live_scenarios import parallel_join
    operations = {
        "artifact_missing": (partial(artifact_case, mode="missing"), ["10.03", "16.02"]),
        "artifact_empty": (partial(artifact_case, mode="empty"), ["10.04"]),
        "artifact_large": (partial(artifact_case, mode="large"), ["10.05"]),
        "branch_left": (partial(selected_branches, selection="left"), []),
        "branch_right": (partial(selected_branches, selection="right"), ["16.01"]),
        "branch_both": (partial(selected_branches, selection="both"), ["16.03"]),
        "feedback_rounds": (feedback_rounds, ["16.04", "16.05", "16.06"]),
        "upstream_update": (upstream_update, ["09.04", "10.07"]),
        "parallel_same_name": (partial(parallel_join, shared_name=True), ["10.06"]),
    }
    for name, (operation, cases) in operations.items():
        scenarios[name] = operation
        COVERAGE[name] = cases
