"""Quota stamping: warm-cache reads only, never an upstream query, never a block."""
import asyncio

import pytest

from services.engine_quota import UnifiedQuotaService, account_cache_key
from services.quota_stamp import (
    capture_snapshot,
    compact_payload,
    decode,
    encode,
    forget_targets,
    remember_target,
    usage_channels,
)


def _snapshot(engine_id="qoder_sdk", provider_id="acc-1", **quota):
    return {
        "engines": [{
            "engine_id": engine_id, "provider_id": provider_id, "status": "ok",
            "quota": {"collected_at": 1000, **quota},
        }],
        "cached": True, "collected_at": 1000, "expires_at": 1300,
    }


def _collector(entries):
    async def collect():
        return entries

    return collect


def _install(monkeypatch, snapshot):
    """Point the stamp at a fake cache holding one account."""
    service = UnifiedQuotaService(clock=lambda: 1000.0, wall_clock=lambda: 1000.0)
    identity = ("account", "qoder-pat", "acc-1")
    remember_target("qoder_sdk", "acc-1", identity)
    monkeypatch.setattr("services.quota_stamp.unified_quota_service", service)
    return service, identity


@pytest.fixture(autouse=True)
def _clean_targets():
    yield
    forget_targets()


@pytest.mark.asyncio
async def test_cold_cache_stamps_nothing(monkeypatch):
    """A cold cache is the common case right after boot: write nothing, call nothing."""
    _install(monkeypatch, None)
    assert capture_snapshot("qoder_sdk", "acc-1") is None


@pytest.mark.asyncio
async def test_unknown_account_stamps_nothing(monkeypatch):
    """Accounts the collector never resolved must not be invented on demand."""
    service, _ = _install(monkeypatch, _snapshot())
    service._state().cache[account_cache_key(("account", "qoder-pat", "acc-1"))] = None
    assert capture_snapshot("qoder_sdk", "other-account") is None


@pytest.mark.asyncio
async def test_warm_cache_is_read_without_collecting(monkeypatch):
    service, identity = _install(monkeypatch, None)

    entry = await service.get(account_cache_key(identity), _collector([
        {"engine_id": "qoder_sdk", "provider_id": "acc-1", "status": "ok",
         "quota": {"collected_at": 1000, "credits": {"balance": "150.5", "unit": "credits"}}},
    ]))
    assert entry["cached"] is False

    payload = capture_snapshot("qoder_sdk", "acc-1")
    assert payload == {"channels": {"c:credits": 150.5}}


@pytest.mark.asyncio
async def test_invalidated_account_never_keeps_serving(monkeypatch):
    """A signed-out account must not keep stamping its old balance onto new messages."""
    service, identity = _install(monkeypatch, None)
    await service.get(account_cache_key(identity), _collector([
        {"engine_id": "qoder_sdk", "provider_id": "acc-1", "status": "ok",
         "quota": {"collected_at": 1000, "credits": {"balance": "10", "unit": "credits"}}},
    ]))
    assert capture_snapshot("qoder_sdk", "acc-1") is not None

    service.invalidate_account("acc-1")
    assert capture_snapshot("qoder_sdk", "acc-1") is None


@pytest.mark.asyncio
async def test_expired_entry_is_not_served(monkeypatch):
    service, identity = _install(monkeypatch, None)
    clock = [1000.0]
    service._clock = lambda: clock[0]
    await service.get(account_cache_key(identity), _collector([
        {"engine_id": "qoder_sdk", "provider_id": "acc-1", "status": "ok",
         "quota": {"collected_at": 1000, "credits": {"balance": "10", "unit": "credits"}}},
    ]))
    clock[0] += 301
    assert capture_snapshot("qoder_sdk", "acc-1") is None


def test_failed_status_is_not_stamped():
    """An 'unavailable' read carries no numbers; stamping it would fabricate a zero."""
    assert compact_payload({"primary": None, "credits": None, "individual_limit": None}) is None


def test_channel_keys_keep_window_reset_apart():
    first = usage_channels({"primary": {"remaining_percent": 80, "kind": "five-hour", "resets_at": 1000}})
    reset = usage_channels({"primary": {"remaining_percent": 95, "kind": "five-hour", "resets_at": 4600}})
    assert first == {"w::five-hour:1000": 80.0}
    assert reset == {"w::five-hour:4600": 95.0}


def test_all_three_units_are_kept_separate():
    channels = usage_channels({
        "primary": {"remaining_percent": 70, "kind": "weekly", "resets_at": 2000},
        "credits": {"balance": "12.75", "unit": "credits"},
        "individual_limit": {"used": "30", "limit": "100"},
    })
    assert channels == {"w::weekly:2000": 70.0, "c:credits": 12.75, "i:100": 70.0}


def test_string_amounts_are_parsed_and_garbage_is_dropped():
    channels = usage_channels({"credits": {"balance": "not-a-number"}})
    assert channels == {}
    assert usage_channels({"credits": {"balance": "1e3", "unit": None}}) == {"c:": 1000.0}


def test_unlimited_credits_have_no_balance():
    assert usage_channels({"credits": {"unlimited": True}}) == {}


def test_encode_decode_roundtrip_and_empty():
    payload = {"channels": {"c:credits": 12.5}}
    assert decode(encode(payload)) == {"c:credits": 12.5}
    assert encode(None) is None
    assert encode({}) is None
    assert decode(None) is None
    assert decode("{not json") is None

def test_no_running_event_loop_stamps_nothing(monkeypatch):
    """The cache binds to a loop; a sync caller must get None, not an exception."""
    service = UnifiedQuotaService(clock=lambda: 1000.0, wall_clock=lambda: 1000.0)
    monkeypatch.setattr("services.quota_stamp.unified_quota_service", service)
    remember_target("qoder_sdk", "acc-1", ("account", "qoder-pat", "acc-1"))

    # Deliberately called from a plain sync context, outside any loop.
    assert capture_snapshot("qoder_sdk", "acc-1") is None
