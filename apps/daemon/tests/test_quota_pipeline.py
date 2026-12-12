"""The whole chain: a collector sweep warms the cache, a finishing message is
stamped from it, and the statistics endpoint reports the consumption.

Each link is unit-tested elsewhere; this pins that they compose, which is where
a cache-key or unit mismatch would otherwise hide.
"""
from datetime import datetime, timedelta, timezone

import peewee as pw
import pytest

from models import ChatMessage, ChatSession, Message
from models.base import db_proxy
from services import quota_collector, quota_stamp
from services.engine_quota import UnifiedQuotaService
from services.quota_collector import QuotaCollector
from services.quota_usage import QuotaUsageModule

IDENTITY = ("account", "codebuddy-workbuddy", "acc-1")


class _Engine:
    ENGINE_ID = "codebuddy"
    supports_quota = True


class _Manager:
    def __init__(self, project):
        self._project = project

    def iter_projects(self):
        return iter([self._project])

    @staticmethod
    def activate_project_by_id(_project_id):
        import contextlib

        return contextlib.nullcontext()


class _Project:
    id = "p1"


@pytest.fixture
def pipeline(monkeypatch):
    """Real cache, real collector, real message table — only the CLI is faked."""
    db = pw.SqliteDatabase(":memory:")
    db.connect(reuse_if_open=True)
    token = db_proxy.activate(db)
    db.create_tables([Message, ChatMessage, ChatSession], safe=True)

    # A mutable clock lets a test step past the 5-minute TTL the way real time would.
    clock = [1000.0]
    service = UnifiedQuotaService(clock=lambda: clock[0], wall_clock=lambda: clock[0])
    monkeypatch.setattr(quota_stamp, "unified_quota_service", service)
    monkeypatch.setattr(quota_collector, "unified_quota_service", service)

    balance = [150.0]

    async def fake_query(engine, cwd, *, timeout=20, provider=None):
        return {
            "engine_id": "codebuddy", "supported": True, "status": "ok",
            "quota": {"collected_at": 1000, "credits": {"balance": str(balance[0]), "unit": "credits"}},
        }

    monkeypatch.setattr(quota_collector, "query_quota", fake_query)
    monkeypatch.setattr(
        "services.provider_quota.resolve_targets",
        lambda *args: ("/tmp", [(IDENTITY, (_Engine(), {"id": "acc-1"}))]),
    )

    async def empty_view(*_args, **_kwargs):
        return {"engines": []}

    # The popover warm-up is covered by its own tests; here it would otherwise
    # reach real engine CLIs and time the pipeline out.
    monkeypatch.setattr("services.provider_quota.collect_engine_quota", empty_view)
    monkeypatch.setattr("services.provider_quota.account_quota_view", empty_view)
    quota_stamp.forget_targets()

    yield service, balance, clock

    db_proxy.reset(token)
    db.close()
    quota_stamp.forget_targets()


def _stamp_message(identifier, position, created_at):
    payload = quota_stamp.encode(quota_stamp.capture_snapshot("codebuddy", "acc-1"))
    Message.create(id=identifier, task="t1", step_key="build", role="assistant",
                   position=position, run_status="succeeded", provider_id="acc-1",
                   engine="codebuddy", quota_json=payload, created_at=created_at)
    return payload


@pytest.mark.anyio
async def test_sweep_then_finish_then_report(pipeline):
    service, balance, clock = pipeline
    now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)

    # 1. The collector warms the cache and publishes the account.
    assert await QuotaCollector().sweep() == 1
    assert quota_stamp.known_targets() == {("codebuddy", "acc-1"): IDENTITY}

    # 2. A finishing message reads the balance straight out of the warm cache.
    first = _stamp_message("m1", 1, now - timedelta(minutes=60))
    assert first == '{"channels":{"c:credits":150.0}}'

    # 3. The account spends credits. Inside the TTL a sweep must NOT re-collect —
    # that throttle is the whole point of the 5-minute window.
    balance[0] = 137.5
    await QuotaCollector().sweep()
    assert _stamp_message("m2", 2, now - timedelta(minutes=30)) == first

    # 5. Once the window passes, the next sweep picks up the new balance.
    clock[0] += 301
    await QuotaCollector().sweep()
    assert _stamp_message("m3", 3, now - timedelta(minutes=5)) == '{"channels":{"c:credits":137.5}}'

    # 6. The dashboard reports exactly what the account spent in between.
    report = QuotaUsageModule(_Manager(_Project())).report(range_key="30d", timezone="UTC")
    rows = [row for day in report["days"] for row in day["providers"]]
    assert [row["credits_used"] for row in rows] == [12.5]
    assert rows[0]["provider_id"] == "acc-1"


@pytest.mark.anyio
async def test_cold_cache_produces_no_samples_at_all(pipeline):
    """Without a sweep nothing is stamped, and the report stays honestly empty."""
    now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    assert _stamp_message("m1", 1, now) is None
    assert Message.get_by_id("m1").quota_json is None
    assert QuotaUsageModule(_Manager(_Project())).report(range_key="30d")["days"] == []


@pytest.mark.anyio
async def test_a_signed_out_account_stops_being_stamped(pipeline):
    service, _balance, _clock = pipeline
    now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)

    await QuotaCollector().sweep()
    assert _stamp_message("m1", 1, now) is not None

    service.invalidate_account("acc-1")
    assert _stamp_message("m2", 2, now + timedelta(minutes=1)) is None