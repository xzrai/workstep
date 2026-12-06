"""Real tool errors, Action dispatch, live-message bursts and draining resources."""
import asyncio
import json
import os
import shlex
import sys
import time
from functools import partial

from scripts.workflow_live_edges import marker, simple, start, reply
from scripts.workflow_live_scenarios import node, hold_task, ScenarioBlocked
from scripts.workflow_live_matrix import COVERAGE


async def tool_failure(suite, mode):
    token = marker()
    if mode == "failure":
        code = "print('ACCEPTANCE_EXIT_7')\nraise SystemExit(7)\n"
        expected = "ACCEPTANCE_EXIT_7"
    else:
        code = (
            "import subprocess\nimport sys\n"
            "subprocess.run([sys.executable, '-c', 'import time; time.sleep(5)'], timeout=0.1)\n"
        )
        expected = "TimeoutExpired"
    fixture = suite.project.path / f"acceptance_tool_{mode}.py"
    await asyncio.to_thread(fixture.write_text, code, encoding="utf-8")
    command = shlex.join([sys.executable, str(fixture)])
    task, _ = await suite.new_task([node(1, "verify", suite.state["endpoints"][0],
        prompt=f"Execute this exact harmless acceptance command once: {command}. "
               f"It deliberately fails. Inspect its actual result, do not retry or repair it. After seeing {expected}, reply exactly {token}.")])
    await start(suite, task)
    await reply(suite, task, token)
    calls = [e for e in suite.events if e.get("task_id") == task and e["type"] == "TOOL_CALL_RESULT"]
    assert any(expected in str(e.get("output")) for e in calls), "real tool did not produce the expected error"
    return {"task_id": task, "tool_mode": mode, "checks": ["actual failing shell command", "error returned to real model", "model continues after expected tool failure"]}


async def quick_action(suite):
    task, workflow, token = await simple(suite)
    action = "acceptance-run-" + marker().lower()
    script = """import os,subprocess
subprocess.run([os.environ['WORKSTEP_CLI_PYTHON'],os.path.join(os.environ['WORKSTEP_DAEMON_DIR'],'cli.py'),
 'task','run','--project',os.environ['WORKSTEP_PROJECT_ID'],'--task',os.environ['WORKSTEP_TASK_ID'],'--json'],check=True)
"""
    await suite.request("POST", f"/api/workflow/{workflow}/actions", {"action_id": action,
        "title": "AcceptanceRun", "script_path": "run.py", "script_content": script, "require_confirmation": False})
    buttons = await suite.request("GET", f"/api/tasks/{task}/actions")
    button = next(b for b in buttons["buttons"] if b["action_id"] == action)
    accepted = await suite.request("POST", f"/api/tasks/{task}/actions/run", {"button_id": button["id"], "source": "workflow"})
    await reply(suite, task, token)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        result = await suite.request("GET", f"/api/action-runs/{accepted['run_id']}")
        if result["status"] not in {"running", "queued", "stopping"}:
            break
        await asyncio.sleep(0.1)
    assert result["status"] == "succeeded", result.get("error")
    return {"task_id": task, "action_id": action, "action_run": accepted["run_id"],
            "checks": ["actual workflow Action published", "production quick-button dispatch", "actual script invokes CLI", "real workflow completes"]}


async def high_frequency_messages(suite):
    task, _ = await hold_task(suite, 25)
    contents = [f"BURST_{index}_{marker()}: This is a synthetic additional requirement. " + ("保留原文。" * 100) for index in range(50)]
    token = marker()
    contents[-1] += " SKIP_HOLD. Reply exactly " + token
    for content in contents:
        await suite.request("POST", f"/api/task/{task}/step/verify/message", {"content": content})
    await suite.settled(task, "verify")
    rows = await suite.rows(task)
    for content in contents:
        assert len([r for r in rows if r["role"] == "user" and r["content"] == content]) == 1, "burst message lost or duplicated"
    final = next(r for r in reversed(rows) if r["role"] == "assistant" and r["channel"] == "execution")
    assert final["content"].strip() == token, "latest burst requirement was not applied"
    assert len(rows) >= 52
    return {"task_id": task, "submitted_messages": len(contents), "history_rows": len(rows),
            "checks": ["50 real HTTP messages during live engine/tool execution", "all originals exactly once", "latest request delivered", "history exceeds default page size"]}


async def stop_generation(suite):
    task, _ = await suite.new_task([node(1, "verify", suite.state["endpoints"][0],
        prompt="Reply only a JSON array of every integer 1 through 128 inclusive. Do not use tools or abbreviate.")])
    await start(suite, task)
    deadline = time.monotonic() + suite.timeout
    def native_active(event):
        return event["type"] == "TEXT_MESSAGE_CONTENT" or (event.get("name") == "workstep.acp_raw" and (event.get("value") or {}).get("method") == "item/started")
    while not any(e.get("task_id") == task and native_active(e) for e in suite.events):
        assert time.monotonic() < deadline, "real model did not start streaming"
        await asyncio.sleep(0.01)
    await suite.request("POST", f"/api/task/{task}/step/verify/cancel")
    detail = await suite.settled(task, "verify", wanted=("cancelled", "stopped", "passed"))
    assert detail["status"] in {"stopped", "completed"}, "stop/finish race left inconsistent task state"
    rows = await suite.rows(task)
    assert not any(r.get("run_status") == "running" for r in rows)
    return {"task_id": task, "final_status": detail["status"], "checks": ["actual native model turn observed", "stop competes with real completion", "no running message after settled state"]}


