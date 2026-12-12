"""Per-day per-provider consumption: delta attribution, unit separation, reset handling."""
from datetime import datetime, timezone

from services.quota_usage import _accumulate, _consumed, _fold, _new_row
from services.statistics import Period
from zoneinfo import ZoneInfo


def _period():
    start = datetime(2026, 12, 1, tzinfo=timezone.utc)
    end = datetime(2026, 12, 31, tzinfo=timezone.utc)
    return Period(start, end, ZoneInfo("UTC"), "day", "30d")


def _sample(day, provider, engine, channels):
    stamp = datetime(2026, 12, int(day), 12, 0, tzinfo=timezone.utc)
    return (stamp, provider, engine, channels)


def _buckets(period):
    from services.statistics import _bucket_keys
    from collections import defaultdict

    return {key: defaultdict(_new_row) for key in _bucket_keys(period)}


def test_credits_drop_is_attributed_to_the_later_day():
    period = _period()
    buckets = _buckets(period)
    samples = [
        _sample("01", "acc-1", "codebuddy", {"c:credits": 150.0}),
        _sample("02", "acc-1", "codebuddy", {"c:credits": 137.5}),
        _sample("05", "acc-1", "codebuddy", {"c:credits": 100.0}),
    ]
    assert _fold({}, samples, period, buckets) == 3
    assert buckets["2026-12-02"][("acc-1", "codebuddy")]["credits_used"] == 12.5
    assert buckets["2026-12-05"][("acc-1", "codebuddy")]["credits_used"] == 37.5
    assert buckets["2026-12-01"][("acc-1", "codebuddy")]["credits_used"] == 0.0


def test_first_sample_of_a_provider_without_an_anchor_counts_nothing():
    """Without a predecessor there is no baseline, so no consumption may be invented."""
    period = _period()
    buckets = _buckets(period)
    _fold({}, [_sample("03", "acc-9", "codebuddy", {"c:credits": 50.0})], period, buckets)
    assert buckets["2026-12-03"][("acc-9", "codebuddy")]["sample_count"] == 1
    assert buckets["2026-12-03"][("acc-9", "codebuddy")]["credits_used"] == 0.0


def test_preperiod_anchor_makes_the_first_inperiod_delta_real():
    period = _period()
    buckets = _buckets(period)
    anchors = {("acc-1", "codebuddy"): {"c:credits": 200.0}}
    _fold(anchors, [_sample("01", "acc-1", "codebuddy", {"c:credits": 180.0})], period, buckets)
    assert buckets["2026-12-01"][("acc-1", "codebuddy")]["credits_used"] == 20.0


def test_a_refill_reanchors_instead_of_going_negative():
    assert _consumed({"c:credits": 10.0}, "c:credits", 90.0) == 0.0
    assert _consumed(None, "c:credits", 90.0) == 0.0
    assert _consumed({"c:credits": 90.0}, "c:credits", 90.0) == 0.0


def test_new_window_channel_has_no_baseline_so_it_does_not_double_count():
    assert _consumed({"w::five-hour:1000": 20.0}, "w::five-hour:4600", 95.0) == 0.0


def test_units_are_never_summed_together():
    row = _new_row()
    _accumulate(row, "w::weekly:1000", 25.0)
    _accumulate(row, "c:credits", 7.5)
    _accumulate(row, "i:100", 42.0)
    assert (row["percent_points_used"], row["credits_used"], row["amount_used"]) == (25.0, 7.5, 42.0)
    assert row["credit_unit"] == "credits" and row["amount_unit"] == "100"


def test_accounts_are_tracked_separately():
    period = _period()
    buckets = _buckets(period)
    samples = [
        _sample("01", "acc-1", "codebuddy", {"c:credits": 100.0}),
        _sample("01", "acc-2", "codebuddy", {"c:credits": 100.0}),
        _sample("02", "acc-1", "codebuddy", {"c:credits": 90.0}),
        _sample("02", "acc-2", "codebuddy", {"c:credits": 80.0}),
    ]
    _fold({}, samples, period, buckets)
    day = buckets["2026-12-02"]
    assert day[("acc-1", "codebuddy")]["credits_used"] == 10.0
    assert day[("acc-2", "codebuddy")]["credits_used"] == 20.0


def test_samples_outside_the_reported_days_are_dropped():
    period = _period()
    buckets = _buckets(period)
    out_of_range = (datetime(2027, 1, 1, tzinfo=timezone.utc), "acc-1", "codebuddy", {"c:credits": 1.0})
    assert _fold({}, [out_of_range], period, buckets) == 1
    assert all("acc-1" not in bucket for bucket in buckets.values())