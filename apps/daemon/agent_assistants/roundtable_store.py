"""Database operations for roundtable sessions, called in the project executor."""

import json
from agent_assistants.roundtable_avatars import appearance
import re
import shutil
import os

from datetime import datetime

from peewee import fn

from agent_assistants.chat_row_persistence import DEFAULT_SESSION_TITLE, default_chat_title
from agent_assistants.roundtable_continuation import resume_source
from engines.core.events import is_commentary
from models import ChatMessage, ChatSession, RoundtableRound, RoundtableState, db_proxy
from services.business_ids import new_id
from services.config import config_store
from models.fields import utc_now

HOST = "host"
OPENING_MESSAGE = "你想讨论什么问题？"
MAX_MESSAGES = 300
MODEL_OPTIONS = ("model", "fast_model", "vision_model", "thinking_effort", "service_tier")


def contains_roundtable_session(project_id, session_ids):
    return ChatSession.select().where(
        (ChatSession.id.in_(session_ids)) & (ChatSession.project_id == project_id)
        & (ChatSession.kind == "roundtable"),
    ).exists()


def assignment_goal(topic):
    if topic.get("goal_source") == "fallback" and topic.get("initial_request"):
        return topic["initial_request"]
    return topic.get("goal") or topic.get("round_goal")


def board_goal_or_title(board, title):
    match = re.search(r"^\s*(?:总目标|目标|overall goal|goal)\s*[:：][ \t]*([^\r\n]+)", board or "", re.I | re.M)
    return match.group(1).strip() if match else title


def load(project_id, session_id, *, write=False):
    session = ChatSession.get_or_none(
        (ChatSession.id == session_id) & (ChatSession.project_id == project_id)
        & (ChatSession.kind == "roundtable"),
    )
    if session is None:
        raise ValueError("Roundtable session not found")
    if write and session.archived:
        raise ValueError("Roundtable session is archived")
    row = RoundtableState.get_by_id(session_id)
    state = json.loads(row.state_json)
    changed = False
    topic = state["topics"].get(state["topic_id"])
    if topic and not topic.get("goal_source"):
        old_goal = topic.get("goal")
        # Earlier versions copied a user request into goal when the host omitted board_goal.
        if not old_goal or ChatMessage.select().where(
            ChatMessage.session == session_id, ChatMessage.role == "user", ChatMessage.content == old_goal,
        ).exists():
            topic["goal"] = board_goal_or_title(topic.get("board"), topic["title"])
        topic["goal_source"] = "legacy"
        changed = True
    for item in state["members"].values():
        if not item.get("avatar_shape") or not item.get("avatar_color"):
            for field, value in appearance().items():
                if not item.get(field):
                    item[field] = value
            changed = True
    if changed:
        put(row, state)
    return session, row, state


def put(row, state):
    row.version += 1
    row.state_json = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
    row.save(only=[RoundtableState.version, RoundtableState.state_json])


def member(agent_id, name, role, *, engine="tau", provider_id=None, **options):
    return {
        "id": agent_id, "name": name, "role": role, "engine": engine,
        "prompt": "", "enabled": True, "provider_id": provider_id, **{key: options.get(key) for key in MODEL_OPTIONS},
        "version": 0, "generation": 0, **appearance(),
    }


def invalidate_member(member):
    member["generation"] += 1
    for field in ("_native_id", "_native_provider", "_native_calls", "_native_topic", "_native_stage",
                  "_native_profile", "_native_board", "_native_baseline", "_native_compacted", "_native_reply_protocol",
                  "_short", "_short_topic", "_active_config", "_deferred_round_id"):
        member.pop(field, None)


def member_in_use(state, agent_id):
    topic = state["topics"].get(state["topic_id"]) or {}
    work = [topic, state.get("direct_work") or {}, *state.get("side_rounds", {}).values()]
    return any(item.get("agent_id") == agent_id and not item.get("cancelled")
               for source in work for item in source.get("assignments", [])) or any(
        item.get("target_agent_id") == agent_id for item in state["drafts"]
    )


def relations(details):
    return {key: details[key] for key in ("dispatch", "references", "replacement_message_id") if key in details}


def message_metadata(context):
    keys = ("round_id", "agent_id", "target_agent_id", "target_user_name", "started_at", "assignments", "dispatch", "references", "replacement_message_id")
    return {key: context[key] for key in keys if key in context}


