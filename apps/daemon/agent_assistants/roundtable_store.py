"""Database operations for roundtable sessions, called in the project executor."""

import json
import shutil
import os

from peewee import fn

from models import ChatMessage, ChatSession, RoundtableRound, RoundtableState, db_proxy
from services.business_ids import new_id
from models.fields import utc_now

HOST = "host"
OPENING_MESSAGE = "你想讨论什么问题？"
MAX_MESSAGES = 300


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
    return session, row, json.loads(row.state_json)


def put(row, state):
    row.version += 1
    row.state_json = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
    row.save(only=[RoundtableState.version, RoundtableState.state_json])


def member(agent_id, name, role, *, model=None, provider_id=None):
    return {
        "id": agent_id, "name": name, "role": role, "engine": "tau",
        "prompt": "", "model": model, "provider_id": provider_id,
        "version": 0, "generation": 0,
    }


def message_metadata(context):
    keys = ("round_id", "agent_id", "target_agent_id", "target_user_name")
    return {key: context[key] for key in keys if key in context}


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


def add_message(session, role, content, *, round_id=None, actor=None, author_name=None,
                target_agent_id=None, target_user_name=None):
    now = utc_now()
    metadata = {"round_id": round_id, "agent_id": actor["id"] if actor else None}
    if role == "user" or target_agent_id is not None:
        metadata["target_agent_id"] = target_agent_id
    if target_user_name is not None:
        metadata["target_user_name"] = target_user_name
    message = ChatMessage.create(
        id=new_id(session.project_id), session=session.id, role=role, content=content,
        context_json=json.dumps(metadata), created_at=now, ended_at=now,
        status="succeeded" if role == "assistant" else None,
        model=actor.get("model") if actor else None, engine="tau" if actor else None,
        author_id=actor["id"] if actor else None,
        author_name=actor["name"] if actor else author_name,
        author_type=role,
    )
    session.updated_at = now
    session.save(only=[ChatSession.updated_at])
    return message


def initialize(session_id):
    session = ChatSession.get_by_id(session_id)
    host = member(HOST, "主持人", "host", model=session.model, provider_id=session.provider_id)
    state = {
        "members": {HOST: host}, "topic_id": None, "topics": {},
        "clarification": None, "paused": False, "active_round_id": None, "drafts": [],
    }
    RoundtableState.create(session=session.id, state_json=json.dumps(state, ensure_ascii=False))
    add_message(session, "assistant", OPENING_MESSAGE, actor=host)


def round_data(turn):
    return {
        "id": turn.id, "status": turn.status, "target_agent_id": turn.target_agent_id,
        "message_id": turn.message_id, "error": turn.error, "topic_id": turn.topic_id,
    }


def snapshot(project_id, session_id):
    session, row, state = load(project_id, session_id)
    turns = [
        round_data(turn) for turn in RoundtableRound.select()
        .where(RoundtableRound.session == session_id)
        .order_by(RoundtableRound.id.desc()).limit(MAX_MESSAGES)
    ][::-1]
    turns_by_id = {turn["id"]: turn for turn in turns}
    messages = [
        {
            "id": message.id, "role": message.role, "content": message.content,
            "author_name": message.author_name, "created_at": message.created_at.isoformat(),
            "status": message.status, **message_metadata(json.loads(message.context_json or "{}")),
        }
        for message in ChatMessage.select().where(ChatMessage.session == session_id)
        .order_by(ChatMessage.id.desc()).limit(MAX_MESSAGES)
    ][::-1]
    for message in messages:
        if message["role"] == "user":
            turn = turns_by_id.get(message.get("round_id"), {})
            message["status"] = turn.get("status")
            message.setdefault("target_agent_id", turn.get("target_agent_id"))
    latest_message_by_member = {
        message["agent_id"]: message["id"] for message in messages
        if message["role"] == "assistant" and message.get("agent_id") in state["members"]
        and not (message["agent_id"] == HOST and not message.get("round_id") and message["content"] == OPENING_MESSAGE)
    }
    missing_members = state["members"].keys() - latest_message_by_member.keys()
    if len(messages) == MAX_MESSAGES and missing_members:
        opening_message = ((ChatMessage.author_id == HOST) & (ChatMessage.content == OPENING_MESSAGE)
                           & fn.json_extract(ChatMessage.context_json, "$.round_id").is_null())
        older = (ChatMessage.select(ChatMessage.author_id, fn.MAX(ChatMessage.id))
                 .where(ChatMessage.session == session_id, ChatMessage.role == "assistant",
                        ChatMessage.author_id.in_(list(missing_members)), ~opening_message)
                 .group_by(ChatMessage.author_id).tuples())
        latest_message_by_member.update(older)
    topic = state["topics"].get(state["topic_id"])
    return {
        "session_id": session_id, "title": session.title or "圆桌会话",
        "archived": session.archived, "version": row.version,
        "paused": state["paused"], "active_round_id": state["active_round_id"],
        "members": [
            {key: item.get(key) for key in ("id", "name", "role", "engine", "prompt", "model", "provider_id", "version")}
            for item in state["members"].values()
        ],
        "latest_message_by_member": latest_message_by_member,
        "topic": topic, "rounds": turns, "messages": messages, "drafts": state["drafts"],
    }


def guard_lifecycle(row, *, archive=False):
    if row.kind != "roundtable":
        return
    record = RoundtableState.get_by_id(row.id)
    state = json.loads(record.state_json)
    if state["active_round_id"]:
        raise ValueError("Roundtable session is running")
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
            if state["active_round_id"] or RoundtableRound.select().where(
                (RoundtableRound.session == row.session_id) & (RoundtableRound.status == "queued")
            ).exists():
                RoundtableRound.update(status="interrupted").where(
                    (RoundtableRound.session == row.session_id) & (RoundtableRound.status == "running")
                ).execute()
                state["active_round_id"] = None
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
