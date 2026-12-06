"""Provider record removal, explicit model changes and context/session edge cases."""
import asyncio
import copy
from functools import partial
import json

from scripts.workflow_live_edges import marker, simple, start, reply
from scripts.workflow_live_scenarios import require, switch_endpoint, receipt_prompt, node, ScenarioBlocked
from scripts.workflow_live_matrix import COVERAGE


async def provider_record_changes(suite):
    from services.config import config_store
    require(suite, "context_bootstrap")
    primary = suite.state["endpoints"][0]
    original = suite.state.get("switch_provider")
    model = suite.state.get("switch_model")
    source = config_store.get_provider(original) if original else None
    if source is None:
        raise ScenarioBlocked("Requires an existing working --switch-provider")
    a, b = "acceptance-provider-a-" + marker(), "acceptance-provider-b-" + marker()
    before = config_store._cache["providers"]
    config_store._cache["providers"] = [*before, {**copy.deepcopy(source), "id": a}, {**copy.deepcopy(source), "id": b}]
    try:
        await switch_endpoint(suite, {**primary, "provider": a, "model": model})
        evidence = await switch_endpoint(suite, {**primary, "provider": b, "model": model})
        config_store._cache["providers"] = [p for p in config_store._cache["providers"] if p["id"] != b]
        after_removal = await switch_endpoint(suite, primary)
    finally:
        config_store._cache["providers"] = before
    return {"task_id": suite.state["context_task"], "switch": evidence, "after_removal": after_removal,
            "checks": ["two named isolated provider records", "real same upstream and credentials", "execution/review session rebind", "old provider removed before continuation"]}


async def model_change(suite):
    require(suite, "context_bootstrap")
    primary = suite.state["endpoints"][0]
    target = {**primary, "model": "gpt-6.2-astra"}
    # Unlike a provider/engine switch, same-provider model changes may retain
    # the native conversation; do not impose a fictitious reset requirement.
    task = suite.state["context_task"]
    await suite.request("PATCH", f"/api/task/{task}/step/verify/config", {
        "engine": target["engine"], "model": target["model"], "config": {"provider_id": target["provider"]}, "context_mode": "smart"})
    await suite.resume(task, "Return the unchanged context receipt using the selected model.")
    result, _ = await suite.receipt(task, suite.state["tokens"])
    assert result["model"] == target["model"], "new model was not actually selected"
    suite.state["endpoint"] = target
    return {"task_id": task, "model": result["model"], "binding": await suite.binding(task),
            "checks": ["real alternate model invocation", "same provider", "prior task/stage/history receipt retained"]}


async def invalid_model(suite):
    endpoint = next((e for e in suite.state["endpoints"] if e["engine"] == "pydantic_ai"), None)
    if endpoint is None:
        raise ScenarioBlocked("Requires real API engine/provider")
    token = marker()
    task, _ = await suite.new_task([node(1, "verify", {**endpoint, "model": "acceptance-nonexistent-" + marker()}, prompt="Reply exactly " + token)])
    await start(suite, task)
    await suite.settled(task, "verify", wanted=("failed",))
    rows = await suite.rows(task)
    assert any(r.get("run_status") == "failed" for r in rows if r["role"] == "assistant")
    await suite.request("PATCH", f"/api/task/{task}/step/verify/config", {
        "engine": endpoint["engine"], "model": endpoint["model"], "config": {"provider_id": endpoint["provider"]}, "context_mode": "none"})
    await suite.resume(task, "Execute the original requirement.", reset_step=True)
    await reply(suite, task, token)
    return {"task_id": task, "checks": ["actual provider rejects nonexistent model", "corrected model completes same task"]}


async def remove_memory(suite):
    require(suite, "context_bootstrap")
    task = suite.state["context_task"]
    path = suite.project.workstep_dir / "MEMORY.md"
    previous = await asyncio.to_thread(path.read_text)
    previous_tokens = dict(suite.state["tokens"])
    try:
        await asyncio.to_thread(path.unlink)
        prompt = receipt_prompt(suite.state["tokens"]["stage"]) + " If project memory has no MemoryToken, use UNSET for memory."
        await suite.request("PATCH", f"/api/workflow/{suite.state['workflow_id']}/step/verify/prompt", {"prompt": prompt})
        await suite.resume(task, "Return the context receipt from a fresh conversation.", reset_step=True)
        expected = {**suite.state["tokens"], "memory": "UNSET", "history": "UNSET"}
        await suite.receipt(task, expected)
        suite.state["tokens"] = expected
    finally:
        await asyncio.to_thread(path.write_text, previous)
        suite.state["tokens"] = {**previous_tokens, "history": "UNSET"}
    return {"task_id": task, "checks": ["memory file really removed", "fresh model sees UNSET", "restored only after receipt checked"]}


async def fresh_runtime_review(suite):
    import main
    from services.workflow_runtime import WorkflowRuntime
    task, _, token = await simple(suite, review={"mode": "manual"})
    await start(suite, task)
    await reply(suite, task, token, wanted=("awaiting_review",))
    reviews = (await suite.request("GET", f"/api/task/{task}/reviews"))["reviews"]
    pending = next(r for r in reviews if r["status"] == "pending")
    await suite.runtime.shutdown()
    suite.runtime = WorkflowRuntime(main.event_bus, suite.manager)
    main.workflow_runtime = suite.runtime
    await suite.request("POST", f"/api/task/{task}/steps/verify/review/approve", {"review_run_id": pending["id"]})
    await suite.settled(task, "verify")
    rows = await suite.rows(task)
    assert len([r for r in rows if r["role"] == "assistant" and r["channel"] == "execution"]) == 1
    return {"task_id": task, "review_id": pending["id"], "checks": ["pending review persisted across runtime reconstruction", "approval does not repeat model execution"]}


def register(scenarios):
    operations = {
        "provider_record_changes": (provider_record_changes, ["05.03", "05.04", "05.05"]),
        "model_change": (model_change, ["07.01", "07.05"]),
        "invalid_model": (invalid_model, ["07.04"]),
        "remove_memory": (remove_memory, ["09.05"]),
        "fresh_runtime_review": (fresh_runtime_review, ["21.05", "21.06"]),
    }
    for name, (operation, cases) in operations.items():
        scenarios[name] = operation
        COVERAGE[name] = cases
