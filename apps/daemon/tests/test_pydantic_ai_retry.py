"""A spent run budget is terminal — retrying it only doubles the ceiling."""

import pytest

from engines.core.events import InternalEvent
from engines.pydantic_ai import PydanticAIEngine

BUDGET = (
    "The next request would exceed the request_limit of 1000. Consider raising the limit, "
    "or see the docs on usage limits for budget-aware patterns: "
    "https://pydantic.dev/docs/ai/core-concepts/agent/#usage-limits"
)


@pytest.fixture
def anyio_backend():
    return "asyncio"


class FailingEngine(PydanticAIEngine):
    """Fails every spawn with ``message``, counting the attempts it receives."""

    def __init__(self, message):
        super().__init__()
        self.message = message
        self.calls = 0

    async def spawn(self, prompt, cwd, session_id=None, **kwargs):
        self.calls += 1
        yield InternalEvent("session_started", {"session_id": session_id or "run"})
        yield InternalEvent("error", {"message": self.message})


@pytest.mark.parametrize("message", [
    BUDGET,
    "The next request would exceed the input_tokens_limit of 8000 (input_tokens=8001)",
    "The next request would exceed the total_tokens_limit of 8000 (total_tokens=8001)",
    "The next request would exceed the `cost_limit` of 1.5 (`cost`=Decimal('2'))",
    "Exceeded the output_tokens_limit of 8000 (output_tokens=8001)",
    "The next tool call(s) would exceed the tool_calls_limit of 50 (tool_calls=51).",
    "UsageLimitExceeded",
])
def test_every_usage_limit_message_is_non_retryable(message):
    assert PydanticAIEngine()._execution_retry_delays(message) == ()


@pytest.mark.parametrize("message", [
    "transient transport failure",
    "Connection reset by peer",
    "Selected model is at capacity. Please try a different model.",
    "429 rate limit reached",
    "",
])
def test_other_failures_keep_the_immediate_retry(message):
    assert PydanticAIEngine()._execution_retry_delays(message) == (0,)


@pytest.mark.anyio
async def test_spent_budget_surfaces_without_a_second_run(monkeypatch, tmp_path):
    async def sleep(delay):
        pytest.fail("a spent budget must not be retried")

    monkeypatch.setattr("engines.core.acp_base.asyncio.sleep", sleep)
    engine = FailingEngine(BUDGET)
    events = [e async for e in engine.spawn_with_retry(prompt="hello", cwd=str(tmp_path))]
    # One attempt only: a retry would resume with a fresh UsageLimits and burn
    # the ceiling again before failing identically.
    assert engine.calls == 1
    assert [e.data["message"] for e in events if e.type == "error"] == [BUDGET]
    assert not any(e.data.get("status") == "retrying" for e in events)


@pytest.mark.anyio
async def test_spent_budget_promotes_the_last_narration_to_the_answer(monkeypatch):
    """A run that dies without a final answer still has to leave a body behind.

    The tool call demotes buffered text to the thought channel *before* the
    budget is checked, so ``pending`` is already empty when the limit fires —
    flushing it recovers nothing. The answer has to come from narration that
    was already emitted, or the saved message is the failure placeholder.
    """
    from pydantic_ai import Agent
    from pydantic_ai.exceptions import UsageLimitExceeded
    from pydantic_ai.models.function import DeltaToolCall, FunctionModel

    import engines.pydantic_ai.engine as engine_module

    monkeypatch.setattr(engine_module, "PYDANTIC_AI_REQUEST_LIMIT", 1)

    requests = 0

    async def model(messages, info):
        nonlocal requests
        requests += 1
        yield "I read the file and found the bug"
        yield {0: DeltaToolCall(name="probe", json_args="{}", tool_call_id="probe")}

    async def probe() -> str:
        return "ok"

    agent = Agent(FunctionModel(stream_function=model), tools=[probe])
    collected: list = []

    async def on_event(event):
        collected.append(event)

    with pytest.raises(UsageLimitExceeded):
        await PydanticAIEngine()._stream_agent_run(agent, prompt="go", on_event=on_event)

    assert requests == 1
    answers = [
        event.data["content"]["text"] for event in collected
        if event.type == "agent_message_chunk" and event.data.get("phase") == "final_answer"
    ]
    assert answers == ["I read the file and found the bug"]


@pytest.mark.anyio
async def test_ordinary_failure_still_retries_once(monkeypatch, tmp_path):
    engine = FailingEngine("Connection reset by peer")
    events = [e async for e in engine.spawn_with_retry(prompt="hello", cwd=str(tmp_path))]
    assert engine.calls == 2
    retries = [e.data for e in events if e.data.get("status") == "retrying"]
    assert [e["attempt"] for e in retries] == [2]
    assert [e.data["message"] for e in events if e.type == "error"] == ["Connection reset by peer"]