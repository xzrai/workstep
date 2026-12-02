"""Cached-token accounting at the custom engine acceptance boundary."""

import pytest

from engines.core.custom_validation import check_event
from engines.core.events import InternalEvent


def check_usage(data):
    check_event(InternalEvent("usage_update", data), {"usage_update"})


@pytest.mark.parametrize("data", [
    {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
    {"used": 100, "size": 200, "usage_kind": "context_window"},
    {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120,
     "cache_read_input_tokens": 60, "cache_creation_input_tokens": 30,
     "cache_input_included": True},
    {"input_tokens": 10, "output_tokens": 20, "total_tokens": 120,
     "cache_read_input_tokens": 60, "cache_creation_input_tokens": 30,
     "cache_input_included": False},
    {"input_tokens": 0, "output_tokens": 20, "total_tokens": 80,
     "cache_read_input_tokens": 60, "cache_input_included": False},
])
def test_accepts_consistent_usage(data):
    check_usage(data)


@pytest.mark.parametrize("field", [
    "input_tokens", "output_tokens", "total_tokens",
    "cache_read_input_tokens", "cache_creation_input_tokens",
])
@pytest.mark.parametrize("value", [-1, True, "10", None, float("inf"), float("nan")])
def test_rejects_invalid_token_counts(field, value):
    with pytest.raises(AssertionError, match="usage"):
        check_usage({field: value})


@pytest.mark.parametrize("patch", [
    {"cache_input_included": None},
    {"cache_input_included": "false"},
    {"cache_input_included": 0},
    {"cache_input_included": True},
    {"input_tokens": None},
    {"total_tokens": 120},
])
def test_rejects_inconsistent_cached_usage(patch):
    data = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 1120,
            "cache_read_input_tokens": 1000, "cache_input_included": False}
    data.update(patch)
    with pytest.raises(AssertionError, match="usage"):
        check_usage(data)


def test_cached_usage_requires_explicit_semantics_and_input():
    for data in (
        {"input_tokens": 100, "cache_read_input_tokens": 60},
        {"cache_creation_input_tokens": 60, "cache_input_included": False},
        {"input_tokens": 100, "cache_read_input_tokens": 60,
         "cache_creation_input_tokens": 60, "cache_input_included": True},
        {"input_tokens": 100, "cache_read_input_tokens": 60,
         "cache_input_included": False, "total_tokens": 120},
    ):
        with pytest.raises(AssertionError, match="usage"):
            check_usage(data)
