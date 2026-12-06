"""Remaining lifecycle and scope cases; prerequisites are checked, never fabricated."""
import asyncio
import copy
from functools import partial
import json
import secrets
import shlex
import sys
import time
import uuid

from scripts.workflow_live_edges import marker, simple, start, reply
from scripts.workflow_live_scenarios import node, require, ScenarioBlocked
from scripts.workflow_live_faults import fault_endpoint
from scripts.workflow_live_matrix import COVERAGE
from scripts.workflow_live_contracts import is_tool_incompatible_error


async def missing_native_session(suite):
    from models import TaskStep
    task, _, token = await simple(suite)
    await start(suite, task)
    await reply(suite, task, token)
    invalid = str(uuid.uuid4())
    await suite.manager.run_db(suite.project.id, lambda _p: TaskStep.update(session_id=invalid).where(
        (TaskStep.task == task) & (TaskStep.step_key == "verify")).execute())
    content = "Continue the unchanged stage requirement after the native session expires."
    await suite.resume(task, content)
    await suite.settled(task, "verify", wanted=("failed",))
    rows = await suite.rows(task)
    assert len([r for r in rows if r["role"] == "user" and r["content"] == content]) == 1
    await suite.resume(task, "Execute the original stage requirement in a new conversation.", reset_step=True)
    await reply(suite, task, token)
    assert (await suite.binding(task))["session_id"] != invalid
    return {"task_id": task, "fault": "controlled nonexistent native session binding in isolated database",
            "checks": ["actual native resume rejects missing conversation", "user original preserved", "explicit fresh session reinjects stage requirement"]}


async def parallel_interruption(suite, stop=False):
    from contextlib import AsyncExitStack
    async with AsyncExitStack() as stack:
        endpoint = suite.state["endpoints"][0]
        token = marker()
        good = node(1, "good", endpoint, outputs=[{"name": "good", "type": "text"}],
            prompt=f"Actually write exactly {token} to the declared good.txt output. Reply DONE.")
        path = suite.project.path / ("parallel_" + secrets.token_hex(6) + ".started")
        if stop:
            script = suite.project.path / "acceptance_parallel_hold.py"
            await asyncio.to_thread(script.write_text,
                "import os,sys,time\nfrom pathlib import Path\nPath(sys.argv[1]).write_text(str(os.getpid()))\ntime.sleep(30)\n")
            command = shlex.join([sys.executable, str(script), str(path)])
            bad = node(2, "bad", endpoint, outputs=[{"name": "bad", "type": "text"}],
                prompt="Execute exactly this harmless acceptance fixture first: " + command + ". Then reply DONE.")
        else:
            fault, _, _calls = await stack.enter_async_context(fault_endpoint(suite, "500"))
            bad = node(2, "bad", fault, outputs=[{"name": "bad", "type": "text"}], prompt="Write the declared output.")
        join = node(3, "verify", endpoint, inputs=[{"name": "good"}, {"name": "bad"}], prompt="Read both declared inputs and reply JOINED.")
        task, _ = await suite.new_task([good, bad, join], [
            {"from": 1, "fromPort": 0, "to": 3, "toPort": 0}, {"from": 2, "fromPort": 0, "to": 3, "toPort": 1}])
        await start(suite, task)
        if stop:
            deadline = time.monotonic() + suite.timeout
            while not await asyncio.to_thread(path.exists) and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
            assert await asyncio.to_thread(path.exists), "parallel tool never started"
            await suite.request("POST", f"/api/task/{task}/step/bad/cancel")
        detail = await suite.settled(task, "bad", wanted=("cancelled", "stopped") if stop else ("failed",))
        statuses = {r["step_key"]: r["status"] for r in detail["steps"]}
        assert statuses["good"] == "passed", "one branch interruption discarded its successful sibling"
        rows = await suite.rows(task)
        assert not any(r["step_key"] == "verify" and r["role"] == "assistant" for r in rows), "join ran despite interrupted required branch"
        return {"task_id": task, "statuses": statuses, "checks": ["two actual engine branches", "sibling output preserved", "required join never invokes a model after branch interruption"]}


