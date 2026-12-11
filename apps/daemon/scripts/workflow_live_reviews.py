"""Automatic review corrections, retry limits and controlled review failures."""
from functools import partial

from scripts.workflow_live_edges import marker, start
from scripts.workflow_live_scenarios import node
from scripts.workflow_live_faults import fault_endpoint
from scripts.workflow_live_matrix import COVERAGE


async def automatic_review(suite, exhausted=False):
    initial, final = marker(), marker()
    requirement = "On the first execution reply exactly " + initial + ". If reviewer feedback requests a correction, obey its exact replacement value."
    review = {"mode": "auto", "maxRetries": 1, "fallbackToManual": False,
        "prompt": "Pass only when the actual execution output is exactly " + final + ". "
                  "For any other output reject it and include the exact suggestion: Reply exactly " + final + "."}
    if exhausted:
        review["prompt"] = "This is an intentional retry-limit acceptance fixture. Always return passed=false for every output, including corrected output. " + "Include the suggestion: Reply exactly " + final
    task, _ = await suite.new_task([node(1, "verify", suite.state["endpoints"][0], prompt=requirement, review=review)])
    await start(suite, task)
    await suite.settled(task, "verify", wanted=("failed",) if exhausted else ("passed",))
    rows = await suite.rows(task)
    executions = [r for r in rows if r["role"] == "assistant" and r["channel"] == "execution"]
    assert len(executions) == 2, "automatic review did not perform exactly one allowed rework"
    assert executions[0]["content"].strip() == initial
    assert executions[-1]["content"].strip() == final
    reviews = (await suite.request("GET", f"/api/task/{task}/reviews"))["reviews"]
    assert len(reviews) == 2
    assert {r["step_run_id"] for r in reviews} == {r["step_run_id"] for r in executions}
    assert all(r["status"] == "rejected" for r in reviews) if exhausted else any(r["status"] == "passed" for r in reviews)
    return {"task_id": task, "review_ids": [r["id"] for r in reviews], "execution_ids": [r["id"] for r in executions],
            "checks": ["real execution and independent real reviewer", "one rejected attempt reworked", "review/step attempt attribution", "retry limit exhausted" if exhausted else "review feedback corrects actual output"]}


async def review_fault(suite, mode):
    token = marker()
    async with fault_endpoint(suite, mode) as (fault, _healthy, calls):
        review = {"mode": "auto", "maxRetries": 0, "fallbackToManual": False, "engine": fault["engine"],
                  "model": fault["model"], "config": {"provider_id": fault["provider"]}, "prompt": "Review the execution output."}
        task, _ = await suite.new_task([node(1, "verify", suite.state["endpoints"][0], prompt="Reply exactly " + token, review=review)])
        await start(suite, task)
        await suite.settled(task, "verify", wanted=("failed",))
        rows = await suite.rows(task)
        executions = [r for r in rows if r["channel"] == "execution" and r["role"] == "assistant"]
        assert len(executions) == 1 and executions[0]["content"].strip() == token
        assert executions[0]["run_status"] == "succeeded", "review failure overwrote successful execution"
        reviews = (await suite.request("GET", f"/api/task/{task}/reviews"))["reviews"]
        assert len(reviews) == 1 and reviews[0]["status"] == "failed"
        assert calls, "real reviewer engine did not reach the controlled fault endpoint"
        if mode == "invalid_review":
            assert "invalid JSON" in str(reviews[0]), "review parsing fault did not reach the gate"
        return {"task_id": task, "fault": mode, "source": "controlled review wire fault; actual execution uses real model",
                "checks": ["execution remains succeeded", "review records failure", "no silent approval or execution rerun"]}


def register(scenarios):
    operations = {
        "auto_review_rework": (automatic_review, ["11.02", "16.07"]),
        "auto_review_limit": (partial(automatic_review, exhausted=True), ["11.03"]),
        "review_provider_error": (partial(review_fault, mode="401"), ["11.04"]),
        "review_invalid_json": (partial(review_fault, mode="invalid_review"), ["11.05"]),
    }
    for name, (operation, cases) in operations.items():
        scenarios[name] = operation
        COVERAGE[name] = cases
