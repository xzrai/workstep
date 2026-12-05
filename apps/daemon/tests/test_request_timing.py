from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.responses import JSONResponse

from api import request_timing


def test_timing_reports_only_api_response_start_and_retains_other_metrics(monkeypatch):
    clock = iter((4.0, 4.125))
    monkeypatch.setattr(request_timing, "perf_counter", lambda: next(clock))
    app = FastAPI()
    app.add_middleware(request_timing.RequestTimingMiddleware)

    @app.get("/api/example")
    def example():
        return JSONResponse({"ok": True}, headers={"Server-Timing": "other;dur=5"})

    @app.get("/")
    def index():
        return {"ok": True}

    with TestClient(app) as client:
        result = client.get("/api/example")
        assert result.json() == {"ok": True}
        assert result.headers["server-timing"] == "other;dur=5, workstep-daemon;dur=125.0"
        assert "server-timing" not in client.get("/").headers
