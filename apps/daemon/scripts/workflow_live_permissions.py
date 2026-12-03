"""Native permission requests from a real model, answered through the production API."""
import asyncio
from functools import partial
import time

from scripts.workflow_live_edges import marker, start
from scripts.workflow_live_scenarios import node, ScenarioBlocked
from scripts.workflow_live_matrix import COVERAGE


async def permissions(suite, decision):
    from services.intervention import intervention_manager
    endpoint = next((e for e in suite.state["endpoints"] if e["engine"] == "pydantic_ai"), None)
    if endpoint is None:
        raise ScenarioBlocked("Real approval tests require pydantic_ai and its configured provider")
    token = marker()
    item = node(1, "verify", endpoint, outputs=[{"name": "approved", "type": "text"}],
        prompt=f"Use write_file to write exactly {token} to the declared approved.txt output. "
               "Request the required permission. Do not use shell, planning, or other tools. "
               "If permission is rejected, do not try another tool or path: reply exactly DENIED. "
               "If permission is granted and the file is written reply exactly AUTHORIZED.")
    item["config"]["permission_mode"] = "read-only"
    task, _ = await suite.new_task([item])
    await start(suite, task)
    deadline = time.monotonic() + suite.timeout
    ids = []
    while time.monotonic() < deadline:
        pending = intervention_manager.list_pending_for_task(task)
        if pending:
            question = pending[0]
            interaction = question["interaction_id"]
            if not ids:
                artifacts = await suite.request("GET", f"/api/task/{task}/artifacts")
                assert token not in str(artifacts), "write happened before approval"
                await suite.capture(task, "approval-waiting-" + decision)
            ids.append(interaction)
            assert len(ids) <= 8, "model repeatedly retried a denied operation"
            if decision == "cancel":
                await suite.request("POST", f"/api/task/{task}/step/verify/cancel")
                await suite.settled(task, "verify", wanted=("cancelled", "stopped"))
                await suite.request("POST", "/api/intervention/respond", {"intervention_id": interaction,
                    "data": {"outcome": {"option_id": "allow_once"}}}, expected=404)
                assert not intervention_manager.list_pending_for_task(task)
                rows = await suite.rows(task)
                assert any(r["role"] == "user" and r["content"] == "Execute the declared stage requirement." for r in rows)
                return {"task_id": task, "interactions": ids, "checks": ["actual model requested permission", "stop removes pending approval", "late consent rejected"]}
            options = question["request"].get("options", [])
            choice = next(row for row in options if row["kind"] == ("allow_once" if decision == "allow" else "reject_once"))
            await suite.request("POST", "/api/intervention/respond", {
                "intervention_id": interaction, "data": {"outcome": {"option_id": choice["option_id"]}}})
        detail = await suite.request("GET", f"/api/task/{task}")
        if task not in suite.runtime._runners and any(r["status"] == "passed" for r in detail["steps"]):
            break
        await asyncio.sleep(0.1)
    assert ids, "real engine did not request approval"
    await suite.settled(task, "verify")
    rows = await suite.rows(task)
    result = next(row for row in reversed(rows) if row["role"] == "assistant" and row["channel"] == "execution")
    assert result["content"].strip() == ("AUTHORIZED" if decision == "allow" else "DENIED")
    artifacts = await suite.request("GET", f"/api/task/{task}/artifacts")
    if decision == "deny":
        # Verify the actual workspace, not just the model's claim that it obeyed.
        def written():
            return [p for p in suite.project.workstep_dir.joinpath("artifacts").rglob("approved.txt")
                    if task in str(p) and p.read_text() == token]
        assert not await asyncio.to_thread(written), "denied tool still wrote its file"
    else:
        def written():
            return [p for p in suite.project.workstep_dir.joinpath("artifacts").rglob("approved.txt")
                    if task in str(p) and p.read_text() == token]
        assert await asyncio.to_thread(written), "approved tool never wrote its file"
    return {"task_id": task, "interactions": ids, "decision": decision,
            "checks": ["real model and native permission request", "production approval response API", "actual output file checked"]}


def register(scenarios):
    for decision, cases in {"allow": ["23.04"], "deny": ["23.05", "23.08"], "cancel": ["23.06"]}.items():
        name = "permission_" + decision
        scenarios[name] = partial(permissions, decision=decision)
        COVERAGE[name] = cases