async def duplicate_manual_start(suite):
    endpoint = suite.state["endpoints"][0]
    token = marker()
    source = node(1, "source", endpoint, outputs=[{"name": "source", "type": "text"}],
        prompt=f"Actually write {token} to declared source.txt. Reply DONE.")
    verify = node(2, "verify", endpoint, autoStart=False, inputs=[{"name": "source"}],
        prompt="Read declared source.txt and reply exactly with its content.")
    task, _ = await suite.new_task([source, verify], [{"from": 1, "fromPort": 0, "to": 2, "toPort": 0}])
    await start(suite, task)
    await suite.settled(task, "source")
    first = await suite.request("POST", f"/api/task/{task}/step/verify/start")
    duplicate = await suite.request("POST", f"/api/task/{task}/step/verify/start")
    assert duplicate["run_id"] == first["run_id"], "duplicate manual click created another run"
    await reply(suite, task, token)
    await suite.request("POST", f"/api/task/{task}/step/verify/start", expected=409)
    rows = await suite.rows(task)
    assert len([r for r in rows if r["step_key"] == "verify" and r["role"] == "assistant"]) == 1
    return {"task_id": task, "checks": ["actual manual gate", "duplicate active click reuses existing run without a second execution", "completed stage cannot be started again as a pending gate"]}


async def connection_edit(suite):
    endpoint = suite.state["endpoints"][0]
    tokens = [marker(), marker()]
    nodes = [node(i+1, key, endpoint, outputs=[{"name": key, "type": "text"}],
        prompt=f"Actually write {token} to declared {key}.txt. Reply DONE.") for i, (key, token) in enumerate(zip(("a", "b"), tokens))]
    nodes.append(node(3, "verify", endpoint, inputs=[{"name": "selected"}], prompt="Read the declared selected input file and reply exactly with its content."))
    task, workflow = await suite.new_task(nodes, [{"from": 1, "fromPort": 0, "to": 3, "toPort": 0}])
    configuration = await suite.request("GET", f"/api/task/{task}/workflow")
    changed = copy.deepcopy(configuration["workflow"])
    b = next(n for n in changed["nodes"] if n["type"] == "b")
    changed["connections"][0]["from"] = b["id"]
    await suite.request("PUT", f"/api/task/{task}/workflow", {"workflow": changed, "revision": configuration["revision"]})
    await start(suite, task)
    await reply(suite, task, tokens[1])
    source = await suite.request("GET", f"/api/workflow/{workflow}")
    assert str(source["steps"]["connections"][0]["from"]) == "1", "task-local edge change mutated shared workflow"
    return {"task_id": task, "checks": ["task-local edge retargeted through actual API", "real join consumes b instead of a", "shared source definition remains original"]}


async def sustained_tasks(suite):
    tasks = []
    timings = []
    for wave in range(3):
        began = time.monotonic()
        current = [await simple(suite) for _ in range(2)]
        await asyncio.gather(*(start(suite, task) for task, _, _ in current))
        for task, _, token in current:
            await reply(suite, task, token)
            tasks.append(task)
        assert not suite.runtime._runners, "wave left active workflow runners"
        timings.append(time.monotonic() - began)
    assert len(set(tasks)) == 6
    return {"task_id": tasks[-1], "tasks": tasks, "wave_seconds": timings,
        "checks": ["three consecutive waves of two real tasks", "all exact receipts", "runners drain between waves"]}


