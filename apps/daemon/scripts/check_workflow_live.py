"""Opt-in real HTTP/WebSocket/workflow/model acceptance; never part of default pytest."""
from __future__ import annotations

import argparse
import asyncio
import copy
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import hashlib
import importlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time

DAEMON = Path(__file__).resolve().parents[1]
REPO = DAEMON.parents[1]
sys.path.insert(0, str(DAEMON))

from scripts.workflow_live_contracts import check_receipt, check_user_delivery, check_session_transition


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--live", action="store_true", help="Actually call configured model accounts")
    result.add_argument("--engine", action="append", default=[], help="Installed engine; repeat to test a switch")
    result.add_argument("--model", action="append", default=[], help="Run-only override: engine=model")
    result.add_argument("--provider", action="append", default=[], help="Run-only override: engine=existing-provider-id")
    result.add_argument("--protocol", action="append", default=[], help="Run-only preference: provider-id=advertised-protocol")
    result.add_argument("--switch-provider", help="Existing provider ID for the primary engine")
    result.add_argument("--switch-model", help="Model supported by the alternate provider")
    result.add_argument("--incompatible-model", help="Real text model known to reject tool calling, for capability recovery acceptance")
    result.add_argument("--incompatible-provider", help="Existing provider for --incompatible-model; defaults to the selected Pydantic provider")
    result.add_argument("--timeout", type=int, default=180, help="Per operation deadline, in seconds")
    result.add_argument("--output", type=Path)
    result.add_argument("--scenario", action="append", default=[], help="Run only named scenarios")
    result.add_argument("--exclude-case", action="append", default=[], help="Explicitly exclude a case ID from this run's scope")
    return result


