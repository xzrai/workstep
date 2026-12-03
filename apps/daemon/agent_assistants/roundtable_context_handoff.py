"""Member-scoped roundtable adapters for the shared conversation handoff."""

import json

from agent_assistants.context_handoff import (
    append_handoff_log, compile_handoff, mark_handoff_consumed, render_handoff, render_handoff_reference,
)
from agent_assistants.roundtable_store import HOST, OPENING_MESSAGE
from models import ChatMessage


def remember_switch(member, updated):
    previous = member.get("_pending_context_handoff") or {}
    member["_pending_context_handoff"] = {
        "source_engine": previous.get("source_engine", member.get("engine", "tau")),
        "source_provider": previous.get("source_provider", member.get("_native_provider") or member.get("provider_id") or ""),
        "target_engine": updated.get("engine", member.get("engine", "tau")),
        "target_provider": updated.get("provider_id", member.get("provider_id")) or "",
    }


def prepare(project, session_id, member, before_message_id):
    """Run with project DB ownership; log the old endpoint's final public replies."""
    pending = member.get("_pending_context_handoff")
    if not pending:
        return None
    records = []
    related_ids = set()
    for row in ChatMessage.select().where(
        (ChatMessage.session == session_id) & (ChatMessage.id < before_message_id)
    ).order_by(ChatMessage.id):
        context = json.loads(row.context_json or "{}")
        if (row.role == "assistant" and context.get("agent_id") == HOST
                and not context.get("round_id") and row.content == OPENING_MESSAGE):
            continue
        related = member["role"] == "host" or member["id"] in {
            context.get("agent_id"), context.get("target_agent_id"),
        } or (row.role == "user" and context.get("target_agent_id") in {None, "host"}) or any(
            item.get("agent_id") == member["id"] for item in context.get("assignments", [])
        )
        if related:
            related_ids.add(row.id)
            related_ids.update(item["message_id"] for item in context.get("references", []) if item.get("message_id"))
            if (context.get("dispatch") or {}).get("message_id"):
                related_ids.add(context["dispatch"]["message_id"])
        records.append({
            "id": row.id, "role": row.role, "content": row.content, "status": row.status,
            "created_at": row.created_at.isoformat(), "author_name": row.author_name,
            **{key: context[key] for key in ("agent_id", "target_agent_id", "assignments", "dispatch", "references") if key in context},
        })
    history = [item for item in records if item["id"] in related_ids]
    if not history:
        member.pop("_pending_context_handoff", None)
        return None
    if "handoff_id" not in pending:
        pending = append_handoff_log(
            project.workstep_dir, f"roundtable-{session_id}-{member['id']}", history,
            mode="smart", **pending,
        )
        member["_pending_context_handoff"] = pending
    # Coordinators use the same shared packet, since their bounded adapter has no
    # file-reading tools. Working members read the shared log through their tools.
    prompt = render_handoff_reference(pending, project.workstep_dir) if member["role"] != "host" else render_handoff(
        compile_handoff(history, "smart", source_session_id=session_id,
                        forked_from_message_id=pending.get("cutoff_message_id")),
    )
    return {"id": pending["handoff_id"], "prompt": prompt}


def consume(project, member, handoff_id):
    pending = member.get("_pending_context_handoff")
    if pending and pending.get("handoff_id") == handoff_id:
        mark_handoff_consumed(project.workstep_dir, pending)
        member.pop("_pending_context_handoff", None)