def process_metadata(message, *, project_id="", session_id=""):
    from agent_assistants.event_replay import _detail_agui_events
    summary = json.loads(message.event_summary_json or "{}")
    controls = summary.pop("control_events", [])
    return {
        "event_detail": {"available": bool(message.event_count)},
        "event_summary": summary,
        **({"events": _detail_agui_events(controls, project_id=project_id, session_id=session_id,
                                         message_id=message.id, engine=message.engine, channel="roundtable")} if controls else {}),
    }


def has_call_message(session_id, round_id, agent_id, started_at):
    return ChatMessage.select().where(
        (ChatMessage.session == session_id) & (ChatMessage.author_id == agent_id)
        & (fn.json_extract(ChatMessage.context_json, "$.round_id") == round_id)
        & (fn.json_extract(ChatMessage.context_json, "$.call_started_at") == started_at)
    ).exists()


def restore_legacy_recipients(session_id, messages):
    legacy = {
        message["id"]: message for message in messages
        if message["role"] == "user" and "target_agent_id" not in message
    }
    if not legacy:
        return
    turns = RoundtableRound.select(RoundtableRound.message_id, RoundtableRound.target_agent_id).where(
        RoundtableRound.session == session_id, RoundtableRound.message_id.in_(list(legacy)),
    )
    for turn in turns:
        legacy[turn.message_id]["target_agent_id"] = turn.target_agent_id


def _assignments_by_round(topics, members):
    assignments = {}
    for topic in topics:
        for item in topic.get("assignments", []):
            member = members.get(item.get("agent_id"))
            if member and item.get("round_id") and item.get("task"):
                assignments.setdefault(item["round_id"], []).append({"name": member["name"], "task": item["task"]})
    return assignments


def restore_legacy_assignments(session_id, messages, state=None):
    empty = [message for message in messages if message["role"] == "assistant"
             and message.get("agent_id") == HOST and message.get("status") == "succeeded"
             and message.get("round_id") and not message["content"] and "assignments" not in message]
    if not empty:
        return
    if state is None:
        state = json.loads(RoundtableState.get_by_id(session_id).state_json)
    assignments = _assignments_by_round(state["topics"].values(), state["members"])
    for message in empty:
        if items := assignments.get(message["round_id"]):
            message["assignments"] = items


def preserve_legacy_assignments(session_id, topic, members):
    """Keep old dispatches readable when a transaction is about to replace their board rows."""
    assignments = _assignments_by_round([topic], members) if topic else {}
    if not assignments:
        return
    messages = ChatMessage.select(ChatMessage.id, ChatMessage.context_json).where(
        ChatMessage.session == session_id, ChatMessage.role == "assistant", ChatMessage.author_id == HOST,
        ChatMessage.status == "succeeded", ChatMessage.content == "",
        fn.json_extract(ChatMessage.context_json, "$.round_id").in_(list(assignments)),
        fn.json_extract(ChatMessage.context_json, "$.assignments").is_null(),
    )
    for message in messages:
        context = json.loads(message.context_json)
        context["assignments"] = assignments[context["round_id"]]
        message.context_json = json.dumps(context, ensure_ascii=False)
        message.save(only=[ChatMessage.context_json])


def roundtable_title(session):
    if session.title:
        return session.title
    messages = (ChatMessage.select(ChatMessage.content)
                .where(ChatMessage.session == session.id, ChatMessage.role == "user")
                .order_by(ChatMessage.created_at, ChatMessage.id).tuples().iterator())
    return default_chat_title(content for (content,) in messages)