class Acceptance:
    def __init__(self, output: Path, timeout: int):
        self.output, self.timeout = output, timeout
        self.records, self.events, self.requests = [], [], []
        self.state = {}
        self.plan = []
        self.excluded = []

    def _write(self):
        from scripts.workflow_live_scenarios import scenarios
        from scripts.workflow_live_matrix import case_inventory
        not_run = [name for name in scenarios if name not in self.plan]
        report = {"schema": 1, "mode": "real_models", "scenarios": self.records,
                  "cases": case_inventory(self.records, self.excluded), "excluded_cases": self.excluded,
                  "planned": self.plan, "environment": self.state.get("environment", {}),
                  "not_run": not_run,
                  "passed": bool(self.plan) and len(self.records) == len(self.plan) and all(row["status"] == "passed" for row in self.records),
                  "full_suite_passed": not not_run and len(self.records) == len(scenarios)
                      and all(row["status"] == "passed" for row in self.records)}
        environment_ok = all(row["status"] == "passed" for row in self.records if row["name"] == "environment")
        report["all_cases_passed"] = environment_ok and all(row["status"] == "passed" for row in report["cases"])
        report["in_scope_cases_passed"] = environment_ok and all(
            row["status"] in {"passed", "excluded"} for row in report["cases"]
        )
        self.output.mkdir(parents=True, exist_ok=True)
        for name, data in (("report.json", report), ("http.json", self.requests), ("events.json", self.events)):
            (self.output / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        from scripts.workflow_live_report import render_report
        (self.output / "report.html").write_text(render_report(report), encoding="utf-8")

    async def write(self):
        await asyncio.to_thread(self._write)

    async def capture(self, task_id, name, *, direct=None, url=None, browser_checks=None):
        from urllib.parse import urlencode
        web = DAEMON.parent / "web"
        url = url or str(self.http.base_url).rstrip("/") + "/tasks?" + urlencode({"project": self.project.name, "task": task_id})
        process = await asyncio.create_subprocess_exec("node", "scripts/capture-workflow-live.mjs", cwd=web,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        options = {"url": url, "taskId": task_id, "output": str(self.output / "screenshots"), "name": name,
                   "headers": {} if direct else {"x-workstep-desktop-token": os.environ["WORKSTEP_DESKTOP_TOKEN"]}, "direct": direct,
                   "browserChecks": browser_checks}
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(json.dumps(options).encode()), 120 if direct or browser_checks else 60)
        except (TimeoutError, asyncio.CancelledError):
            process.kill()
            await process.wait()
            raise
        assert process.returncode == 0, "Product screenshot failed: " + stderr.decode(errors="replace")[-1200:]
        result = json.loads(stdout)
        if direct:
            self.state["direct_evidence"] = result.get("directEvidence")
        if browser_checks:
            self.state["browser_evidence"] = result.get("browserEvidence")
        return ["screenshots/" + name for name in result["screenshots"]]

    async def scenario(self, name, operation):
        from scripts.workflow_live_matrix import COVERAGE
        started = time.monotonic()
        row = {"name": name, "status": "running", "case_ids": list(COVERAGE.get(name, []))}
        self.records.append(row)
        await self.write()
        try:
            evidence = await asyncio.wait_for(operation(), self.timeout * 3)
            row.update(status="passed", evidence=evidence or {})
            if evidence and evidence.get("task_id"):
                row["screenshots"] = evidence.get("screenshots", []) + await self.capture(evidence["task_id"], name)
        except Exception as error:
            from services.memory_secrets import redact
            from scripts.workflow_live_scenarios import ScenarioBlocked
            environment_error = any(word in str(error).casefold() for word in (
                "quota has been exhausted", "rate limit", "status_code: 429", "status_code: 401", "status_code: 403",
                "connection error", "invalid url", "not installed",
            ))
            row.update(status="blocked" if isinstance(error, ScenarioBlocked) or environment_error else "failed", error_type=type(error).__name__,
                       error=redact(str(error))[:1600])
            if name in {"context_bootstrap", "native_followup", "provider_switch", "engine_switch", "reset_session",
                        "context_changes", "idempotent_resume", "reconnect_history", "runtime_restart"}:
                self.state.pop("context_bootstrap", None)
        finally:
            row["elapsed_seconds"] = round(time.monotonic() - started, 3)
            await self.write()
            print(json.dumps(row, ensure_ascii=False), flush=True)
        return row["status"] == "passed"

    async def request(self, method, path, body=None, *, expected=200):
        import httpx
        url = httpx.URL(path).copy_merge_params({"project_id": self.project.id})
        response = await self.http.request(method, url, json=body)
        data = response.json()
        self.requests.append({"method": method, "path": path, "status": response.status_code,
                              "body": body, "response": data})
        await self.write()
        assert response.status_code == expected, f"HTTP {response.status_code} for {method} {path}: {data}"
        return data

    async def new_task(self, nodes, connections=(), description="Synthetic workflow acceptance"):
        workflow = await self.request("POST", "/api/workflow/create", {
            "name": "Acceptance" + secrets.token_hex(4),
            "steps": {"nodes": nodes, "connections": list(connections)},
        })
        task = await self.request("POST", "/api/task/create", {
            "title": "Acceptance" + secrets.token_hex(4), "description": description,
            "workflow_id": workflow["id"], "auto_start": False,
        })
        return task["id"], workflow["id"]

    async def settled(self, task_id, step_key, wanted=("passed",)):
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            detail = await self.request("GET", f"/api/task/{task_id}")
            step = next((item for item in detail["steps"] if item["step_key"] == step_key), {})
            active = task_id in self.runtime._runners
            if step.get("status") in wanted and not active:
                # The runner may finish between the GET and the in-memory check.
                # Re-read after observing it idle to avoid returning its penultimate snapshot.
                final = await self.request("GET", f"/api/task/{task_id}")
                if task_id not in self.runtime._runners:
                    return final
            if step.get("status") in {"failed", "cancelled"} and not active:
                raise AssertionError(f"{step_key} ended as {step.get('status')}: {step.get('error')}")
            await asyncio.sleep(0.25)
        raise TimeoutError(f"{step_key} did not reach {wanted}")

    async def rows(self, task_id):
        response = await self.request("GET", f"/api/task/{task_id}/history?limit=300")
        rows = response["messages"]
        await asyncio.to_thread((self.output / f"history-{task_id}.json").write_text,
                                json.dumps(rows, ensure_ascii=False, indent=2))
        return rows

    async def binding(self, task_id, step_key="verify"):
        from models import TaskStep
        def read(_project):
            row = TaskStep.get((TaskStep.task == task_id) & (TaskStep.step_key == step_key))
            return {key: getattr(row, key) for key in ("session_id", "session_provider", "review_session_id",
                "review_session_engine", "review_session_provider", "pending_handoff_json")}
        return await self.manager.run_db(self.project.id, read)

    async def resume(self, task_id, content, **options):
        return await self.request("POST", f"/api/task/{task_id}/step/verify/resume", {"content": content, **options})

    async def receipt(self, task_id, expected):
        await self.settled(task_id, "verify")
        rows = await self.rows(task_id)
        row = next(row for row in reversed(rows) if row["channel"] == "execution"
                   and row["step_key"] == "verify" and row["role"] == "assistant")
        assert row["run_status"] == "succeeded", "execution failed"
        check_receipt(row["content"], expected)
        return row, rows


def host_config_snapshot(path):
    try:
        with path.open("rb") as config_file:
            digest = hashlib.file_digest(config_file, "sha256").digest()
            metadata = os.fstat(config_file.fileno())
    except FileNotFoundError:
        return None, {"exists": False}
    return digest, {
        "exists": True,
        "size_bytes": metadata.st_size,
        "modified_ns": metadata.st_mtime_ns,
        "inode": metadata.st_ino,
    }


@asynccontextmanager
async def isolated_host(suite, engine_ids, models, providers, protocols):
    # Resolve installed packages before moving config discovery. Provider keys
    # stay in memory; all project/config mutations belong to this test run.
    from services.engine_packages import prepare_engine_package_dir
    await asyncio.to_thread(prepare_engine_package_dir)
    import services.config as config
    source = await asyncio.to_thread(lambda: copy.deepcopy(config.config_store._load()))
    source_file = config.CONFIG_FILE
    source_digest, source_stat = await asyncio.to_thread(host_config_snapshot, source_file)
    for provider_id, protocol in protocols.items():
        provider = next((row for row in source.get("providers", []) if row["id"] == provider_id), None)
        if not provider or protocol not in provider.get("protocols", []):
            raise ValueError("Protocol override must be advertised by an existing provider")
        provider["protocols"] = [protocol]
    from engines.core.registry import create_engine
    endpoints = []
    for identity in engine_ids:
        engine = await asyncio.to_thread(create_engine, identity)
        if engine is None or not await asyncio.to_thread(engine.is_installed):
            raise RuntimeError(f"Engine not installed: {identity}")
        provider_id = engine.resolve_provider_id(providers.get(identity, ""))
        if provider_id:
            provider = config.config_store.get_provider(provider_id)
            if provider is None or not provider.get("enabled", True):
                raise ValueError(f"Engine {identity} requires an enabled provider. Check --provider {identity}=ID.")
        endpoints.append({"engine": identity, "model": models.get(identity) or config.config_store.get_engine_default_model(identity),
                          "provider": provider_id, "live": engine.supports_live_step_message,
                          "resume": engine.supports_resume, "runtime_version": await asyncio.to_thread(engine.get_version)})
    def revision():
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True)
        dirty = subprocess.run(["git", "diff", "--quiet"], cwd=REPO, capture_output=True)
        return {"revision": head.stdout.strip() if head.returncode == 0 else None,
                "uncommitted_changes": dirty.returncode == 1}
    suite.state["environment"] = {"endpoints": endpoints, "protocol_overrides": protocols,
                                  "source": await asyncio.to_thread(revision),
                                  "transport": "loopback TCP HTTP + WebSocket"}
    config.CONFIG_DIR = suite.output / "config"
    config.CONFIG_FILE = config.CONFIG_DIR / "config.json"
    config.config_store._cache = {key: value for key, value in source.items()
        if key.endswith("_engine") or key.startswith("engine_") or key in {"providers", "provider_models", "model_pricing", "claude_permission_mode"}}
    config.config_store._cache.update({"execution_default_engine": engine_ids[0],
        "projects": {}, "user": {"name": "WorkflowAcceptance"},
        "device": {"device_id": "workflow-acceptance", "device_name": "WorkflowAcceptance"},
        "default_project_directory": str(suite.output)})
    save = config.config_store._save
    def safe_save():
        current = config.config_store._cache
        try:
            config.config_store._cache = {key: current[key] for key in ("projects", "user", "device") if key in current}
            save()
        finally:
            config.config_store._cache = current
    config.config_store._save = safe_save
    os.environ["WORKSTEP_CONFIG_DIR"] = str(config.CONFIG_DIR)
    os.environ["WORKSTEP_DESKTOP_TOKEN"] = secrets.token_hex(32)
    os.environ["WORKSTEP_SKIP_CUSTOM_ENGINES"] = "1"
    os.environ["WORKSTEP_DAEMON_DIR"] = str(DAEMON)
    main = await asyncio.to_thread(importlib.import_module, "main")
    import httpx
    import uvicorn
    import websockets
    from services.task import TaskService
    from services.workflow_runtime import WorkflowRuntime
    from streaming.bus import EventBus
    from services.local_cli import LocalCliRuntime
    from engines.core.session_pool import close_session_pools
    from engines.core.acp_base import AcpEngineBase
    assert all(isinstance(create_engine(endpoint["engine"]), AcpEngineBase) for endpoint in endpoints)
    manager, bus = main.project_manager, EventBus()
    runtime = WorkflowRuntime(bus, manager)
    main.project_manager, main.event_bus = manager, bus
    main.task_service, main.workflow_runtime = TaskService(bus), runtime
    for module_name in ("api.project", "api.workflow", "api.history", "api.search"):
        importlib.import_module(module_name).project_manager = manager
    project = await asyncio.to_thread(manager.init_project, suite.output / "project", "WorkflowAcceptance")
    suite.manager, suite.runtime, suite.project = manager, runtime, project
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    url = f"http://127.0.0.1:{sock.getsockname()[1]}"
    os.environ["WORKSTEP_DAEMON_URL"] = url
    os.environ["WORKSTEP_CLI_PYTHON"] = sys.executable
    discovery = LocalCliRuntime(url)
    await asyncio.to_thread(discovery.publish)
    main.app.state.local_cli_runtime = discovery
    server = uvicorn.Server(uvicorn.Config(main.app, lifespan="off", log_level="error"))
    serving = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        async with asyncio.timeout(15):
            while not server.started:
                if serving.done():
                    await serving
                    raise RuntimeError("Acceptance server did not start")
                await asyncio.sleep(0.02)
        headers = {"x-workstep-desktop-token": os.environ["WORKSTEP_DESKTOP_TOKEN"]}
        async with httpx.AsyncClient(base_url=url, headers=headers, timeout=30, trust_env=False) as client:
            suite.http = client
            async def connect():
                suite.socket = await websockets.connect(url.replace("http:", "ws:") + "/ws", additional_headers=headers)
                await suite.socket.send(json.dumps({"type": "subscribe", "project_id": project.id,
                    "channels": ["execution", "review", "coordinator"]}))
                async def receive():
                    async for raw in suite.socket:
                        suite.events.append(json.loads(raw))
                suite.receiver = asyncio.create_task(receive())
                await asyncio.sleep(0.05)
            async def disconnect():
                await suite.socket.close()
                await asyncio.gather(suite.receiver, return_exceptions=True)
            suite.connect, suite.disconnect = connect, disconnect
            await connect()
            try:
                yield endpoints
            finally:
                await disconnect()
    finally:
        await suite.runtime.shutdown()
        from engines.codex_sdk_clients import close_codex_clients
        await close_codex_clients()
        await close_session_pools()
        server.should_exit = True
        await serving
        await asyncio.to_thread(discovery.close)
        main.app.state.local_cli_runtime = None
        await bus.close()
        await asyncio.to_thread(manager.close_all)
        final_digest, final_stat = await asyncio.to_thread(host_config_snapshot, source_file)
        suite.state["environment"]["host_config_integrity"] = {
            "unchanged": source_digest == final_digest,
            "before": source_stat,
            "after": final_stat,
        }
        assert source_digest == final_digest, "Host configuration changed"
        await suite.write()


