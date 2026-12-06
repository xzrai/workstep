"""Strict, engine-independent oracles for synthetic workflow acceptance data."""

import json
import re


def check_receipt(text: str, expected: dict[str, str]) -> None:
    envelope = re.fullmatch(r"<json>\r?\n(.+)\r?\n</json>", text.strip(), re.DOTALL)
    assert envelope, "receipt must contain exactly one <json> envelope"
    actual = json.loads(envelope[1])
    assert isinstance(actual, dict), "receipt must be a JSON object"
    for key, value in expected.items():
        assert actual.get(key) == value, f"{key} context missing or stale"
    assert actual.keys() == expected.keys(), "receipt contains unexpected context keys"


def check_user_delivery(rows: list[dict], events: list[dict], content: str, reply_id: str) -> None:
    users = [row for row in rows if row.get("role") == "user" and row.get("content") == content]
    assert len(users) == 1, "user history missing or duplicated"
    reply = next(row for row in rows if row["id"] == reply_id)
    assert users[0]["sequence"] < reply["sequence"], "user history order is incorrect"
    message_id = users[0]["id"]
    live = [event for event in events if event.get("messageId") == message_id
            and event.get("role") == "user"]
    body = "".join(str(event.get("content") or event.get("delta") or "") for event in live)
    assert content in body, "user live stream is missing its original text"


def check_session_transition(before: dict, after: dict, *, engine: str, provider: str, fresh: bool) -> None:
    for key, label in (("session_id", "execution"), ("review_session_id", "review")):
        assert after.get(key), f"{label} session missing"
        if before.get(key):
            assert (before[key] != after[key]) == fresh, f"{label} session was incorrectly reused or reset"
    assert after.get("session_provider") == provider, "execution provider binding is stale"
    assert after.get("review_session_engine") == engine, "review engine binding is stale"
    assert after.get("review_session_provider") == provider, "review provider binding is stale"


def is_tool_incompatible_error(error: str) -> bool:
    return bool(re.search(
        r"no endpoints found that support tool use"
        r"|(?:tools?|function calling).{0,80}(?:not supported|unsupported)"
        r"|(?:does not support|not support|unsupported).{0,80}(?:tools?|function calling)",
        error,
        re.IGNORECASE,
    ))