def add_message(session, role, content, *, round_id=None, actor=None, author_name=None,
                target_agent_id=None, target_user_name=None, details=None, status=None, assignments=None, created_at=None):
    now = utc_now()
    details = details or {}
    events = details.get("events") or []
    summary = {"thought_characters": 0, "commentary_characters": 0, "event_count": len(events)}
    tool_ids = set()
    for event in events:
        data = event.get("data") or {}
        if event["type"] == "agent_thought_chunk" or is_commentary(event):
            key = "thought_characters" if event["type"] == "agent_thought_chunk" else "commentary_characters"
            summary[key] += len(str((data.get("content") or {}).get("text", "")))
        if event["type"] in {"tool_call", "tool_call_update"}:
            tool_id = data.get("tool_call_id") or data.get("id")
            if tool_id:
                tool_ids.add(str(tool_id))
    summary["tool_count"] = len(tool_ids)
    # Keep actionable UI in the lightweight history projection; full tool
    # payloads remain available through the existing message events endpoint.
    summary["control_events"] = [event for event in events if event.get("type") in {
        "async_question", "a2ui", "interaction_request", "interaction_response",
        "available_commands_update", "plan", "plan_update", "plan_removed", "goal_update",
    }]
    metadata = {"round_id": round_id, "agent_id": actor["id"] if actor else None, **relations(details)}
    if assignments:
        metadata["assignments"] = assignments
    if details.get("started_at"):
        metadata["started_at"] = details["started_at"]
        metadata["call_started_at"] = details.get("call_started_at") or details["started_at"]
    if role == "user" or target_agent_id is not None:
        metadata["target_agent_id"] = target_agent_id
    if target_user_name is not None:
        metadata["target_user_name"] = target_user_name
    message = ChatMessage.create(
        id=details.get("message_id") or new_id(session.project_id), session=session.id, role=role, content=content,
        context_json=json.dumps(metadata), created_at=datetime.fromisoformat(created_at) if created_at else now, ended_at=now,
        prompt=details.get("prompt"), events_json=json.dumps(events, ensure_ascii=False) if events else None,
        event_summary_json=json.dumps(summary) if events else None,
        event_count=len(events),
        status=status or ("succeeded" if role == "assistant" else None),
        model=details.get("model") or (actor.get("model") if actor else None),
        engine=actor.get("engine", "tau") if actor else None,
        author_id=actor["id"] if actor else None,
        author_name=actor["name"] if actor else author_name,
        author_type=role,
    )
    session.updated_at = now
    fields = [ChatSession.updated_at]
    if role == "user" and not session.title and (title := roundtable_title(session)):
        session.title = title
        fields.append(ChatSession.title)
    session.save(only=fields)
    return message


def initialize(session_id):
    session = ChatSession.get_by_id(session_id)
    host = member(HOST, "主持人", "host", engine=session.engine, provider_id=session.provider_id,
                  **{key: getattr(session, key) for key in MODEL_OPTIONS})
    state = {
        "members": {HOST: host}, "topic_id": None, "topics": {},
        "clarification": None, "paused": False, "active_round_id": None, "direct_work": None, "drafts": [],
    }
    RoundtableState.create(session=session.id, state_json=json.dumps(state, ensure_ascii=False))
    add_message(session, "assistant", OPENING_MESSAGE, actor=host)


# Older rounds persisted the full Pydantic diagnostic once per failed handoff.
_LEGACY_HANDOFF_ERROR = re.compile(
    r"^(?P<member>[^\n]*? · )?\d+ validation errors? for ModelResult\n"
    r"(?:(?:follow_ups\.\d+|follow_up|assignments\.\d+)\.task\n"
    r"  String should have at most (?P<limit>\d+) characters \[type=string_too_long,[^\n]*\]\n"
    r"    For further information visit https://errors\.pydantic\.dev/[^\s]+(?:\n|$))+",
    re.MULTILINE,
)


def _public_round_error(error):
    if not error or "validation error" not in error:
        return error
    seen = set()

    def describe(match):
        message = f"{match['member'] or ''}上次交接超过当时的 {match['limit']} 字上限，可点继续重试。"
        if message in seen:
            return ""
        seen.add(message)
        return message + "\n"

    return _LEGACY_HANDOFF_ERROR.sub(describe, error).rstrip("\n")


def round_data(turn):
    return {
        "id": turn.id, "status": turn.status, "target_agent_id": turn.target_agent_id,
        "message_id": turn.message_id, "error": _public_round_error(turn.error), "topic_id": turn.topic_id,
    }


def active_round_ids(state):
    rounds = [round_id for round_id, work in state.get("side_rounds", {}).items() if work["status"] == "running"]
    return ([state["active_round_id"]] if state["active_round_id"] else []) + rounds


def draft_processing(state, draft):
    return bool(draft.get("processing") and
                draft.get("live_round_id", draft.get("pending_round_id")) in active_round_ids(state))


def finish_side_delivery(state, draft, delivered):
    round_id = draft.pop("side_delivery_round_id", None)
    if round_id is None:
        return
    state["side_rounds"].pop(round_id, None)
    RoundtableRound.update(status="succeeded" if delivered else "partial").where(
        RoundtableRound.id == round_id,
    ).execute()


