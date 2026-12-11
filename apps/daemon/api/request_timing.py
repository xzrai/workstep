"""Expose API time to response headers using the daemon's monotonic clock."""

from time import perf_counter

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class RequestTimingMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return

        start = perf_counter()

        async def send_with_timing(message: Message) -> None:
            if message["type"] == "http.response.start":
                duration_ms = (perf_counter() - start) * 1000
                MutableHeaders(scope=message).append(
                    "Server-Timing", f"workstep-daemon;dur={duration_ms:.1f}"
                )
            await send(message)

        await self.app(scope, receive, send_with_timing)
