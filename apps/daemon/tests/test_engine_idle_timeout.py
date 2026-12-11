import pytest
import asyncio

from services.config import ConfigStore


@pytest.mark.anyio
async def test_timeout_remains_error_when_engine_converts_cancellation_to_a_status():
    from engines.core.events import InternalEvent
    from services.task_runner import _with_engine_idle_timeout

    stopped = []
    class Engine:
        async def stop(self):
            stopped.append(True)

    async def stream():
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            yield InternalEvent(type="status", data={"status": "cancelled"})

    events = [event async for event in _with_engine_idle_timeout(Engine(), stream(), 0.02)]
    assert [event.type for event in events] == ["error"]
    assert "without output" in events[0].data["message"]
    assert stopped == [True]


@pytest.mark.anyio
async def test_cancelling_watchdog_closes_its_pending_read_without_a_late_event():
    from services.task_runner import _with_engine_idle_timeout

    closed = asyncio.Event()
    entered = asyncio.Event()
    async def stream():
        try:
            entered.set()
            await asyncio.sleep(5)
            yield None
        finally:
            closed.set()

    watching = _with_engine_idle_timeout(None, stream(), 10)
    reading = asyncio.create_task(anext(watching))
    await entered.wait()
    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reading
    assert closed.is_set()
    await watching.aclose()


@pytest.mark.parametrize("values", [{}, {"engine_idle_timeout_seconds": None},
                                    {"engine_idle_timeout_seconds": "invalid"}])
def test_engine_idle_timeout_defaults_to_twenty_minutes(values):
    store = ConfigStore()
    store._cache = values
    assert store.get_engine_idle_timeout_seconds() == 1200


@pytest.mark.parametrize("value, expected", [(600, 600), ("1200", 1200),
                                           (0, 0), (-1, 0)])
def test_engine_idle_timeout_preserves_explicit_configuration(value, expected):
    store = ConfigStore()
    store._cache = {"engine_idle_timeout_seconds": value}
    assert store.get_engine_idle_timeout_seconds() == expected
