"""Full process restart and SIGKILL recovery against production daemon startup/shutdown."""
import asyncio
import copy
import json
import os
from pathlib import Path
import socket
import sys
import time
import secrets
import shlex
from functools import partial

from scripts.workflow_live_edges import marker, simple
from scripts.workflow_live_matrix import COVERAGE


class ColdDaemon:
    def __init__(self, suite):
        self.suite = suite
        self.root = suite.output / "cold-daemon"
        self.process = None
        self.sequence = 0

    async def start(self):
        import httpx
        from services.config import config_store
        self.sequence += 1
        await asyncio.to_thread(self.root.mkdir, parents=True, exist_ok=True)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        self.url = f"http://127.0.0.1:{port}"
        config = copy.deepcopy(config_store._cache)
        # Native package lookup remains the already-resolved installed package root.
        config["default_project_directory"] = str(self.root / "projects")
        self.log = await asyncio.to_thread((self.root / f"server-{self.sequence}.log").open, "wb")
        self.process = await asyncio.create_subprocess_exec(sys.executable, str(Path(__file__).with_name("workflow_live_daemon_child.py")),
            stdin=asyncio.subprocess.PIPE, stdout=self.log, stderr=self.log,
            cwd=Path(__file__).resolve().parents[1])
        payload = {"config_dir": str(self.root / "config"), "config": config, "port": port, "url": self.url,
                   "desktop_token": os.environ["WORKSTEP_DESKTOP_TOKEN"]}
        self.process.stdin.write((json.dumps(payload) + "\n").encode())
        await self.process.stdin.drain()
        self.process.stdin.close()
        self.http = httpx.AsyncClient(base_url=self.url, headers={"x-workstep-desktop-token": payload["desktop_token"]}, timeout=30, trust_env=False)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if self.process.returncode is not None:
                raise AssertionError("Cold daemon exited during startup; see cold-daemon/server log")
            try:
                if (await self.http.get("/api/health")).status_code == 200:
                    return
            except httpx.TransportError:
                pass
            await asyncio.sleep(0.1)
        raise TimeoutError("Cold daemon startup timed out")

    async def stop(self, *, kill=False):
        if self.process is None:
            return
        if self.process.returncode is None:
            if kill:
                self.process.kill()
            else:
                self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), 30)
            except TimeoutError:
                self.process.kill()
                await self.process.wait()
                if not kill:
                    raise AssertionError("Production daemon did not shut down within 30 seconds")
        await self.http.aclose()
        await asyncio.to_thread(self.log.close)
        self.process = None

    async def settled(self, task):
        deadline = time.monotonic() + self.suite.timeout
        while time.monotonic() < deadline:
            detail = await self.suite.request("GET", f"/api/task/{task}")
            if detail["status"] in {"completed", "failed", "stopped", "waiting"}:
                return detail
            await asyncio.sleep(0.15)
        raise TimeoutError("Cold daemon task did not settle")


async def cold_restart(suite):
    from scripts.workflow_live_scenarios import node
    token, secret = marker(), marker()
    task, _ = await suite.new_task([node(1, "verify", suite.state["endpoints"][0],
        prompt=f"TaskToken={token}. Reply exactly a JSON object with task=TaskToken and secret=SessionSecret from the conversation. No tools.")])
    child = ColdDaemon(suite)
    original = suite.http
    pids = []
    try:
        await child.start()
        pids.append(child.process.pid)
        suite.http = child.http
        await suite.resume(task, "SessionSecret=" + secret + ". Return the receipt.", allow_pending=True)
        detail = await child.settled(task)
        assert detail["status"] == "completed", detail["status"]
        rows = await suite.rows(task)
        first = next(r for r in reversed(rows) if r["role"] == "assistant" and r["channel"] == "execution")
        assert json.loads(first["content"]) == {"task": token, "secret": secret}
        await child.stop()
        await child.start()
        pids.append(child.process.pid)
        suite.http = child.http
        await suite.resume(task, "The full daemon process restarted. Return the unchanged receipt.")
        detail = await child.settled(task)
        assert detail["status"] == "completed", detail["status"]
        rows = await suite.rows(task)
        second = next(r for r in reversed(rows) if r["role"] == "assistant" and r["channel"] == "execution")
        assert json.loads(second["content"]) == {"task": token, "secret": secret}
        assert second["session_id"] == first["session_id"], "cold restart lost native history"
        assert pids[0] != pids[1]
        assert len([r for r in rows if r["role"] == "user" and secret in r["content"]]) == 1
        return {"task_id": task, "daemon_pids": pids, "native_session": second["session_id"],
                "checks": ["complete production lifecycle in separate OS process", "graceful shutdown", "new process startup", "same native conversation and secret", "no duplicate user"]}
    finally:
        suite.http = original
        await child.stop()


