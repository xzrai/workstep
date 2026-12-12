"""Background collector: warms the in-memory cache, writes nothing, publishes targets."""
import asyncio
import inspect

import pytest

from services import quota_collector, quota_stamp
from services.quota_collector import QuotaCollector
from services.quota_stamp import forget_targets, known_targets


async def _empty_view(*_args, **_kwargs):
    return {"engines": []}


@pytest.fixture(autouse=True)
def _cheap_warmup(monkeypatch):
    """Keep sweep tests off real engine CLIs.

    The warm-up itself still runs — only its two upstream calls are stubbed, so
    the key-parity behaviour under test is not bypassed.
    """
    monkeypatch.setattr("services.provider_quota.collect_engine_quota", _empty_view)
    monkeypatch.setattr("services.provider_quota.account_quota_view", _empty_view)


@pytest.fixture(autouse=True)
def _clean():
    forget_targets()
    yield
    forget_targets()


class _Engine:
    ENGINE_ID = "qoder_sdk"
    supports_quota = True


@pytest.mark.asyncio
async def test_collector_starts_and_stops_cleanly():
    collector = QuotaCollector(interval=0.01, startup_delay=0)
    collector.start()
    assert collector.task is not None
    await collector.close()
    assert collector.task is None
    # close() must leave nothing running, or every restart leaks a task.
    assert collector.stop.is_set()


@pytest.mark.asyncio
async def test_sweep_without_quota_accounts_is_a_noop(monkeypatch):
    """A host with no quota-bearing provider must not fail or invent targets."""
    monkeypatch.setattr("services.provider_quota.resolve_targets", lambda *args: ("/tmp", []))
    assert await QuotaCollector().sweep() == 0
    assert known_targets() == {}


@pytest.mark.asyncio
async def test_sweep_publishes_targets_and_warms_the_cache(monkeypatch):
    async def fake_query(engine, cwd, *, timeout=20, provider=None):
        return {
            "engine_id": "qoder_sdk", "supported": True, "status": "ok",
            "quota": {"collected_at": 1000, "credits": {"balance": "42", "unit": "credits"}},
        }

    monkeypatch.setattr(quota_collector, "query_quota", fake_query)
    monkeypatch.setattr(
        "services.provider_quota.resolve_targets",
        lambda *args: ("/tmp", [(("account", "qoder-pat", "acc-1"), (_Engine(), {"id": "acc-1"}))]),
    )

    assert await QuotaCollector().sweep() == 1
    assert known_targets() == {("qoder_sdk", "acc-1"): ("account", "qoder-pat", "acc-1")}


@pytest.mark.asyncio
async def test_sweep_survives_a_failing_account(monkeypatch):
    """One broken CLI must not stop the remaining accounts in the same sweep."""
    async def boom(engine, cwd, *, timeout=20, provider=None):
        raise RuntimeError("codex app-server refused to start")

    monkeypatch.setattr(quota_collector, "query_quota", boom)
    monkeypatch.setattr(
        "services.provider_quota.resolve_targets",
        lambda *args: ("/tmp", [(("account", "codex", "acc-1"), (_Engine(), {"id": "acc-1"}))]),
    )
    assert await QuotaCollector().sweep() == 0


def test_stamping_is_synchronous_so_it_cannot_block_a_message():
    """An `async def` here would put an await on the message-completion path."""
    assert not inspect.iscoroutinefunction(quota_stamp.capture_snapshot)
    assert not asyncio.iscoroutine(quota_stamp.capture_snapshot("qoder_sdk", "missing"))


@pytest.mark.asyncio
async def test_stamp_reads_the_cache_exactly_once(monkeypatch):
    keys = []

    class _Fake:
        def peek(self, key):
            keys.append(key)
            return {"engines": [{
                "engine_id": "qoder_sdk", "provider_id": "acc-1", "status": "ok",
                "quota": {"credits": {"balance": "7", "unit": "credits"}},
            }]}

    monkeypatch.setattr(quota_stamp, "unified_quota_service", _Fake())
    quota_stamp.remember_target("qoder_sdk", "acc-1", ("account", "qoder-pat", "acc-1"))

    assert quota_stamp.capture_snapshot("qoder_sdk", "acc-1") == {"channels": {"c:credits": 7.0}}
    assert keys == [("host", "", "", "account", "qoder-pat", "acc-1")]


@pytest.mark.asyncio
async def test_sweep_forgets_accounts_that_disappeared(monkeypatch):
    """A provider deleted or disabled since the last sweep must leave the table."""
    from services.quota_stamp import known_targets, remember_target

    async def fake_query(engine, cwd, *, timeout=20, provider=None):
        return {"engine_id": "qoder_sdk", "supported": True, "status": "ok",
                "quota": {"collected_at": 1000, "credits": {"balance": "5", "unit": "credits"}}}

    # Previously published, but no longer in the resolved target set.
    remember_target("qoder_sdk", "acc-gone", ("account", "qoder-pat", "acc-gone"))
    assert ("qoder_sdk", "acc-gone") in known_targets()

    monkeypatch.setattr(quota_collector, "query_quota", fake_query)
    monkeypatch.setattr(
        "services.provider_quota.resolve_targets",
        lambda *args: ("/tmp", [(("account", "qoder-pat", "acc-1"), (_Engine(), {"id": "acc-1"}))]),
    )

    await QuotaCollector().sweep()
    assert ("qoder_sdk", "acc-gone") not in known_targets()
    assert ("qoder_sdk", "acc-1") in known_targets()


