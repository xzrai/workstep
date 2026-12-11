"""Persistent roundtable orchestration metadata in the project database."""

import peewee as pw

from models.base import BaseModel
from models.chat_session import ChatSession


class RoundtableState(BaseModel):
    session = pw.ForeignKeyField(ChatSession, primary_key=True, on_delete="CASCADE")
    version = pw.IntegerField(default=0)
    state_json = pw.TextField()

    class Meta:
        table_name = "roundtable_states"


class RoundtableRound(BaseModel):
    id = pw.TextField(primary_key=True)
    session = pw.ForeignKeyField(ChatSession, on_delete="CASCADE")
    key = pw.TextField()
    message_id = pw.TextField()
    target_agent_id = pw.TextField(null=True)
    topic_id = pw.TextField(null=True)
    status = pw.TextField(default="queued")
    error = pw.TextField(null=True)

    class Meta:
        table_name = "roundtable_rounds"
        indexes = (
            (("session", "key"), True),
            (("session", "status", "id"), False),
        )


class RoundtableInsertReceipt(BaseModel):
    """Keep a send idempotent after its pending draft is consumed or deleted."""

    id = pw.TextField(primary_key=True)
    session = pw.ForeignKeyField(ChatSession, on_delete="CASCADE")
    key = pw.TextField()
    target_message_id = pw.TextField()

    class Meta:
        table_name = "roundtable_insert_receipts"
        indexes = ((("session", "key"), True),)
