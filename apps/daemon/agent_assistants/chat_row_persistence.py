"""Project-local chat session and message row persistence."""

import json
import logging
import re
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from agent_assistants.base import PersistenceAdapter, repair_message_times
from agent_assistants.event_truncation import truncate_large_tool_payloads
from engines.codex.visualize import (
    CODEX_ENGINE_IDS,
    convert_event_visualize_markers,
    convert_visualize_markers,
)
from models.chat_session import ChatMessage, ChatSession
from models.fields import utc_now
from services.model_orchestration import is_chain
from services.messages import extract_usage_json

logger = logging.getLogger(__name__)
DEFAULT_SESSION_TITLE = "未命名会话"
DEFAULT_TITLE_LENGTH = 40


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _from_iso(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _load_json(raw: str | None, default):
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return default


def _preview(text: str, limit: int) -> str:
    collapsed = re.sub(r"\s+", " ", text or "").strip()
    return collapsed if len(collapsed) <= limit else f"{collapsed[:limit]}…"


def default_chat_title(user_messages: Iterable[str | None]) -> str:
    """Auto-title from the first user sentence with visible text."""
    for content in user_messages:
        # Image filenames and upload URLs are attachments, not title text.
        content = re.sub(r"!\[[^\]]*\]\((?:[^()]|\([^()]*\))*\)", " ", content or "")
        text = re.sub(r"\s+", " ", content).strip()
        if text:
            sentence = re.split(r"[。！？!?；;…]", text, maxsplit=1)[0].strip()
            return _preview(sentence or text, DEFAULT_TITLE_LENGTH)
    return ""


class ChatRowPersistence(PersistenceAdapter):
    """Persist one chat conversation as rows in chat_sessions / chat_messages."""

    def __init__(self, *, persist_prompt: bool = True):
        self._persist_prompt = persist_prompt

    # ── session / messages loading ─────────────────────────────────────

    def load(self, session) -> None:
        row = ChatSession.get_or_none(ChatSession.id == session.session_id)
        if row is None:
            return
        session.messages = self._load_messages(row, context_only=True)
        session.engine = row.engine or session.engine
        last = next((m for m in reversed(session.messages)
                     if m.get("role") == "assistant" and m.get("engine")), None)
        session.resolved_session_id = row.engine_session_id
        if is_chain(row.model_source) and last:
            session.engine = last["engine"]
        session.session_provider = row.session_provider
        session.extra['role_checkpoint'] = _load_json(row.role_checkpoint_json, None)
        session.extra['role_binding'] = _load_json(row.role_binding_json, None)
        if row.engine_state_json:
            try:
                session.engine_state = json.loads(row.engine_state_json)
            except json.JSONDecodeError:
                logger.exception("Failed to restore chat engine state")
        if (not is_chain(row.model_source) and last and last.get("orchestration")
                and last["engine"] != row.engine):
            session.resolved_session_id = session.engine_state = None
        handoff = _load_json(row.fork_context_json, None)
        if isinstance(handoff, dict) and not handoff.get("consumed"):
            session.extra["pending_handoff"] = handoff
        explicit_provider = (row.provider_id or "").strip()
        if (
            session.session_provider is None
            and session.resolved_session_id is None
            and session.engine_state is None
            and "pending_handoff" not in session.extra
            and explicit_provider
            and any(
                item.get("role") == "assistant"
                and item.get("status") in {"succeeded", "completed"}
                for item in session.messages
            )
        ):
            session.session_provider = explicit_provider
        if row.model is not None:
            session.model = row.model
        if row.fast_model is not None:
            session.fast_model = row.fast_model
        if row.vision_model is not None:
            session.vision_model = row.vision_model

    def _load_messages(self, row: ChatSession, *, limit: int | None = None, offset: int = 0, context_only: bool = False) -> list[dict]:
        messages: list[dict] = []
        rows = (
            ChatMessage.select()
            .where(ChatMessage.session == row)
            .order_by(ChatMessage.created_at, ChatMessage.id)
        )
        if context_only and row.context_reset_at:
            rows = rows.where(ChatMessage.created_at >= row.context_reset_at)
        if limit is not None:
            rows = rows.order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc()).limit(limit).offset(offset)
        for item in rows:
            message: dict = {
                "role": item.role,
                "content": convert_visualize_markers(item.content or ""),
                "context": _load_json(item.context_json, {}),
                "id": item.id,
                "created_at": _iso(item.created_at),
            }
            if item.author_name:
                message.update(
                    author_id=item.author_id,
                    author_username=item.author_username,
                    author_name=item.author_name,
                    author_type=item.author_type,
                    initiated_by_user_id=item.initiated_by_user_id,
                    initiated_by_username=item.initiated_by_username,
                    initiated_by_name=item.initiated_by_name,
                    author_device_id=item.author_device_id,
                    author_device_name=item.author_device_name,
                    identity_source=item.identity_source,
                    access_source=item.access_source,
                )
            if item.author_type=='internal' and item.role=='system':
                message['internal_event']=item.author_username
            if item.status:
                message["status"] = item.status
            if item.response_review_json:
                message["response_review"] = _load_json(item.response_review_json, None)
            if item.engine:
                message["engine"] = item.engine
            if item.model:
                message["model"] = item.model
            if item.orchestration_json:
                message["orchestration"] = _load_json(item.orchestration_json, None)
            if self._persist_prompt and item.prompt:
                message["prompt"] = item.prompt
            if item.ended_at:
                message["ended_at"] = _iso(item.ended_at)
            if row.kind == "roundtable" and item.event_count:
                from agent_assistants.roundtable_store import process_metadata

                message.update(process_metadata(item, project_id=row.project_id, session_id=row.id))
                messages.append(message)
                continue
            events = _load_json(item.events_json, [])
            if events:
                # 历史出口同样截断超大工具载荷：events_json 按全量保真落库，
                # 单条消息可达数十 MB（raw_output）。整包随 history 下发会让
                # 前端 JSON.parse + store 常驻数百 MB（多会话缓存叠加后直接
                # 压垮渲染进程）。完整内容仍可在展开时经 messageEvents 懒加载。
                if item.engine in CODEX_ENGINE_IDS:
                    events = [
                        convert_event_visualize_markers(event) for event in events
                    ]
                message["events"] = [
                    truncate_large_tool_payloads(event) for event in events
                ]
            summary = _load_json(item.event_summary_json, {})
            if item.event_log_path:
                message["event_log_path"] = item.event_log_path
                message["event_summary"] = summary
                message["event_detail"] = {
                    "available": True,
                    "loaded": False,
                    "event_count": item.event_count or 0,
                    "last_event_seq": item.last_event_seq or 0,
                    **summary,
                }
            message = repair_message_times(message)
            messages.append(message)
        return list(reversed(messages)) if limit is not None else messages

    # ── save ───────────────────────────────────────────────────────────

    def save(self, session) -> None:
        now = utc_now()
        row = ChatSession.get_or_none(ChatSession.id == session.session_id)
        title = (row.title if row else "") or default_chat_title(
            item.get("content") for item in session.messages if item.get("role") == "user"
        )
        if row is None:
            row = ChatSession.create(
                id=session.session_id,
                project_id=session.project_id,
                workflow_id=session.scope_key or "",
                title=title,
                engine=session.engine,
                model=session.model,
                fast_model=session.fast_model,
                vision_model=session.vision_model,
                engine_session_id=session.resolved_session_id,
                session_provider=session.session_provider,
                engine_state_json=self._dump_state(session.engine_state),
                created_at=now,
                updated_at=now,
            )
        else:
            row.title = title
            row.engine_session_id = session.resolved_session_id
            row.session_provider = session.session_provider
            row.engine_state_json = self._dump_state(session.engine_state)
            if 'role_checkpoint' in session.extra:
                row.role_checkpoint_json = self._dump_state(session.extra['role_checkpoint'])
            pending_handoff = session.extra.get("pending_handoff")
            if isinstance(pending_handoff, dict):
                if pending_handoff.get("mode") == "none":
                    # Commit a durable boundary only when the new user turn is
                    # saved. Selecting and undoing an unsent handoff changes no history.
                    latest_user = next((item for item in reversed(session.messages)
                                        if item.get("role") == "user"), None)
                    if latest_user is not None:
                        boundary = (_from_iso(pending_handoff.get("context_boundary"))
                                    or _from_iso(latest_user.get("created_at")))
                        if boundary is not None:
                            pending_handoff["context_boundary"] = boundary.isoformat()
                            row.context_reset_at = boundary
                            session.messages = [item for item in session.messages
                                                if (_from_iso(item.get("created_at")) or boundary) >= boundary]
                last = session.messages[-1] if session.messages else {}
                if last.get("role") == "assistant" and last.get("status") == "succeeded":
                    pending_handoff = {**pending_handoff, "consumed": True}
                    session.extra.pop("pending_handoff", None)
                row.fork_context_json = json.dumps(pending_handoff, ensure_ascii=False)
            row.updated_at = now
            row.save()
        completed_replies=[]
        for item in session.messages:
            message_id = str(item.get("id") or "")
            if not message_id:
                continue
            created_at = _from_iso(item.get("created_at")) or now
            ended_at = _from_iso(item.get("ended_at"))
            events = [e for e in (item.get("events") or []) if isinstance(e, dict)]
            values = {
                "session": row,
                "role": item.get("role", "assistant"),
                "content": item.get("content", ""),
                "context_json": json.dumps(item['context'], ensure_ascii=False) if item.get('context') else None,
                "response_review_json": self._dump_state(item.get("response_review")),
                "author_id": item.get("author_id"),
                "author_username": item.get("author_username"),
                "author_name": item.get("author_name"),
                "author_type": item.get("author_type"),
                "initiated_by_user_id": item.get("initiated_by_user_id"),
                "initiated_by_username": item.get("initiated_by_username"),
                "initiated_by_name": item.get("initiated_by_name"),
                "author_device_id": item.get("author_device_id"),
                "author_device_name": item.get("author_device_name"),
                "identity_source": item.get("identity_source"),
                "access_source": item.get("access_source"),
                "status": item.get("status") or (
                    "succeeded" if item.get("role") == "assistant" else None
                ),
                "engine": item.get("engine"),
                "model": item.get("model"),
                **({"prompt": item.get("prompt")} if self._persist_prompt and item.get("prompt") else {}),
                "events_json": json.dumps(events, ensure_ascii=False) if events else None,
                "event_log_path": item.get("event_log_path"),
                "event_summary_json": (
                    json.dumps(item.get("event_summary"), ensure_ascii=False)
                    if item.get("event_summary") else None
                ),
                "event_count": int((item.get("event_summary") or {}).get("event_count") or 0),
                "last_event_seq": int((item.get("event_summary") or {}).get("last_event_seq") or 0),
                "usage_json": extract_usage_json(events),
                # Stamped by the turn runner before the final persist; absent when
                # the quota cache was cold, in which case both stay NULL.
                "provider_id": item.get("provider_id"),
                "quota_json": item.get("quota_json"),
                "orchestration_json": (
                    json.dumps(item.get("orchestration"), ensure_ascii=False)
                    if item.get("orchestration") else None
                ),
                "created_at": created_at,
                "ended_at": ended_at,
            }
            from services.memory_secrets import redact
            values = redact(values)
            existing = ChatMessage.get_or_none(ChatMessage.id == message_id)
            if existing is None:
                ChatMessage.create(id=message_id, **values)
            else:
                ChatMessage.update(**values).where(ChatMessage.id == message_id).execute()
            if (values['role']=='assistant' and values['status'] in ('completed','succeeded')
                    and (existing is None or existing.status not in ('completed','succeeded') or existing.content!=values['content'])):
                completed_replies.append(message_id)
        if completed_replies and session.extra.get('digital_person_memory_scope'):
            from services.digital_person import get_profile
            if get_profile().enabled:
                from services.digital_person_memory import capture_message, scope_for_session
                scope=scope_for_session(session.session_id)
                for message_id in completed_replies:
                    capture_message(ChatMessage.get_by_id(message_id),scope)

    @staticmethod
    def _dump_state(state: Any) -> str | None:
        if state is None:
            return None
        try:
            return json.dumps(state, ensure_ascii=False)
        except Exception:
            logger.exception("Failed to serialize chat engine state")
            return None

    # ── history / delete ───────────────────────────────────────────────

    def load_history(
        self,
        project_id: str,
        scope_key: str,
    ) -> tuple[
        str, str | None, str | None, str | None, str | None, list[dict]
    ] | None:
        row = ChatSession.get_or_none(ChatSession.id == scope_key)
        if row is None:
            return None
        return (
            row.engine,
            row.model,
            row.fast_model,
            row.vision_model,
            row.engine_session_id,
            self._load_messages(row),
        )

    def delete(self, project_id: str, scope_key: str) -> bool:
        row = ChatSession.get_or_none(ChatSession.id == scope_key)
        if row is None:
            return False
        from models.base import db_proxy
        from services.session_schedule_runtime import clear_session_schedules
        with db_proxy.atomic():
            clear_session_schedules(scope_key)
            ChatMessage.delete().where(ChatMessage.session == row).execute()
            row.delete_instance()
        from services.digital_person_memory_index import delete_session
        delete_session(project_id, scope_key)
        return True
