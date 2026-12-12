"""Chat-side stamping: the message dict is tagged, then persisted as a row.

Two halves have to agree — ``Assistant._stamp_quota`` writes ``quota_json`` onto
the in-memory message, and ``ChatRowPersistence.save`` has to carry it into the
column. Either half breaking silently yields NULL forever.
"""
import peewee as pw
import pytest

from agent_assistants.chat_row_persistence import ChatRowPersistence
from models import ChatMessage, ChatSession
from models.base import db_proxy
from models.fields import utc_now
from services import quota_stamp

QUOTA = '{"channels":{"c:credits":12.5}}'


class _Session:
    session_id = "s1"
    project_id = "p1"
    scope = "ephemeral"
    scope_key = None
    cwd = ""
    engine = "codebuddy"
    model = None
    fast_model = None
    vision_model = None
    resolved_session_id = None
    session_provider = None
    engine_state = {}
    extra = {}
    steps = None


@pytest.fixture
def chat_db():
    db = pw.SqliteDatabase(":memory:")
    db.connect(reuse_if_open=True)
    token = db_proxy.activate(db)
    db.create_tables([ChatMessage, ChatSession], safe=True)
    now = utc_now()
    ChatSession.create(id="s1", project_id="p1", workflow_id="", engine="codebuddy",
                       created_at=now, updated_at=now)
    yield db
    db_proxy.reset(token)
    db.close()


def _message(**overrides):
    now = utc_now().isoformat()
    return {"id": "cm1", "role": "assistant", "content": "你好", "status": "succeeded",
            "engine": "codebuddy", "model": None, "events": [], "created_at": now,
            "ended_at": now, **overrides}


def test_save_carries_a_stamped_message_into_the_column(chat_db):
    session = _Session()
    session.messages = [_message(quota_json=QUOTA, provider_id="acc-1")]

    ChatRowPersistence().save(session)

    row = ChatMessage.get_by_id("cm1")
    assert row.quota_json == QUOTA
    assert row.provider_id == "acc-1"


def test_save_leaves_an_unstamped_message_null(chat_db):
    """A cold cache must not fabricate a zero — the column stays empty."""
    session = _Session()
    session.messages = [_message()]

    ChatRowPersistence().save(session)

    row = ChatMessage.get_by_id("cm1")
    assert row.quota_json is None
    assert row.provider_id is None


def test_redaction_does_not_strip_the_quota_payload(chat_db):
    """save() runs every row through memory_secrets.redact; the payload must survive."""
    session = _Session()
    session.messages = [_message(quota_json=QUOTA, provider_id="acc-1")]

    ChatRowPersistence().save(session)

    assert ChatMessage.get_by_id("cm1").quota_json == QUOTA


def test_stamp_reads_the_cache_and_tags_the_message(monkeypatch):
    """_stamp_quota must stay a lookup: no await, no collection, no engine build."""
    import asyncio
    import inspect

    from agent_assistants.base import AssistantRuntime

    assert not inspect.iscoroutinefunction(AssistantRuntime._stamp_quota)

    calls = []

    class _Fake:
        def peek(self, key):
            calls.append(key)
            return {"engines": [{
                "engine_id": "codebuddy", "provider_id": "acc-1", "status": "ok",
                "quota": {"credits": {"balance": "12.5", "unit": "credits"}},
            }]}

    original = quota_stamp.unified_quota_service
    quota_stamp.unified_quota_service = _Fake()
    quota_stamp.remember_target("codebuddy", "acc-1", ("account", "codebuddy-workbuddy", "acc-1"))
    try:
        class _Config:
            name = "chat"

        runtime = AssistantRuntime.__new__(AssistantRuntime)
        runtime._config = _Config()
        runtime._turn_states = {"t1": {"provider_snapshot": ("acc-1", None)}}
        session = _Session()
        message = _message()

        runtime._stamp_quota(session, message, "t1")

        assert message["quota_json"] == QUOTA
        assert message["provider_id"] == "acc-1"
        assert calls == [("host", "", "", "account", "codebuddy-workbuddy", "acc-1")]
        assert not asyncio.iscoroutine(message["quota_json"])
    finally:
        quota_stamp.unified_quota_service = original
        quota_stamp.forget_targets()


def test_cold_cache_tags_nothing(monkeypatch):
    from agent_assistants.base import AssistantRuntime

    class _Config:
        name = "chat"

    runtime = AssistantRuntime.__new__(AssistantRuntime)
    runtime._config = _Config()
    runtime._turn_states = {"t1": {"provider_snapshot": ("acc-unknown", None)}}
    message = _message()

    runtime._stamp_quota(_Session(), message, "t1")

    assert "quota_json" not in message
    assert "provider_id" not in message