@pytest.mark.asyncio
async def test_loop_sweeps_repeatedly_then_stops(monkeypatch):
    """The periodic behaviour itself: more than one sweep, and close() ends it."""
    sweeps = []

    async def fake_sweep():
        sweeps.append(len(sweeps))
        return 0

    collector = QuotaCollector(interval=0.01, startup_delay=0)
    monkeypatch.setattr(collector, "sweep", fake_sweep)
    collector.start()
    await asyncio.sleep(0.08)
    await collector.close()

    assert len(sweeps) >= 2, "the loop must fire more than once"
    assert collector.task is None


@pytest.mark.asyncio
async def test_startup_delay_defers_the_first_sweep(monkeypatch):
    """Booting must not sweep before the rest of the daemon is ready."""
    sweeps = []

    async def fake_sweep():
        sweeps.append(1)
        return 0

    collector = QuotaCollector(interval=0.01, startup_delay=0.3)
    monkeypatch.setattr(collector, "sweep", fake_sweep)
    collector.start()
    await asyncio.sleep(0.08)
    assert sweeps == []
    await collector.close()
    assert sweeps == []


@pytest.mark.asyncio
async def test_a_failing_sweep_does_not_kill_the_loop(monkeypatch):
    """One bad sweep must not leave the cache cold forever."""
    attempts = []

    async def flaky():
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("transient")
        return 0

    collector = QuotaCollector(interval=0.01, startup_delay=0)
    monkeypatch.setattr(collector, "sweep", flaky)
    collector.start()
    await asyncio.sleep(0.08)
    await collector.close()

    assert len(attempts) >= 2


def test_main_starts_the_collector_and_registers_shutdown():
    """Forgetting the shutdown step leaks a task on every daemon restart."""
    import pathlib
    import re

    source = pathlib.Path(__file__).resolve().parent.parent / "main.py"
    text = source.read_text(encoding="utf-8")

    assert re.search(r"quota_collector\s*=\s*QuotaCollector\(\)", text), "collector is never built"
    assert re.search(r"quota_collector\.start\(\)", text), "collector is never started"
    assert '("quota_collector", quota_collector.close)' in text, "shutdown step is missing"


@pytest.mark.asyncio
async def test_sweep_warms_exactly_the_keys_the_endpoint_reads(monkeypatch):
    """The regression this whole sweep exists to prevent.

    Warming per-account keys the popover never reads left opening the panel
    waiting on a real 12s collection. Both views the endpoint serves must be
    refreshed through the same functions it calls.
    """
    from services.engine_quota import quota_scope_key
    from services.provider_quota import account_quota_view, collect_engine_quota

    calls = []

    async def fake_engine_view(service, scope_key, project_id, **_kwargs):
        calls.append(("engines", scope_key, project_id))
        return {"engines": [{"status": "ok", "quota": {"credits": {"balance": "1"}}}]}

    async def fake_account_view(scope, project_id, engine_id, provider_id, **_kwargs):
        calls.append(("accounts", scope, provider_id))
        return {"engines": [{"status": "ok", "quota": {"credits": {"balance": "2"}}}]}

    async def fake_query(engine, cwd, *, timeout=20, provider=None):
        return {"engine_id": "qoder_sdk", "supported": True, "status": "ok",
                "quota": {"collected_at": 1000, "credits": {"balance": "5", "unit": "credits"}}}

    monkeypatch.setattr(quota_collector, "query_quota", fake_query)
    monkeypatch.setattr("services.provider_quota.resolve_targets",
                        lambda *args: ("/tmp", [(("account", "qoder-pat", "acc-1"), (_Engine(), {"id": "acc-1"}))]))
    monkeypatch.setattr("services.provider_quota.collect_engine_quota", fake_engine_view)
    monkeypatch.setattr("services.provider_quota.account_quota_view", fake_account_view)

    collected = await QuotaCollector().sweep()

    kinds = [call[0] for call in calls]
    assert kinds == ["engines", "accounts"], "both views the popover reads must be warmed"
    assert calls[0][1] == quota_scope_key(""), "engine view must use the endpoint's scope key"
    assert calls[1][1] == quota_scope_key(""), "account view must use the endpoint's scope key"
    assert collected == 3


@pytest.mark.asyncio
async def test_a_failing_warm_up_does_not_break_the_sweep(monkeypatch):
    """Account collection can fail on a broken CLI; engine warming must survive it."""
    async def boom(*_args, **_kwargs):
        raise RuntimeError("upstream refused")

    monkeypatch.setattr("services.provider_quota.resolve_targets", lambda *args: ("/tmp", []))
    monkeypatch.setattr("services.provider_quota.collect_engine_quota", boom)
    monkeypatch.setattr("services.provider_quota.account_quota_view", boom)

    assert await QuotaCollector().sweep() == 0