async def main(args):
    from scripts.workflow_live_scenarios import scenarios
    from scripts.workflow_live_matrix import case_inventory
    selected = args.scenario or list(scenarios)
    unknown = set(selected) - scenarios.keys()
    if unknown:
        raise ValueError("Unknown scenarios: " + ", ".join(sorted(unknown)))
    if "resource_cleanup" in selected:
        # The cleanup probe shuts down the shared runtime and must run once at the end.
        selected = [name for name in selected if name != "resource_cleanup"] + ["resource_cleanup"]
    if set(args.exclude_case) - {row["id"] for row in case_inventory([])}:
        raise ValueError("Unknown excluded case ID")
    if not args.live:
        print(json.dumps({"mode": "plan_only", "scenarios": selected,
                          "engines": args.engine, "requires": "--live for real model calls"}, indent=2))
        return 0
    if not args.engine:
        raise ValueError("Select at least one installed engine with --engine")
    output = (args.output or REPO / "tmp/workflow-live" / datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")).resolve()
    output.relative_to(REPO / "tmp")
    if await asyncio.to_thread(lambda: output.exists() and any(output.iterdir())):
        raise ValueError("Output directory must be new or empty")
    suite = Acceptance(output, args.timeout)
    suite.plan = selected
    suite.excluded = args.exclude_case
    suite.state.update(switch_provider=args.switch_provider, switch_model=args.switch_model)
    suite.state.update(incompatible_model=args.incompatible_model, incompatible_provider=args.incompatible_provider)
    try:
        models = dict(value.split("=", 1) for value in args.model)
        providers = dict(value.split("=", 1) for value in args.provider)
        protocols = dict(value.split("=", 1) for value in args.protocol)
        if (models.keys() | providers.keys()) - set(args.engine):
            raise ValueError("Overrides must refer to a selected engine")
        async with isolated_host(suite, args.engine, models, providers, protocols) as endpoints:
            suite.state["endpoints"] = endpoints
            for name in selected:
                await suite.scenario(name, lambda name=name: scenarios[name](suite))
    except Exception as error:
        from services.memory_secrets import redact
        suite.records.append({"name": "environment", "status": "blocked", "error_type": type(error).__name__,
                              "error": redact(str(error))[:1600]})
        await suite.write()
        print(json.dumps({"status": "blocked", "error_type": type(error).__name__, "report": str(output / "report.json")}))
        return 2
    await suite.write()
    passed = all(row["status"] == "passed" for row in suite.records)
    print(json.dumps({"passed": passed, "report": str(output / "report.json")}))
    return 0 if passed else 1


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main(parser().parse_args())))
    except (ValueError, KeyboardInterrupt) as error:
        print(json.dumps({"status": "blocked", "error_type": type(error).__name__}))
        raise SystemExit(2)