async def many_artifacts(suite):
    token = marker()
    outputs = [{"name": f"f{i:03d}", "type": "text"} for i in range(64)]
    task, workflow = await suite.new_task([node(1, "verify", suite.state["endpoints"][0], outputs=outputs,
        prompt=f"Use one Python tool command to actually create all 64 declared output files f000.txt through f063.txt at their declared current-round paths. "
               f"File fNNN.txt must contain exactly {token}: followed by its integer index without leading zeros. Reply exactly {token}.")])
    await start(suite, task)
    await reply(suite, task, token)
    def check():
        paths = list(suite.project.workstep_dir.joinpath("artifacts", workflow, task, "verify").rglob("f*.txt"))
        assert len(paths) == 64, "large artifact set missing or duplicated files"
        assert all(p.read_text() == token + ":" + str(int(p.stem[1:])) for p in paths)
    await asyncio.to_thread(check)
    result = await suite.request("GET", f"/api/task/{task}/artifacts")
    assert len(result["artifacts"]) >= 64, "real artifact API omitted generated files"
    return {"task_id": task, "files": 64, "checks": ["real model/tool writes 64 declared artifacts", "every actual file content checked", "artifact API enumerates the full set"]}


async def multi_tool(suite):
    endpoint = next((e for e in suite.state["endpoints"] if e["engine"] == "pydantic_ai"), None)
    if endpoint is None:
        raise ScenarioBlocked("Requires configured real pydantic_ai toolset")
    token = marker()
    task, _ = await suite.new_task([node(1, "verify", endpoint, outputs=[{"name": "result", "type": "text"}],
        prompt=f"First use write_file to write exactly {token} to the declared result.txt. Then use read_file in a separate tool invocation to read that exact output. "
               "Do not combine these operations with a shell command. Reply exactly with the read file content.")])
    await start(suite, task)
    await reply(suite, task, token)
    names = {e.get("name") for e in suite.events if e.get("task_id") == task and e["type"] == "TOOL_CALL_START"}
    assert any("write_file" in (name or "") for name in names) and any("read_file" in (name or "") for name in names), names
    return {"task_id": task, "tools": sorted(names), "checks": ["real write tool then distinct real read tool", "model consumes actual tool result"]}


async def stateless_switch(suite):
    from engines.core.registry import list_all_engines
    from services.config import config_store
    candidates = []
    for identity, factory in list_all_engines().items():
        engine = factory()
        if not engine.supports_resume:
            installed = await asyncio.to_thread(engine.is_installed)
            candidates.append((identity, installed))
            if installed:
                require(suite, "context_bootstrap")
                endpoint = next((item for item in suite.state["endpoints"] if item["engine"] == identity), None)
                if endpoint is None:
                    endpoint = {"engine": identity, "model": config_store.get_engine_default_model(identity),
                                "provider": engine.resolve_provider_id("")}
                task = suite.state["context_task"]
                reviewer = suite.state["endpoints"][0]
                workflow_path = f"/api/task/{task}/workflow"
                draft = await suite.request("GET", workflow_path)
                verify = next(row for row in draft["workflow"]["nodes"] if row["type"] == "verify")
                # Keep real automatic review on its own configured engine while
                # isolating the execution handoff to the stateless adapter.
                verify["review"].update(engine=reviewer["engine"], model=reviewer["model"],
                                        config={"provider_id": reviewer["provider"]})
                await suite.request("PUT", workflow_path, {
                    "workflow": draft["workflow"], "revision": draft["revision"], "context_mode": "smart",
                })
                before = await suite.binding(task)
                await suite.request("PATCH", f"/api/task/{task}/step/verify/config", {"engine": identity,
                    "model": endpoint["model"], "config": {"provider_id": endpoint["provider"]}, "context_mode": "smart"})
                await suite.resume(task, "Read the handoff without commentary. Return only the complete "
                                   "context receipt in the required <json> envelope, with no text before or after it.")
                result, _ = await suite.receipt(task, suite.state["tokens"])
                after = await suite.binding(task)
                assert result["engine"] == identity
                assert result["session_id"] and result["session_id"] != before["session_id"]
                assert "<workstep_context_handoff>" in result["prompt"]
                assert after["review_session_engine"] == reviewer["engine"] and after["review_session_id"]
                return {"task_id": task, "target": endpoint, "reviewer": reviewer,
                        "checks": ["installed production stateless adapter", "new execution without native resume",
                                   "actual model receives full context and handoff", "separate real automatic review passes"]}
    raise ScenarioBlocked("No installed production stateless engine. Discovered: " + json.dumps(candidates))