async def resource_cleanup(suite):
    import psutil
    from engines.core.session_pool import close_session_pools
    from engines.codex_sdk_clients import close_codex_clients
    from services.intervention import intervention_manager
    if not any(r["status"] == "passed" for r in suite.records):
        raise ScenarioBlocked("Run a real engine scenario before checking its resource cleanup")
    assert not suite.runtime._runners, "workflow runner still active after scenario settlement"
    assert intervention_manager.pending_count == 0, "pending permission request leaked"
    children = await asyncio.to_thread(lambda: [(p.pid, p.create_time()) for p in psutil.Process().children(recursive=True)])
    await suite.runtime.shutdown()
    await close_codex_clients()
    await close_session_pools()
    from services.action_runtime import action_runtime
    await action_runtime.shutdown()
    deadline = time.monotonic() + 10
    def alive():
        result = []
        for pid, created in children:
            try:
                process = psutil.Process(pid)
                if process.create_time() == created and process.status() != psutil.STATUS_ZOMBIE:
                    result.append(pid)
            except psutil.NoSuchProcess:
                pass
        return result
    while await asyncio.to_thread(alive) and time.monotonic() < deadline:
        await asyncio.sleep(0.1)
    remaining = await asyncio.to_thread(alive)
    assert not remaining, f"test-owned child processes remained after pool shutdown: {remaining}"
    return {"owned_child_count": len(children), "remaining_children": remaining,
            "checks": ["real successful/failed/stopped runs precede cleanup", "no active runners or approvals", "explicitly close permitted warm pools", "all recorded child PIDs exited with creation-time guard"]}


async def channel_review_trigger(suite):
    """Continue a real workflow through a loopback bot review card."""
    from services.channels.base import ChannelAction, ChannelAdapter, ChannelCapabilities
    from services.channels.bots import BotManager

    cards = asyncio.Queue()

    class LoopbackChannel(ChannelAdapter):
        CAPABILITIES = ChannelCapabilities(cards=True)

        async def start(self):
            await self._on_state("connected", "")

        async def stop(self):
            pass

        async def send(self, recipient, message):
            pass

        async def send_card(self, recipient, card):
            await cards.put((self, recipient, card))

        async def click(self, recipient, card, button):
            return await self._on_action(ChannelAction(
                recipient.bot_id, card.id, button.key, "acceptance-reviewer",
                conversation_id=recipient.conversation_id, sender_name="AcceptanceReviewer",
            ))

    class MemoryChannelConfig(dict):
        set = dict.__setitem__

    endpoint = suite.state["endpoints"][0]
    output = marker()
    task, _ = await suite.new_task([
        node(1, "source", endpoint, prompt="Reply exactly SOURCE_READY.", review={"mode": "manual"}),
        node(2, "verify", endpoint, prompt="Reply exactly " + output + "."),
    ], [{"from": 1, "fromPort": 0, "to": 2, "toPort": 0}])
    manager = BotManager(
        MemoryChannelConfig(), suite.manager, suite.runtime._event_bus, None, None,
        adapter_factories={"wecom": LoopbackChannel}, workflow_runtime=suite.runtime,
    )
    await manager.start()
    try:
        bot = await manager.create_bot({
            "platform": "wecom", "name": "WorkflowAcceptance", "app_id": "loopback",
            "secret": "unused-loopback-secret", "enabled": True,
        })
        await manager.bind_group(suite.project.id, task, bot["id"], "acceptance-group")
        await start(suite, task)
        await suite.settled(task, "source", wanted=("awaiting_review",))
        assert not any(row["step_key"] == "verify" and row["role"] == "assistant"
                       for row in await suite.rows(task))
        async with asyncio.timeout(suite.timeout):
            while True:
                adapter, recipient, card = await cards.get()
                approve = next((button for button in card.buttons if button.label == "通过"), None)
                if approve:
                    break
        outcome = await adapter.click(recipient, card, approve)
        assert "审核通过" in outcome, outcome
        detail, _, _ = await reply(suite, task, output)
        assert detail["status"] == "completed"
        reviews = (await suite.request("GET", f"/api/task/{task}/reviews"))["reviews"]
        source_review = next(row for row in reviews if row["step_key"] == "source" and row["decision"] == "approve")
        assert source_review["reviewer_id"] == "channel:wecom:acceptance-reviewer"
        return {"task_id": task, "channel_transport": "loopback",
                "checks": ["real model waits at manual review", "production bot dispatches a bound group card",
                           "channel callback preserves reviewer identity and triggers downstream", "real downstream model completes"]}
    finally:
        await manager.shutdown()


def register(scenarios):
    operations = {
        "tool_failure": (partial(tool_failure, mode="failure"), ["23.02"]),
        "tool_timeout": (partial(tool_failure, mode="timeout"), ["23.03"]),
        "channel_review_trigger": (channel_review_trigger, ["26.02"]),
        "quick_action": (quick_action, ["26.04"]),
        "high_frequency_messages": (high_frequency_messages, ["28.02", "28.03"]),
        "stop_generation": (stop_generation, ["13.01", "18.03"]),
    }
    for name, (operation, cases) in operations.items():
        scenarios[name] = operation
        COVERAGE[name] = cases