async def crash_recovery(suite, phase):
    from scripts.workflow_live_scenarios import node
    import websockets
    import psutil
    token = marker()
    started = suite.project.path / ("crash_" + secrets.token_hex(6) + ".started")
    if phase == "tool":
        script = suite.project.path / "acceptance_crash_hold.py"
        await asyncio.to_thread(script.write_text,
            "import os,sys,time\nfrom pathlib import Path\nPath(sys.argv[1]).write_text(str(os.getpid()))\ntime.sleep(60)\nprint('CRASH_HOLD_DONE')\n")
        command = shlex.join([sys.executable, str(script), str(started)])
        prompt = f"First check whether this exact fixture marker exists: {started}. If it already exists, do not run the command and reply exactly {token}. "
        prompt += f"If it does not exist, execute exactly this harmless command once: {command}. After it finishes reply exactly {token}."
    else:
        prompt = "Reply only a JSON array containing every integer from 1 through 128 inclusive in order. Do not use tools or abbreviate."
    task, _ = await suite.new_task([node(1, "verify", suite.state["endpoints"][0], prompt=prompt)])
    child = ColdDaemon(suite)
    original = suite.http
    pids, tool_pid = [], None
    try:
        await child.start()
        pids.append(child.process.pid)
        suite.http = child.http
        async with websockets.connect(child.url.replace("http:", "ws:") + "/ws",
            additional_headers={"x-workstep-desktop-token": os.environ["WORKSTEP_DESKTOP_TOKEN"]}) as ws:
            await ws.send(json.dumps({"type": "subscribe", "project_id": suite.project.id, "channels": ["execution"]}))
            await asyncio.sleep(0.05)
            await suite.request("POST", "/api/task/run", {"task_id": task, "prompt": "Execute the declared stage requirement."})
            if phase == "generation":
                async with asyncio.timeout(suite.timeout):
                    while True:
                        event = json.loads(await ws.recv())
                        suite.events.append(event)
                        native_started = event.get("name") == "workstep.acp_raw" and (event.get("value") or {}).get("method") == "item/started"
                        if event.get("task_id") == task and (event["type"] == "TEXT_MESSAGE_CONTENT" or native_started):
                            break
            else:
                deadline = time.monotonic() + suite.timeout
                while not await asyncio.to_thread(started.exists) and time.monotonic() < deadline:
                    await asyncio.sleep(0.1)
                assert await asyncio.to_thread(started.exists), "actual model did not execute the crash fixture tool"
                tool_pid = int(await asyncio.to_thread(started.read_text))
                await asyncio.sleep(1.2)  # Allow the production ownership monitor to checkpoint descendants.
            detail = await suite.request("GET", f"/api/task/{task}")
            assert detail["status"] == "running", "process kill did not interrupt a running workflow"
            await child.stop(kill=True)
        await child.start()
        pids.append(child.process.pid)
        suite.http = child.http
        detail = await child.settled(task)
        assert detail["status"] == "completed", f"production cold recovery ended as {detail['status']}"
        rows = await suite.rows(task)
        final = next(r for r in reversed(rows) if r["role"] == "assistant" and r["channel"] == "execution")
        if phase == "generation":
            assert json.loads(final["content"]) == list(range(1, 129)), "recovered generation is incomplete"
        else:
            assert final["content"].strip() == token
            assert int(await asyncio.to_thread(started.read_text)) == tool_pid, "crash recovery repeated the fixture's external side effect"
            assert not await asyncio.to_thread(lambda: psutil.pid_exists(tool_pid) and psutil.Process(tool_pid).status() != psutil.STATUS_ZOMBIE), "old tool survived recovery"
        assert len([r for r in rows if r["role"] == "user"]) == 1, "crash recovery duplicated user input"
        return {"task_id": task, "phase": phase, "daemon_pids": pids, "interrupted_tool_pid": tool_pid,
                "checks": ["SIGKILL actual daemon while work active", "complete production startup recovery", "real model finishes recovered task", "original user exactly once"]}
    finally:
        suite.http = original
        await child.stop()


def register(scenarios):
    scenarios["cold_daemon_restart"] = cold_restart
    COVERAGE["cold_daemon_restart"] = ["21.02"]
    for phase, case in (("generation", "21.03"), ("tool", "21.04")):
        name = "crash_recovery_" + phase
        scenarios[name] = partial(crash_recovery, phase=phase)
        COVERAGE[name] = [case]