def resume_round_id(session_id, state):
    if active_round_ids(state):
        return None
    if state["paused"] and not state["active_round_id"] and "direct_work" not in state:
        # Older states did not checkpoint direct work. Retry only a stopped
        # direct request whose original member has no committed reply.
        latest = (RoundtableRound.select().where(
            RoundtableRound.session == session_id, RoundtableRound.status != "queued",
        ).order_by(RoundtableRound.id.desc()).first())
        if latest and latest.target_agent_id and latest.topic_id == state["topic_id"] and latest.status in {"stopped", "interrupted"}:
            answered = ChatMessage.select().where(
                ChatMessage.session == session_id, ChatMessage.author_id == latest.target_agent_id,
                ChatMessage.status == "succeeded",
                fn.json_extract(ChatMessage.context_json, "$.round_id") == latest.id,
            ).exists()
            if not answered:
                return latest.id
    return resume_source(state) or next((
        round_id for round_id, work in state.get("side_rounds", {}).items()
        if work["status"] in {"stopped", "interrupted", "partial", "failed"}
    ), None)


def record_adjusted_reply(topic, round_id, work_key, reply):
    for item in (topic or {}).get("adjusted_assignments", []):
        if item["round_id"] == round_id and item["work_key"] == work_key:
            item["reply"] = reply
            return


def snapshot(project_id, session_id):
    session, row, state = load(project_id, session_id)
    page_size = config_store.get_message_history_page_size()
    turns = [
        round_data(turn) for turn in RoundtableRound.select()
        .where(RoundtableRound.session == session_id)
        .order_by(RoundtableRound.id.desc()).limit(MAX_MESSAGES)
    ][::-1]
    latest_by_message = {turn["message_id"]: turn for turn in turns}
    rows = list(ChatMessage.select(
        ChatMessage.id, ChatMessage.role, ChatMessage.content, ChatMessage.author_name,
        ChatMessage.created_at, ChatMessage.ended_at, ChatMessage.engine, ChatMessage.model, ChatMessage.prompt,
        ChatMessage.status, ChatMessage.context_json, ChatMessage.event_count, ChatMessage.event_summary_json,
    ).where(ChatMessage.session == session_id)
        .order_by(ChatMessage.id.desc()).limit(page_size + 1))
    has_older = len(rows) > page_size
    messages = [
        {
            "id": message.id, "role": message.role, "content": message.content,
            "author_name": message.author_name, "created_at": message.created_at.isoformat(),
            "ended_at": message.ended_at.isoformat() if message.ended_at else None,
            "engine": message.engine, "model": message.model, "prompt": message.prompt,
            "status": message.status, **process_metadata(message, project_id=project_id, session_id=session_id), **message_metadata(json.loads(message.context_json or "{}")),
        }
        for message in reversed(rows[:page_size])
    ]
    restore_legacy_assignments(session_id, messages, state)
    from .roundtable_references import restore_legacy_relations
    restore_legacy_relations(session_id, messages, state)
    for message in messages:
        if message["role"] == "user":
            turn = latest_by_message.get(message["id"], {})
            message["status"] = turn.get("status")
            message.setdefault("target_agent_id", turn.get("target_agent_id"))
    latest_message_by_member = {
        message["agent_id"]: message["id"] for message in messages
        if message["role"] == "assistant" and message.get("agent_id") in state["members"]
        and not (message["agent_id"] == HOST and not message.get("round_id") and message["content"] == OPENING_MESSAGE)
    }
    missing_members = state["members"].keys() - latest_message_by_member.keys()
    if has_older and missing_members:
        opening_message = ((ChatMessage.author_id == HOST) & (ChatMessage.content == OPENING_MESSAGE)
                           & fn.json_extract(ChatMessage.context_json, "$.round_id").is_null())
        older = (ChatMessage.select(ChatMessage.author_id, fn.MAX(ChatMessage.id))
                 .where(ChatMessage.session == session_id, ChatMessage.role == "assistant",
                        ChatMessage.author_id.in_(list(missing_members)), ~opening_message)
                 .group_by(ChatMessage.author_id).tuples())
        latest_message_by_member.update(older)
    topic = state["topics"].get(state["topic_id"])
    if topic and topic.get("adjusted_assignments"):
        topic = dict(topic)
        adjusted = topic.pop("adjusted_assignments")
        completed_replacements = {tuple(item["replacement_for"]) for item in adjusted
                                  if item.get("replacement_for") and item.get("reply") and not item.get("cancelled")}
        assignments = []
        for item in (*topic.get("assignments", []), *adjusted):
            assignment = {key: value for key, value in item.items() if key not in {"reply", "replacement_for"}}
            member = state["members"].get(item.get("agent_id"), {})
            label = item.get("work_key") or member.get("name")
            if item.get("cancelled") and (item.get("round_id"), label) in completed_replacements:
                assignment["resolved_by_reassignment"] = True
            assignments.append(assignment)
        topic["assignments"] = assignments
    return {
        "session_id": session_id, "title": roundtable_title(session) or DEFAULT_SESSION_TITLE,
        "archived": session.archived, "version": row.version, "resume_from_round_id": resume_round_id(session_id, state),
        "last_finished_round_id": state.get("last_finished_round_id"),
        "paused": state["paused"], "active_round_id": next(iter(active_round_ids(state)), None),
        "active_round_ids": active_round_ids(state),
        "members": [
            {**{key: item.get(key) for key in ("id", "name", "role", "engine", "prompt", *MODEL_OPTIONS, "provider_id",
                                               "permission_mode", "version", "avatar_shape", "avatar_color")},
             "enabled": item.get("enabled", True),
             "has_spoken": item["id"] in latest_message_by_member,
             "can_delete": item["id"] != HOST and item["id"] not in latest_message_by_member
                 and not member_in_use(state, item["id"])
                 and not any(turn["target_agent_id"] == item["id"] and turn["status"] in {"queued", "running"} for turn in turns)}
            for item in state["members"].values()
        ],
        "latest_message_by_member": latest_message_by_member,
        "topic": topic, "rounds": turns, "messages": messages,
        "history_page_size": page_size, "has_older_messages": has_older,
        "drafts": [{**{key: value for key, value in item.items()
                       if key not in {"batch_content", "batch_key", "live_group_id", "live_round_id",
                                      "side_delivery_round_id", "source"}},
                    "processing": draft_processing(state, item)} for item in state["drafts"]],
    }


