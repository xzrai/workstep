"""Real tool stop followed by accepting its existing output, without continuation."""
import asyncio
import shlex
import sys
import time

from scripts.workflow_live_edges import marker, start, reply
from scripts.workflow_live_scenarios import node
from scripts.workflow_live_matrix import COVERAGE


async def stopped_step_completion(suite):
    results = []
    endpoint = suite.state["endpoints"][0]
    await asyncio.to_thread(suite.project.path.joinpath("AGENTS.md").write_text,
        "Synthetic acceptance workspace. Operate only on declared artifact files and explicitly requested acceptance_*.py fixture commands. Never inspect ancestors, personal files or settings.\n")
    for downstream in (False, True):
        token = marker()
        pid_path = suite.project.path / ("completion_" + token + ".pid")
        script = suite.project.path / "acceptance_completion_hold.py"
        await asyncio.to_thread(script.write_text,
            "import os,sys,time\nfrom pathlib import Path\nPath(sys.argv[1]).write_text(str(os.getpid()))\ntime.sleep(60)\n")
        command = shlex.join([sys.executable, str(script), str(pid_path)])
        nodes = [node(1, "verify", endpoint, outputs=[{"name":"result","type":"text"}],
            prompt=f"Actually write exactly {token} to the declared result.txt output. Reply exactly {token}. Later user requests take precedence.")]
        if downstream:
            nodes.append(node(2, "later", endpoint, autoStart=False, inputs=[{"name":"result"}],
                prompt="Read the declared input file and reply DONE."))
        task, workflow = await suite.new_task(nodes,
            [{"from":1,"fromPort":0,"to":2,"toPort":0}] if downstream else [])
        await start(suite,task)
        await reply(suite,task,token)
        artifacts = (await suite.request("GET",f"/api/task/{task}/artifacts"))["artifacts"]
        artifact = next(a for a in artifacts if a["step_key"]=="verify")
        await suite.resume(task,"HOLD_AGAIN. Do not modify or copy any artifact file. Preserve the previous completed output. "
            f"Execute exactly this harmless acceptance command: {command}. Do not reply until it finishes.")
        deadline = time.monotonic() + suite.timeout
        while not await asyncio.to_thread(pid_path.exists):
            assert time.monotonic()<deadline,"actual tool did not reach its hold checkpoint"
            await asyncio.sleep(0.1)
        await suite.request("POST",f"/api/task/{task}/step/verify/cancel")
        await suite.settled(task,"verify",wanted=("cancelled","stopped"))
        rows = await suite.rows(task)
        message = next(r for r in reversed(rows) if r["role"]=="assistant" and r["channel"]=="execution")
        assert message["run_status"]=="cancelled"
        paths = await asyncio.to_thread(lambda:list(suite.project.workstep_dir.joinpath("artifacts",workflow,task,"verify").rglob("result.txt")))
        assert len(paths)==1 and await asyncio.to_thread(paths[0].read_text)==token
        cutoff = len(suite.events)
        accepted = await suite.request("POST",f"/api/task/{task}/messages/{message['id']}/set-complete",
            {"artifact_round":artifact["round"],"schedule_downstream":False})
        assert accepted["resumed"] is False
        detail = await suite.request("GET",f"/api/task/{task}")
        expected = "waiting" if downstream else "completed"
        assert detail["status"]==expected,(detail["status"],expected)
        assert detail["status_reason"]==("manual_continue" if downstream else None)
        assert next(s for s in detail["steps"] if s["step_key"]=="verify")["status"]=="passed"
        listing = (await suite.request("GET","/api/task/list"))["tasks"]
        assert next(t for t in listing if t["id"]==task)["status"]==expected
        assert task not in suite.runtime._runners
        assert not any(e.get("task_id")==task and e["type"]=="RUN_STARTED" for e in suite.events[cutoff:])
        after = await suite.rows(task)
        assert not any(r["step_key"]=="later" and r["role"]=="assistant" for r in after)
        shots = await suite.capture(task,"stopped-completion-"+expected)
        results.append({"task_id":task,"has_pending_downstream":downstream,"status":expected,
            "message_id":message["id"],"selected_round":artifact["round"],"screenshots":shots})
    return {"task_id":results[-1]["task_id"],"variants":results,
        "screenshots":[path for item in results for path in item["screenshots"]],
        "checks":["real model writes output and starts actual tool", "manual stop cancels execution", "accept existing output without scheduling",
                  "last required stage completes task", "pending downstream waits", "board and detail agree", "no new engine turn"]}


def register(scenarios):
    scenarios["stopped_step_completion"] = stopped_step_completion
    COVERAGE["stopped_step_completion"] = ["13.07"]