async def attachment_followup(suite):
    token = marker()
    attachment = suite.project.workstep_dir / "uploads" / "acceptance-attachment.txt"
    def write():
        attachment.parent.mkdir(parents=True, exist_ok=True)
        attachment.write_text(token)
    await asyncio.to_thread(write)
    task, _, first = await simple(suite)
    await start(suite, task)
    await reply(suite, task, first)
    content = ("请读取这个附件的真实文件内容，仅回复文件中的值。\n"
               "[acceptance-attachment.txt](.workstep/uploads/acceptance-attachment.txt)\n" + "长文本原文：" * 200)
    await suite.resume(task, content)
    _, _, rows = await reply(suite, task, token)
    assert len([r for r in rows if r["role"] == "user" and r["content"] == content]) == 1
    return {"task_id": task, "checks": ["real project upload file", "original attachment link and long multiline text preserved", "actual model reads hidden attachment receipt"]}


async def parallel_completion_orders(suite):
    from scripts.workflow_live_scenarios import parallel_join
    left = await parallel_join(suite, delay_side="left")
    right = await parallel_join(suite, delay_side="right")
    return {"task_id": right["task_id"], "delayed_left": left, "delayed_right": right}


async def config_start_race(suite):
    endpoint = suite.state["endpoints"][0]
    tasks = []
    for _ in range(3):
        task, _, token = await simple(suite)
        change, begun = await asyncio.gather(
            suite.http.patch(f"/api/task/{task}/step/verify/config", json={"engine": endpoint["engine"],
                "model": "gpt-6.2-astra", "config": {"provider_id": endpoint["provider"]}}, params={"project_id":suite.project.id}),
            suite.http.post("/api/task/run", json={"task_id": task, "prompt": "Execute the declared stage requirement."}, params={"project_id":suite.project.id}))
        assert change.status_code in (200,409), change.text[:500]
        assert begun.status_code == 200, begun.text[:500]
        _, answer, _ = await reply(suite, task, token)
        expected = "gpt-6.2-astra" if change.status_code == 200 else endpoint["model"]
        assert answer["model"] == expected, (change.status_code, answer.get("model"), expected)
        tasks.append({"task":task,"config_status":change.status_code,"execution_model":answer["model"]})
    return {"task_id":task,"races":tasks,"checks":["simultaneous real config and start HTTP requests", "winning model consistently reaches actual execution"]}


async def browser_recovery(suite):
    task, _, token = await simple(suite)
    original = "Execute the declared stage requirement."
    await start(suite, task)
    await reply(suite, task, token)
    next_token = marker()
    screenshots = await suite.capture(task, "browser-recovery-live", browser_checks={
        "original":original,"content":"Reply exactly " + next_token,"expected":next_token,"projectId":suite.project.id})
    await suite.settled(task,"verify")
    await suite.rows(task)
    return {"task_id":task,"screenshots":screenshots,**suite.state["browser_evidence"]}