class RoundtableRunning(ValueError):
    """An active round prevents a lifecycle change."""


def guard_lifecycle(row, *, archive=False):
    if row.kind != "roundtable":
        return
    record = RoundtableState.get_by_id(row.id)
    state = json.loads(record.state_json)
    if active_round_ids(state):
        raise RoundtableRunning("Roundtable session is running")
    if archive:
        state["paused"] = True
        put(record, state)


def update(project_id, session_id, operation):
    with db_proxy.atomic():
        session, row, state = load(project_id, session_id, write=True)
        result = operation(session, state)
        put(row, state)
        return result


def recover(_project):
    with db_proxy.atomic():
        for row in RoundtableState.select():
            state = json.loads(row.state_json)
            unconfirmed = [draft for draft in state["drafts"] if draft.get("live_requested")]
            for draft in unconfirmed:
                draft.pop("live_requested")
                draft.pop("processing", None)
                draft.pop("live_group_id", None)
                draft.pop("live_round_id", None)
                draft.pop("batch_content", None)
                draft["delivery_unconfirmed"] = True
                finish_side_delivery(state, draft, False)
            deferred = [member for member in state["members"].values() if member.get("_deferred_round_id")]
            for member in deferred:
                invalidate_member(member)
            if unconfirmed or deferred or active_round_ids(state) or RoundtableRound.select().where(
                (RoundtableRound.session == row.session_id) & (RoundtableRound.status == "queued")
            ).exists():
                RoundtableRound.update(status="interrupted").where(
                    (RoundtableRound.session == row.session_id) & (RoundtableRound.status == "running")
                ).execute()
                if active_round_id := state["active_round_id"]:
                    state["last_finished_round_id"] = active_round_id
                state["active_round_id"] = None
                for work in state.get("side_rounds", {}).values():
                    if work["status"] == "running":
                        work["status"] = "interrupted"
                state["paused"] = True
                put(row, state)

def native_directory(project, session_id):
    return project.workstep_dir / "roundtable-runtime" / session_id


def purge_native_directory(project, session_id):
    directory = native_directory(project, session_id)
    try:
        if os.name == "posix":
            parent = os.open(directory.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                shutil.rmtree(directory.name, dir_fd=parent)
            finally:
                os.close(parent)
        elif not directory.parent.is_symlink():
            shutil.rmtree(directory)
    except FileNotFoundError:
        pass
