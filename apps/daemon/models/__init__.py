"""Data models — Peewee ORM for per-project SQLite."""

import peewee as pw
from models.base import db_proxy, BaseModel
from models.task import Task, TaskStep
from models.task_auto_retry import TaskAutoRetryRecord
from models.message import Message
from models.action_run import ActionRun
from models.pending_message_insert import PendingMessageInsert
from models.project_audit import ProjectAuditEvent
from models.schema import SchemaVersion
from models.run import StepRun, WorkflowRun
from models.review import ReviewRun
from models.workflow import Workflow
from models.workflow_hook import WorkflowHook
from models.notification_hook import NotificationHook, NotificationDelivery
from models.coordinator import (
    ActionProposal,
    CoordinatorSession,
    CoordinatorTurn,
    StepSupplement,
)
from models.gen_session import WorkflowGenSession
from models.prototype_session import PrototypeSession
from models.schedule import Schedule, ScheduleRun
from models.share import TaskShare
from models.chat_session import ChatSession, ChatMessage, ProjectSetting
from models.roundtable import RoundtableState, RoundtableRound, RoundtableInsertReceipt
from models.channel import Channel, ChannelChatMapping
from models.migrations import LATEST_SCHEMA_VERSION, migrate_database

# Complete model registry for callers that need model metadata.
ALL_MODELS = [
    SchemaVersion,
    Task,
    TaskStep,
    TaskAutoRetryRecord,
    Message,
    ActionRun,
    PendingMessageInsert,
    ProjectAuditEvent,
    WorkflowRun,
    StepRun,
    ReviewRun,
    Workflow,
    WorkflowHook,
    NotificationHook,
    NotificationDelivery,
    CoordinatorSession,
    CoordinatorTurn,
    ActionProposal,
    StepSupplement,
    WorkflowGenSession,
    PrototypeSession,
    Schedule,
    ScheduleRun,
    TaskShare,
    ChatSession,
    ChatMessage,
    RoundtableState,
    RoundtableRound,
    RoundtableInsertReceipt,
    ProjectSetting,
    Channel,
    ChannelChatMapping,
]


def init_db(db_path: str) -> pw.SqliteDatabase:
    """Initialize a project's SQLite database.

    Binds db_proxy to the given path and applies pending migrations.
    Returns the database instance.
    """
    db = pw.SqliteDatabase(db_path, pragmas={
        "journal_mode": "wal",
        "foreign_keys": 1,
    })
    db_proxy.initialize(db)
    db.connect(reuse_if_open=True)
    try:
        migrate_database(db)
    except BaseException:
        db.close()
        raise
    return db
