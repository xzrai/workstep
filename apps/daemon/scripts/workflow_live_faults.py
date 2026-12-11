"""Controlled network faults through a real TCP endpoint and production API engine.

Fault responses are deliberately injected, not claimed as actual vendor outages.
Recovery always calls the configured real vendor/model.
"""
import asyncio
import copy
from contextlib import asynccontextmanager
from functools import partial
import socket

from scripts.workflow_live_edges import marker, reply, start
from scripts.workflow_live_scenarios import node, ScenarioBlocked
from scripts.workflow_live_matrix import COVERAGE


@asynccontextmanager
async def fault_endpoint(suite, mode):
    import uvicorn
    from fastapi import FastAPI
    from starlette.responses import JSONResponse, StreamingResponse, Response
    from services.config import config_store

    endpoint = next((e for e in suite.state["endpoints"] if e["engine"] == "pydantic_ai"), None)
    if endpoint is None:
        raise ScenarioBlocked("Controlled wire faults require the installed pydantic_ai engine and a working real provider")
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    app = FastAPI()
    requests = []

    @app.post("/{path:path}")
    async def fail(path: str):
        requests.append(path)
        if mode == "invalid_review":
            async def invalid_review():
                yield b'data: {"id":"review-fault","object":"chat.completion.chunk","model":"acceptance","choices":[{"index":0,"delta":{"role":"assistant","content":"INVALID_JSON"},"finish_reason":null}]}\n\n'
                yield b'data: {"id":"review-fault","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
                yield b'data: [DONE]\n\n'
            return StreamingResponse(invalid_review(), media_type="text/event-stream")
        if mode == "timeout":
            await asyncio.sleep(15)
            return Response(status_code=504)
        if mode in {"truncated", "stream_disconnect"}:
            async def broken():
                if mode == "truncated":
                    yield b'data: {"id":"cut-json","choices":[\n\n'
                    return
                yield b'data: {"id":"incomplete","choices":[{"index":0,"delta":{"content":"partial"}}]}\n\n'
                if mode == "stream_disconnect":
                    raise RuntimeError("Injected acceptance stream disconnect")
            return StreamingResponse(broken(), media_type="text/event-stream")
        return JSONResponse({"error": {"message": "Injected workflow acceptance fault", "type": "acceptance_fault"}}, status_code=int(mode))

    identity = "acceptance-fault-" + str(port)
    source = config_store.get_provider(endpoint["provider"])
    if source is None:
        raise ScenarioBlocked("A real configured API provider is required for recovery")
    provider = {**copy.deepcopy(source), "id": identity, "name": "AcceptanceFault", "api_key": "acceptance-synthetic-key",
                "base_url": f"http://127.0.0.1:{port}/v1", "protocols": ["openai_chat_completions"],
                "protocol_base_urls": {"openai_chat_completions": f"http://127.0.0.1:{port}/v1"}}
    originals = config_store._cache["providers"]
    idle = config_store._cache.get("engine_idle_timeout_seconds", 1200)
    config_store._cache["providers"] = [*originals, provider]
    if mode == "timeout":
        config_store._cache["engine_idle_timeout_seconds"] = 3
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="critical"))
    serving = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started:
            if serving.done():
                await serving
            await asyncio.sleep(0.01)
        if mode == "offline":
            server.should_exit = True
            await serving
        yield {**endpoint, "provider": identity}, endpoint, requests
    finally:
        config_store._cache["providers"] = originals
        config_store._cache["engine_idle_timeout_seconds"] = idle
        server.should_exit = True
        await serving


async def fault_recovery(suite, mode):
    token = marker()
    async with fault_endpoint(suite, mode) as (fault, healthy, calls):
        task, _ = await suite.new_task([node(1, "verify", fault, prompt="Reply exactly " + token)])
        content = "Recoverable user request " + marker()
        await suite.resume(task, content, allow_pending=True)
        await suite.settled(task, "verify", wanted=("failed",))
        rows = await suite.rows(task)
        assert not calls if mode == "offline" else calls, "real engine did not exercise the requested network fault"
        assert any(row["role"] == "user" and row["content"] == content for row in rows), "fault lost original request"
        await suite.capture(task, "fault-" + mode)
    await suite.request("PATCH", f"/api/task/{task}/step/verify/config", {
        "engine": healthy["engine"], "model": healthy["model"], "config": {"provider_id": healthy["provider"]}, "context_mode": "none"})
    await suite.resume(task, "Continue the original stage requirement.", reset_step=True)
    await reply(suite, task, token)
    return {"task_id": task, "fault": mode, "fault_http_requests": len(calls),
            "fault_source": "controlled local TCP endpoint, not an actual vendor outage",
            "recovery_provider": healthy["provider"], "checks": ["production engine observes injected failure", "original user persists", "real vendor recovery"]}


async def retry_failed_message(suite):
    token = marker()
    async with fault_endpoint(suite, "500") as (fault, healthy, calls):
        source = node(1, "source", suite.state["endpoints"][0], outputs=[{"name": "source", "type": "text"}],
            prompt=f"Actually write exactly {token} to the declared source.txt output. Reply SOURCE_READY.")
        verify = node(2, "verify", fault, inputs=[{"name": "source"}],
            prompt="Read the declared source.txt input and reply exactly with its content.")
        task, _ = await suite.new_task([source, verify], [{"from": 1, "fromPort": 0, "to": 2, "toPort": 0}])
        await start(suite, task)
        await suite.settled(task, "verify", wanted=("failed",))
        rows = await suite.rows(task)
        failed = next(row for row in reversed(rows) if row["step_key"] == "verify" and row["role"] == "assistant")
        assert failed["run_status"] == "failed"
        assert len(calls) == 6, "bounded engine/SDK retry policy changed"
    await suite.request("PATCH", f"/api/task/{task}/step/verify/config", {
        "engine": healthy["engine"], "model": healthy["model"], "config": {"provider_id": healthy["provider"]}, "context_mode": "none"})
    await suite.request("POST", f"/api/task/{task}/messages/{failed['id']}/retry", {})
    _, result, rows = await reply(suite, task, token)
    assert result["id"] == failed["id"], "retry duplicated the original failed message"
    assert len([r for r in rows if r["role"] == "assistant" and r["step_key"] == "source"]) == 1, "successful upstream repeated"
    return {"task_id": task, "retried_message_id": failed["id"], "failed_wire_requests": len(calls),
            "checks": ["real upstream writes once", "bounded controlled 500 failure", "actual retry API", "same message identity", "real provider reads preserved upstream"]}


def register(scenarios):
    modes = {"401": ["22.03"], "403": [], "429": ["22.04"], "500": ["22.05"], "offline": ["22.02"],
             "timeout": ["22.01"], "stream_disconnect": ["22.06"], "truncated": ["22.07", "22.08"]}
    for mode, cases in modes.items():
        name = "network_fault_" + mode
        scenarios[name] = partial(fault_recovery, mode=mode)
        COVERAGE[name] = cases
    scenarios["retry_failed_message"] = retry_failed_message
    COVERAGE["retry_failed_message"] = ["14.01", "14.02", "14.03", "14.04", "14.05", "14.06"]
