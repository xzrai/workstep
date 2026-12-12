"""Chat session models — Codex-style per-project conversations.

A project can hold multiple independent chat sessions; messages live in
their own table (``chat_messages``) instead of the task-bound ``messages``
table. Project-scoped settings (e.g. per-project quick buttons) are stored
in ``project_settings``.
"""

import peewee as pw

from models.base import BaseModel
from models.fields import UTCDateTimeField


class ChatSession(BaseModel):
    """One Codex-style chat conversation scoped to a project."""

    id = pw.TextField(primary_key=True)
    project_id = pw.TextField()
    kind = pw.TextField(default="ordinary")
    workflow_id = pw.TextField()
    title = pw.TextField(default="")
    sort_order = pw.IntegerField(default=0)
    archived = pw.BooleanField(default=False)
    archived_at = UTCDateTimeField(null=True)
    worktree_json = pw.TextField(null=True)
    engine = pw.TextField()
    model = pw.TextField(null=True)
    fast_model = pw.TextField(null=True)
    vision_model = pw.TextField(null=True)
    provider_id = pw.TextField(null=True)
    thinking_effort = pw.TextField(null=True)
    service_tier = pw.TextField(null=True)
    execution_config_revision = pw.IntegerField(default=0)
    model_source = pw.TextField(default="fixed")
    response_review_json = pw.TextField(null=True)
    engine_session_id = pw.TextField(null=True)
    session_provider = pw.TextField(null=True)
    engine_state_json = pw.TextField(null=True)
    context_reset_at = UTCDateTimeField(null=True)
    parent_session_id = pw.TextField(null=True)
    forked_from_message_id = pw.TextField(null=True)
    fork_context_mode = pw.TextField(null=True)
    fork_context_json = pw.TextField(null=True)
    fork_status = pw.TextField(default="ready")
    permission_mode = pw.TextField(null=True)
    role_binding_json = pw.TextField(null=True)
    role_checkpoint_json = pw.TextField(null=True)
    created_at = UTCDateTimeField()
    updated_at = UTCDateTimeField()

    class Meta:
        table_name = "chat_sessions"
        indexes = (
            (("project_id", "workflow_id", "updated_at"), False),
            (("project_id", "sort_order"), False),
        )


class ChatMessage(BaseModel):
    """One chat message row (user or assistant) inside a chat session."""

    id = pw.TextField(primary_key=True)
    session = pw.ForeignKeyField(ChatSession, backref="messages")
    role = pw.TextField()  # 'user' / 'assistant'
    content = pw.TextField(default="")
    context_json = pw.TextField(null=True)
    author_id = pw.TextField(null=True)
    author_username = pw.TextField(null=True)
    author_name = pw.TextField(null=True)
    author_type = pw.TextField(null=True)
    initiated_by_user_id = pw.TextField(null=True)
    initiated_by_username = pw.TextField(null=True)
    initiated_by_name = pw.TextField(null=True)
    author_device_id = pw.TextField(null=True)
    author_device_name = pw.TextField(null=True)
    identity_source = pw.TextField(null=True)
    access_source = pw.TextField(null=True)
    restart_pending = pw.BooleanField(default=False)
    response_review_json = pw.TextField(null=True)
    status = pw.TextField(null=True)
    engine = pw.TextField(null=True)
    model = pw.TextField(null=True)
    prompt = pw.TextField(null=True)
    events_json = pw.TextField(null=True)
    event_log_path = pw.TextField(null=True)
    event_summary_json = pw.TextField(null=True)
    event_count = pw.IntegerField(default=0)
    last_event_seq = pw.IntegerField(default=0)
    usage_json = pw.TextField(null=True)
    provider_id = pw.TextField(null=True)  # 收尾时解析出的供应商账号
    quota_json = pw.TextField(null=True)  # 消息结束时的额度标量快照，缓存未命中时为 NULL
    orchestration_json = pw.TextField(null=True)
    created_at = UTCDateTimeField()
    ended_at = UTCDateTimeField(null=True)

    class Meta:
        table_name = "chat_messages"
        indexes = ((("session", "created_at"), False),)


class ProjectSetting(BaseModel):
    """Project-scoped key/value settings (e.g. chat quick buttons)."""

    id = pw.TextField(primary_key=True)
    project_id = pw.TextField()
    key = pw.TextField()
    value_json = pw.TextField(default="")
    updated_at = UTCDateTimeField()

    class Meta:
        table_name = "project_settings"
        indexes = ((("project_id", "key"), True),)
