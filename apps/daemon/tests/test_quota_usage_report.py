"""End-to-end coverage for the parts the pure-math tests cannot reach: the SQL,
the session-provider fallback, and the HTTP surface."""
import contextlib
from datetime import timedelta

import peewee as pw
import pytest

from models import ChatMessage, ChatSession, Message
from models.base import db_proxy
from models.fields import utc_now
from services.quota_usage import QuotaUsageModule


class _Project:
    def __init__(self, identifier="p1"):
        self.id = identifier


class _Manager:
    """Only the two hooks ``QuotaUsageModule`` reaches for; the DB is already bound."""

    def __init__(self):
        self._projects = [_Project()]

    def iter_projects(self):
        return iter(self._projects)

    @staticmethod
    def activate_project_by_id(_project_id):
        return contextlib.nullcontext()


def _same_day_base():
    """Anchor to that date at noon UTC.

    Minute offsets off a raw ``utc_now()`` straddle midnight whenever the suite
    happens to run near 00:00, splitting one account's samples across two days.
    """
    now = utc_now()
    return now.replace(hour=12, minute=0, second=0, microsecond=0)


@pytest.fixture
def seeded(monkeypatch):
    """A real SQLite with both message tables stamped the way the hooks write."""
    db = pw.SqliteDatabase(":memory:")
    db.connect(reuse_if_open=True)
    token = db_proxy.activate(db)
    db.create_tables([Message, ChatMessage, ChatSession], safe=True)

    now = _same_day_base()
    ChatSession.create(id="s1", project_id="p1", workflow_id="", engine="codebuddy",
                       provider_id="acc-session", created_at=now, updated_at=now)

    def stamp(table, identifier, provider_id, engine, balance, minutes):
        created = now - timedelta(minutes=minutes)
        payload = f'{{"channels":{{"c:credits":{balance}}}}}'
        if table is Message:
            Message.create(id=identifier, task="t1", step_key="b", role="assistant",
                           position=int(minutes) + 1, run_status="succeeded",
                           provider_id=provider_id, engine=engine,
                           quota_json=payload, created_at=created)
        else:
            ChatMessage.create(id=identifier, session="s1", role="assistant",
                               status="succeeded", provider_id=provider_id, engine=engine,
                               quota_json=payload, created_at=created)

    yield now, stamp

    db_proxy.reset(token)
    db.close()


def _report(**kwargs):
    return QuotaUsageModule(_Manager()).report(**kwargs)


def test_report_folds_stamped_messages_into_provider_days(seeded):
    now, stamp = seeded
    stamp(Message, "m1", "acc-1", "codebuddy", 150.0, 120)
    stamp(Message, "m2", "acc-1", "codebuddy", 137.5, 60)

    report = _report(range_key="30d", timezone="UTC", now=now)

    assert report["sample_count"] == 2
    rows = [row for day in report["days"] for row in day["providers"]]
    assert [row["credits_used"] for row in rows] == [12.5]
    assert rows[0]["credit_unit"] == "credits"


def test_report_separates_task_and_chat_providers(seeded):
    now, stamp = seeded
    stamp(Message, "m1", "acc-1", "codebuddy", 100.0, 120)
    stamp(Message, "m2", "acc-1", "codebuddy", 90.0, 60)
    stamp(ChatMessage, "c1", None, "codebuddy", 50.0, 120)
    stamp(ChatMessage, "c2", None, "codebuddy", 40.0, 60)

    report = _report(range_key="30d", timezone="UTC", now=now)
    providers = {row["provider_id"] for day in report["days"] for row in day["providers"]}

    # The chat rows carry no provider of their own and must fall back to the session.
    assert providers == {"acc-1", "acc-session"}


def test_report_prefers_the_message_provider_over_the_session(seeded):
    now, stamp = seeded
    stamp(ChatMessage, "c1", "acc-own", "codebuddy", 50.0, 120)
    stamp(ChatMessage, "c2", "acc-own", "codebuddy", 40.0, 60)

    report = _report(range_key="30d", timezone="UTC", now=now)
    providers = {row["provider_id"] for day in report["days"] for row in day["providers"]}
    assert providers == {"acc-own"}


def test_unstamped_messages_are_ignored(seeded):
    now, _ = seeded
    Message.create(id="plain", task="t1", step_key="b", role="assistant", position=9,
                   run_status="succeeded", provider_id="acc-1", engine="codebuddy",
                   quota_json=None, created_at=now)
    assert _report(range_key="30d", timezone="UTC", now=now)["days"] == []


def test_custom_range_honours_explicit_bounds(seeded):
    """The dashboard's `custom` range is only valid with start and end."""
    now, stamp = seeded
    stamp(Message, "m1", "acc-1", "codebuddy", 150.0, 120)
    stamp(Message, "m2", "acc-1", "codebuddy", 137.5, 60)

    start = now - timedelta(minutes=90)
    end = now - timedelta(minutes=30)
    report = _report(range_key="custom", timezone="UTC", now=now, start=start, end=end)
    assert report["sample_count"] == 1

    with pytest.raises(ValueError):
        _report(range_key="custom", timezone="UTC", now=now)


def test_unknown_timezone_is_rejected(seeded):
    with pytest.raises(ValueError):
        _report(range_key="30d", timezone="Not/AZone")