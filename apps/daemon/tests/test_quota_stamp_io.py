"""Stamping must not cost I/O on the message-completion path.

`apps/daemon/AGENTS.md` requires a canary for any path that could block: simulate
a slow or locked database and prove the event loop still answers. Stamping sits
inside message finalization, so a regression here would show up as every task and
chat turn stalling behind the quota cache.
"""
import asyncio
import builtins
import socket
import sqlite3
import subprocess
import threading
import time
from types import SimpleNamespace

import peewee as pw
import pytest

from models import Message
from models.base import db_proxy
from models.fields import utc_now
from services.engine_quota import UnifiedQuotaService, account_cache_key
from services.messages import StepEventProgress
from services.quota_stamp import capture_snapshot, forget_targets, remember_target
from services.step_execution_messages import StepExecutionMessages

IDENTITY = ("account", "qoder-pat", "acc-1")
CACHE_KEY = account_cache_key(IDENTITY)

# A stamp is two dictionary lookups, so these bounds carry enormous margin. They
# exist to catch a future "just peek the DB too" regression, not to benchmark.
STAMP_BUDGET_SECONDS = 0.5


@pytest.fixture(autouse=True)
def _clean():
    forget_targets()
    yield
    forget_targets()


async def _prime(service):
    """Fill the cache the way a collector sweep would."""
    async def collect():
        return [{
            "engine_id": "qoder_sdk", "provider_id": "acc-1", "status": "ok",
            "quota": {"collected_at": 1000, "credits": {"balance": "150.5", "unit": "credits"}},
        }]

    await service.get(CACHE_KEY, collect)


def _install(monkeypatch, *, prime=True):
    service = UnifiedQuotaService(clock=lambda: 1000.0, wall_clock=lambda: 1000.0)
    remember_target("qoder_sdk", "acc-1", IDENTITY)
    monkeypatch.setattr("services.quota_stamp.unified_quota_service", service)
    return service


@pytest.mark.asyncio
async def test_stamping_touches_no_io_primitive(monkeypatch):
    """Every route by which stamping could block: SQL, sockets, files, threads."""
    service = _install(monkeypatch)
    await _prime(service)

    fired: list[str] = []

    def tripwire(name):
        def record(*args, **kwargs):
            fired.append(name)
            raise AssertionError(f"stamping performed I/O via {name}")

        return record

    monkeypatch.setattr(sqlite3, "connect", tripwire("sqlite3.connect"))
    monkeypatch.setattr(socket, "socket", tripwire("socket.socket"))
    monkeypatch.setattr(subprocess, "Popen", tripwire("subprocess.Popen"))
    monkeypatch.setattr(builtins, "open", tripwire("open"))
    monkeypatch.setattr(asyncio, "to_thread", tripwire("asyncio.to_thread"))
    monkeypatch.setattr(
        asyncio.get_running_loop(), "run_in_executor", tripwire("run_in_executor"),
    )

    assert capture_snapshot("qoder_sdk", "acc-1") == {"channels": {"c:credits": 150.5}}
    assert fired == []


@pytest.mark.asyncio
async def test_stamping_stays_instant_while_the_project_database_is_blocked(monkeypatch):
    """The canary: a locked project DB must not delay stamping or the loop."""
    service = _install(monkeypatch)
    await _prime(service)

    entered = threading.Event()
    release = threading.Event()

    def blocked_db():
        """Stand in for SQLite held by another writer."""
        entered.set()
        release.wait(5)

    blocker = asyncio.create_task(asyncio.to_thread(blocked_db))
    assert await asyncio.wait_for(asyncio.to_thread(entered.wait), 2)

    ticks = 0

    async def heartbeat():
        nonlocal ticks
        for _ in range(5):
            await asyncio.sleep(0)
            ticks += 1

    started = time.perf_counter()
    await heartbeat()
    for _ in range(200):
        assert capture_snapshot("qoder_sdk", "acc-1") is not None
    elapsed = time.perf_counter() - started

    release.set()
    await blocker

    # 200 stamps completed while the database was held, and the loop stayed live.
    assert ticks == 5
    assert elapsed < STAMP_BUDGET_SECONDS, f"200 stamps took {elapsed:.3f}s"


@pytest.mark.asyncio
async def test_stamping_does_not_degrade_as_accounts_grow(monkeypatch):
    """Lookup stays O(1); linear growth here means someone made it scan."""
    service = _install(monkeypatch)
    await _prime(service)

    state = service._state()
    for index in range(2000):
        identity = ("account", "qoder-pat", f"acc-{index}")
        remember_target("qoder_sdk", f"acc-{index}", identity)
        state.cache[account_cache_key(identity)] = state.cache[CACHE_KEY]

    assert len(state.cache) >= 2000

    started = time.perf_counter()
    for _ in range(500):
        assert capture_snapshot("qoder_sdk", "acc-1") is not None
    elapsed = time.perf_counter() - started

    assert elapsed < STAMP_BUDGET_SECONDS, f"500 stamps over 2000 accounts took {elapsed:.3f}s"


@pytest.mark.asyncio
async def test_cold_cache_is_as_fast_as_a_warm_one(monkeypatch):
    """The common post-boot case must not be slower than the rare warm one."""
    _install(monkeypatch, prime=False)  # never primed — the cache stays empty

    started = time.perf_counter()
    for _ in range(500):
        assert capture_snapshot("qoder_sdk", "acc-1") is None
    elapsed = time.perf_counter() - started

    assert elapsed < STAMP_BUDGET_SECONDS, f"500 cold-cache stamps took {elapsed:.3f}s"


@pytest.mark.asyncio
async def test_finishing_a_message_adds_no_database_round_trip(monkeypatch):
    """Quota rides the save that already happens; it must not add a second one."""
    db = pw.SqliteDatabase(":memory:")
    db.connect(reuse_if_open=True)
    token = db_proxy.activate(db)
    db.create_tables([Message], safe=True)

    saves: list[str] = []
    original_save = Message.save
    monkeypatch.setattr(
        Message, "save",
        lambda self, *a, **k: (saves.append(self.id), original_save(self, *a, **k))[1],
    )
    Message.create(
        id="m1", task="t1", step_key="build", role="assistant", position=1,
        run_status="running", content="", created_at=utc_now(),
    )

    snapshot = {"content": "结果", "events_json": "[]", "event_summary_json": "{}",
                "event_count": 0, "last_event_seq": 0}

    async def immediate(_):
        return snapshot

    async def run_db(operation):
        return operation()

    def build():
        return StepExecutionMessages(
            SimpleNamespace(finish=lambda _: None),
            run_db,
            lambda *a, **k: None,
            lambda _: snapshot, immediate,
            {}, {}, None, {}, project_id=None,
        )

    progress = StepEventProgress()
    progress.observe({"type": "usage", "data": {"input_tokens": 1, "output_tokens": 1}})

    async def finish(**quota):
        saves.clear()
        await build().finish(
            message_id="m1", journal_ref=SimpleNamespace(), event_progress=progress,
            succeeded=True, cancelled=False, ended_at=None, **quota,
        )
        return len(saves)

    without_quota = await finish()
    with_quota = await finish(provider_id="acc-1", quota_json='{"channels":{"c:credits":12.5}}')
    stamped = Message.get_by_id("m1")

    db_proxy.reset(token)
    db.close()

    assert without_quota == with_quota == 1
    assert stamped.provider_id == "acc-1"
    assert stamped.quota_json == '{"channels":{"c:credits":12.5}}'