"""Run opt-in roundtable acceptance against a configured Codex engine."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from html import escape
import json
from pathlib import Path
import sys
import time
from uuid import uuid4

DAEMON = Path(__file__).resolve().parents[1]
REPO = DAEMON.parents[1]
sys.path.insert(0, str(DAEMON))

from scripts.check_workflow_live import isolated_host


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Use the configured Codex account")
    parser.add_argument("--engine", choices=("codex", "codex_sdk"), default="codex")
    parser.add_argument("--model")
    parser.add_argument("--provider")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--scenario", action="append")
    parser.add_argument("--timeout", type=int, default=180)
    return parser.parse_args()


class RoundtableAcceptance:
    def __init__(self, output, args, planned):
        self.output, self.args = output, args
        self.planned = planned
        self.state, self.events, self.records = {}, [], []
        self.engine, self.model, self.provider = args.engine, args.model, args.provider
        self.capture_process = None
        self.member_model_ready = False
        self.session = None

    async def prepare_member_model(self):
        if self.member_model_ready:
            return
        from engines.core.registry import create_engine
        from services.config import config_store
        from services.delegation_capabilities import verify
        from services.engine_actions import probe_engine
        from services.roundtable_model_options import list_options

        await asyncio.to_thread(config_store.set_engine_enabled, self.engine, True)
        if not await asyncio.to_thread(config_store.is_engine_verified, self.engine):
            probe = await probe_engine(self.engine, timeout_seconds=60, model=self.model, store=config_store)
            if not await asyncio.to_thread(config_store.is_engine_verified, self.engine):
                raise RuntimeError(f"Engine probe did not verify {self.engine} ({probe.get('message', '')})")
        adapter = create_engine(self.engine)
        verified = await verify(self.project, adapter, self.model, self.provider or "", timeout=100)
        # The isolated host has no saved catalog on a fresh install. Register
        # the model just exercised by the live probe with its scoped note.
        def register_verified_model():
            scope, owner = ("provider_id", self.provider) if self.provider else ("engine_id", self.engine)
            pricing = config_store.get_model_pricing()
            notes = pricing.get("notes", [])
            if not any(item.get("model") == self.model and item.get(scope) == owner
                       for item in notes):
                config_store.set_model_pricing({"notes": [*notes, {scope: owner, "model": self.model,
                    "selection_note": "Verified for this isolated acceptance run."}]})
            if not self.provider:
                models = config_store.get_engine_models(self.engine).get("models") or []
                if not any(item["id"] == self.model for item in models):
                    config_store.set_engine_models(self.engine, [*models, {"id": self.model}],
                                                   datetime.now(timezone.utc).isoformat())
        await asyncio.to_thread(register_verified_model)
        options = await asyncio.to_thread(list_options, self.project)
        assert any((item["engine"], item["model"], item["provider_id"]) ==
                   (self.engine, self.model, self.provider or "") for item in options), (
            "The verified Codex combination is missing from the roundtable model catalog"
        )
        self.member_model_ready = True
        self.state["environment"]["member_model_verification"] = verified
        await self.write()

    async def write(self):
        report = {
            "mode": "real_codex", "environment": self.state.get("environment", {}),
            "planned": self.planned, "scenarios": self.records,
            "passed": len(self.records) == len(self.planned)
                      and bool(self.records) and all(row["status"] == "passed" for row in self.records),
        }
        def save():
            (self.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            items = "".join(
                f"<li><strong>{escape(row['name'])}</strong> · {escape(row['status'])}"
                f"<p>{escape(row.get('error', ''))}</p></li>" for row in self.records
            )
            images = "".join(
                f'<figure><a href="screenshots/{escape(file.name)}"><img loading="lazy" src="screenshots/{escape(file.name)}"'
                f' alt="{escape(file.stem)}"></a><figcaption>{escape(file.stem)}</figcaption></figure>'
                for file in sorted((self.output / "screenshots").glob("*.png"))
            )
            (self.output / "index.html").write_text(
                "<!doctype html><html lang=zh-CN><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                "<title>圆桌 Codex 验收</title><style>body{font:16px system-ui;margin:2rem;max-width:100rem}"
                "section{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%, 26rem),1fr));gap:1rem}"
                "figure{margin:0}img{width:100%;height:20rem;object-fit:contain;background:#f2f2f2}</style>"
                f"<h1>圆桌 Codex 验收</h1><p><a href=report.json>验收记录</a></p><ul>{items}</ul>"
                f"<section>{images}</section></html>", encoding="utf-8",
            )

        await asyncio.to_thread(save)

    async def request(self, method, route, payload=None, *, key=None):
        body = {**(payload or {}), "project_id": self.project.id} if method != "GET" else None
        headers = {"Idempotency-Key": key or uuid4().hex} if route.endswith("/messages") and method == "POST" else None
        response = await self.http.request(method, route, json=body, headers=headers, params={"project_id": self.project.id})
        if not response.is_success:
            raise RuntimeError(f"{method} {route} returned {response.status_code}: {response.text[:450]}")
        return response.json()

    async def create(self, title):
        session = await self.request("POST", "/api/chat-sessions", {
            "kind": "roundtable", "title": title, "engine": self.engine, "model": self.model,
        })
        self.session = session["id"]
        self.route = f"/api/chat-sessions/{self.session}/roundtable"
        await self.request("PATCH", f"{self.route}/members/host", {
            "version": 0, "engine": self.engine, "model": self.model,
            "provider_id": self.provider, "thinking_effort": "low",
        })
        return self.session

    async def send(self, content, recipient=None, *, key=None):
        return await self.request("POST", f"{self.route}/messages", {
            "content": content, "target_agent_id": recipient, "immediate": True,
        }, key=key)

    async def snapshot(self):
        return await self.request("GET", self.route)

    async def wait(self, label, condition, *, timeout=None, terminal=None):
        deadline = time.monotonic() + (timeout if timeout is not None else self.args.timeout)
        while time.monotonic() < deadline:
            state = await self.snapshot()
            if condition(state):
                return state
            if terminal and any(row["id"] == terminal and row["status"] in {"failed", "partial", "stopped", "succeeded"}
                                for row in state["rounds"]):
                outcome = [(row["status"], row.get("error")) for row in state["rounds"] if row["id"] == terminal]
                raise AssertionError(f"{label}: round ended before the checkpoint ({outcome})")
            await asyncio.sleep(0.25)
        raise TimeoutError(label)

    async def capture(self, name, *, view="messages", visible=None, row=None, recipient=None,
                      can_stop=None, board_task=None, no_error=False, discussion=None):
        state = await self.snapshot()
        if board_task:
            member = next(item for item in state["members"] if item["name"] == board_task["member"])
            tasks = [item["task"] for item in state["topic"]["assignments"]
                     if item["agent_id"] == member["id"] and not item.get("cancelled")]
            assert any(board_task["marker"] in task for task in tasks)
            assert all(board_task["oldMarker"] not in task for task in tasks)
        frames = self.output / "frames"
        frames.mkdir(exist_ok=True)
        # Captures record only synthetic conversation content and scheduling metadata.
        for message in [*state.get("messages", []), *state.get("active_messages", [])]:
            message.pop("prompt", None)
            message.pop("events", None)
        await asyncio.to_thread((frames / f"{name}.json").write_text,
                                json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        await self.browser_command({"name": name, "view": view, "visible": visible, "row": row, "boardTask": board_task,
                                    "recipient": recipient, "canStop": can_stop, "noError": no_error,
                                    "discussion": discussion})
        widths = (320, 390, 1023, 1024, 1440) if row or recipient or board_task or discussion else (390, 1440)
        screenshots = [f"screenshots/{name}-{width}.png" for width in widths]
        if discussion:
            screenshots.extend(f"screenshots/{name}-step-{index}-{width}.png"
                               for width in (390, 1440) for index in range(1, len(discussion)))
        return screenshots

    async def browser_command(self, payload):
        if self.capture_process is None:
            self.capture_process = await asyncio.create_subprocess_exec(
                "node", str(REPO / "apps/web/scripts/check-roundtable-live.mjs"),
                str(self.http.base_url), str(self.output), self.project.name,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            )
        process = self.capture_process
        process.stdin.write((json.dumps({"session": self.session, **payload}) + "\n").encode())
        await process.stdin.drain()
        line = await asyncio.wait_for(process.stdout.readline(), timeout=60)
        result = json.loads(line)
        if not result.get("ok"):
            raise RuntimeError(f"Browser operation failed: {result.get('error', '')}")
        return result.get("delivery")

    async def close_captures(self):
        if self.capture_process:
            self.capture_process.stdin.close()
            await asyncio.wait_for(self.capture_process.wait(), timeout=15)

    async def run(self, name, func):
        self.session = None
        started = time.monotonic()
        row = {"name": name, "status": "running"}
        self.records.append(row)
        await self.write()
        try:
            row["evidence"] = await func(self)
            row["status"] = "passed"
        except Exception as error:
            from services.memory_secrets import redact
            row.update(status="failed", error_type=type(error).__name__, error=redact(str(error))[:1500])
            if self.session:
                try:
                    await self.capture(f"{name}-failed")
                except Exception:
                    pass
                try:
                    await self.request("POST", f"{self.route}/stop")
                except Exception:
                    pass
        finally:
            row["elapsed_seconds"] = round(time.monotonic() - started, 2)
            await self.write()
            print(json.dumps(row, ensure_ascii=False), flush=True)


@asynccontextmanager
async def roundtable_host(suite):
    identities = [suite.engine]
    models = {suite.engine: suite.model} if suite.model else {}
    providers = {suite.engine: suite.provider} if suite.provider else {}
    async with isolated_host(suite, identities, models, providers, {}) as endpoints:
        import main
        from agent_assistants.chat_session import ChatSessionModule
        from agent_assistants.roundtable import RoundtableModule
        from services.config import config_store
        from services.memory_secrets import redact

        suite.model, suite.provider = endpoints[0]["model"], endpoints[0]["provider"]
        await asyncio.to_thread(config_store.set_user_name, "圆桌验收")
        main.chat_session_module = chat = ChatSessionModule(main.event_bus, suite.manager)
        main.roundtable_module = roundtable = RoundtableModule(main.event_bus, suite.manager)

        def record_failures(operation):
            async def checked(*args, **kwargs):
                try:
                    return await operation(*args, **kwargs)
                except Exception as error:
                    print(f"{operation.__name__}: {type(error).__name__}: {redact(str(error))[:800]}",
                          file=sys.stderr, flush=True)
                    raise
            return checked

        roundtable._ask = record_failures(roundtable._ask)
        roundtable._host_result = record_failures(roundtable._host_result)
        try:
            yield
        finally:
            await suite.close_captures()
            await roundtable.shutdown()
            await chat.shutdown()


async def main(args):
    from scripts.roundtable_live_scenarios import SCENARIOS

    planned = args.scenario or list(SCENARIOS)
    if set(planned) - SCENARIOS.keys():
        raise ValueError("Unknown roundtable scenario")
    if not args.live:
        print(json.dumps({"mode": "plan_only", "engine": args.engine, "scenarios": planned}))
        return 0
    output = (args.output or REPO / "tmp/roundtable-live" /
              datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")).resolve()
    output.relative_to(REPO / "tmp")
    if output.exists() and any(output.iterdir()):
        raise ValueError("Output directory must be empty")
    output.mkdir(parents=True, exist_ok=True)
    suite = RoundtableAcceptance(output, args, planned)
    try:
        async with roundtable_host(suite):
            for name in planned:
                await suite.run(name, SCENARIOS[name])
    except Exception as error:
        from services.memory_secrets import redact
        suite.records.append({"name": "environment", "status": "blocked", "error_type": type(error).__name__,
                              "error": redact(str(error))[:1500]})
        await suite.write()
        print(json.dumps(suite.records[-1], ensure_ascii=False), flush=True)
        return 2
    print(f"Report: {output / 'report.json'}", flush=True)
    return int(any(row["status"] != "passed" for row in suite.records))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(parse_args())))