async def model_capability_prerequisites(suite):
    # EngineModel has no per-model vision contract. Do not invent an
    # incompatible model from names or use a fake engine to pass.
    metadata = await suite.request("GET", "/api/engine/list")
    await asyncio.to_thread((suite.output / "model-capability-prerequisites.json").write_text,
        json.dumps(metadata,ensure_ascii=False,indent=2))
    model = suite.state.get("incompatible_model")
    endpoint = next((e for e in suite.state["endpoints"] if e["engine"]=="pydantic_ai"),None)
    if not model or endpoint is None:
        raise ScenarioBlocked("Requires selected pydantic_ai and --incompatible-model with a real authenticated model known to reject tools; engine metadata saved in model-capability-prerequisites.json")
    token = marker()
    path = suite.project.path / "acceptance-capability.txt"
    await asyncio.to_thread(path.write_text,token)
    task,_ = await suite.new_task([node(1,"verify",endpoint,
        prompt=f"Use read_file to read exactly {path}. Reply exactly with its content; never guess the value.")])
    await start(suite,task)
    await reply(suite,task,token)
    provider = suite.state.get("incompatible_provider") or endpoint["provider"]
    await suite.request("PATCH",f"/api/task/{task}/step/verify/config",{"engine":"pydantic_ai","model":model,
        "config":{"provider_id":provider},"context_mode":"smart"})
    content = "Use the actual read_file tool again and reply with the file content."
    await suite.resume(task,content)
    detail = await suite.settled(task,"verify",wanted=("failed",))
    error = next(s for s in detail["steps"] if s["step_key"]=="verify").get("error","").lower()
    assert is_tool_incompatible_error(error), (
        "Target failed without proving tool incompatibility: " + error[:500])
    rows = await suite.rows(task)
    assert len([r for r in rows if r["role"]=="user" and r["content"]==content])==1
    await suite.request("PATCH",f"/api/task/{task}/step/verify/config",{"engine":"pydantic_ai","model":endpoint["model"],
        "config":{"provider_id":endpoint["provider"]},"context_mode":"smart"})
    await suite.resume(task,"Use the real read_file tool to execute the original stage requirement again.")
    await reply(suite,task,token)
    return {"task_id":task,"incompatible_model":model,"observed_error":error,
        "checks":["actual model rejects tool capability", "no silent successful fallback", "user original preserved", "compatible model restores actual tool execution"]}


async def model_window_switch(suite):
    endpoint = suite.state["endpoints"][0]
    if endpoint["engine"] != "codex_sdk":
        raise ScenarioBlocked("Requires actual native Codex usage events with the context-window limit")
    token = marker()
    task, _ = await suite.new_task([node(1,"verify",endpoint,
        prompt="Remember ModelWindowSecret from the user conversation. Reply exactly with its value when requested.")])
    await suite.request("POST","/api/task/run",{"task_id":task,"prompt":"ModelWindowSecret="+token+". Reply exactly with its value."})
    await reply(suite,task,token)
    target = "gpt-6.2-astra" if endpoint["model"] != "gpt-6.2-astra" else "gpt-6.2-sol"
    await suite.request("PATCH",f"/api/task/{task}/step/verify/config",{"engine":endpoint["engine"],"model":target,
        "config":{"provider_id":endpoint["provider"]},"context_mode":"smart"})
    await suite.resume(task,"Reply exactly with ModelWindowSecret from the previous conversation. Do not invent a value.")
    await reply(suite,task,token)
    windows = {}
    for e in suite.events:
        if e.get("task_id")==task and e.get("name")=="workstep.usage" and e.get("value",{}).get("size"):
            windows[e["model"]] = e["value"]["size"]
    assert endpoint["model"] in windows and target in windows, "actual context limits were not emitted for both models"
    assert windows[endpoint["model"]] != windows[target], "the real models reported the same context-window size"
    return {"task_id":task,"observed_context_windows":windows,"checks":["actual native model change", "distinct runtime-reported context limits", "history-only secret preserved"]}


def register(scenarios):
    operations = {
        "missing_native_session": (missing_native_session, ["04.05"]),
        "parallel_failure": (parallel_interruption, ["15.03"]),
        "parallel_stop": (partial(parallel_interruption, stop=True), ["15.04"]),
        "duplicate_manual_start": (duplicate_manual_start, ["17.04"]),
        "connection_edit": (connection_edit, ["27.03"]),
        "sustained_tasks": (sustained_tasks, ["28.01"]),
        "many_artifacts": (many_artifacts, ["28.04"]),
        "multi_tool": (multi_tool, ["23.07"]),
        "stateless_switch": (stateless_switch, ["06.03"]),
        "attachment_followup": (attachment_followup, ["03.04"]),
        "parallel_completion_orders": (parallel_completion_orders, ["15.05"]),
        "config_start_race": (config_start_race, ["18.05"]),
        "browser_recovery": (browser_recovery, ["19.06", "19.07", "20.06"]),
        "model_window_switch": (model_window_switch, ["07.02"]),
        "model_capability_prerequisites": (model_capability_prerequisites, ["07.03"]),
    }
    for name, (operation, cases) in operations.items():
        scenarios[name] = operation
        COVERAGE[name] = cases
