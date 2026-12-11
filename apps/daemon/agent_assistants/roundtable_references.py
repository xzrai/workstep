"""Recover links in conversations saved before explicit dispatch metadata."""

import json
from collections import defaultdict

from peewee import fn

from models import ChatMessage, RoundtableRound, RoundtableState


def saved_dispatches(session_id, topic_ids):
    """Return recorded coordinator assignments, including earlier rounds of the same topic."""
    indexed = defaultdict(list)
    if not topic_ids:
        return indexed
    round_id = fn.json_extract(ChatMessage.context_json, "$.round_id")
    rows = (ChatMessage.select(ChatMessage.id, ChatMessage.context_json, RoundtableRound.topic_id)
            .join(RoundtableRound, on=(RoundtableRound.id == round_id))
            .where(ChatMessage.session == session_id, RoundtableRound.session == session_id,
                   RoundtableRound.topic_id.in_(topic_ids), ChatMessage.author_id == "host",
                   fn.json_array_length(ChatMessage.context_json, "$.assignments") > 0).tuples())
    for message_id, raw, topic_id in rows:
        for item in json.loads(raw)["assignments"]:
            indexed[topic_id, item["name"], item["task"]].append(message_id)
    return indexed


def _prompt_section(prompt, tag):
    start = f"<{tag}>\n"
    before, opening, body = prompt.partition(start)
    if opening and (not before or before.endswith("\n")):
        content, closing, _ = body.partition(f"\n</{tag}>")
        if closing:
            return content
    return ""


def restore_legacy_relations(session_id, messages, state=None):
    old = [m for m in messages if m.get("role") == "assistant" and m.get("round_id")
           and "references" not in m and m.get("prompt")]
    stopped = [m for m in messages if m.get("status") == "stopped" and m.get("dispatch") and not m.get("replacement_message_id")]
    if not old and not stopped:
        return
    if state is None:
        state = json.loads(RoundtableState.get_by_id(session_id).state_json)
    if stopped:
        replacements = {}
        for topic in state["topics"].values():
            adjusted = topic.get("adjusted_assignments", [])
            links = {tuple(a["replacement_for"]): a["dispatch_message_id"] for a in adjusted
                     if a.get("replacement_for") and a.get("dispatch_message_id")}
            for a in (*topic.get("assignments", []), *adjusted):
                member = state["members"].get(a["agent_id"], {})
                source = links.get((a.get("round_id"), a.get("work_key") or member.get("name")))
                if source and a.get("cancelled"):
                    replacements[a.get("round_id"), a["agent_id"], a.get("dispatch_message_id"), a["task"]] = source
        for m in stopped:
            dispatch = m["dispatch"]
            key = (m.get("round_id"), m.get("agent_id"), dispatch.get("message_id"), dispatch.get("task"))
            if key in replacements:
                m["replacement_message_id"] = replacements[key]
    if not old:
        return
    rounds = {r.id: r for r in RoundtableRound.select(
        RoundtableRound.id, RoundtableRound.topic_id, RoundtableRound.message_id, RoundtableRound.target_agent_id
    ).where(RoundtableRound.session == session_id, RoundtableRound.id.in_({m["round_id"] for m in old}))}
    requests = {r.id: r for r in ChatMessage.select(ChatMessage.id, ChatMessage.content, ChatMessage.author_name)
                .where(ChatMessage.session == session_id, ChatMessage.id.in_([r.message_id for r in rounds.values()]))}
    topic_ids = {r.topic_id for r in rounds.values() if r.topic_id}
    dispatches = saved_dispatches(session_id, topic_ids)
    # Older engines supplied the upstream name and summary, but no message ID.
    # A unique board entry matching both is sufficient evidence for a source link.
    feedback = defaultdict(list)
    for topic_id in topic_ids:
        for entry in state["topics"].get(topic_id, {}).get("entries", []):
            if entry.get("kind") not in {"suggestion", "assumption"} or not entry.get("agent_id"):
                continue
            member = state["members"].get(entry["agent_id"])
            if member and entry.get("source_ids") == [entry["id"]]:
                feedback[topic_id, member["name"], entry["content"]].append(
                    {"agent_id": member["id"], "name": member["name"], "message_id": entry["id"]}
                )
    for m in old:
        turn = rounds.get(m["round_id"])
        if not turn:
            continue
        task = _prompt_section(m["prompt"], "current_message")
        request = requests.get(turn.message_id)
        refs = []
        if request and task and request.content == task:
            source = {"agent_id": None, "name": request.author_name or "", "message_id": request.id}
            refs.append(source)
            if turn.target_agent_id == m.get("agent_id"):
                m["dispatch"] = {**source, "task": task}
        elif task and m.get("agent_id") != "host":
            ids = [i for i in dispatches[turn.topic_id, m.get("author_name"), task] if i < m["id"]]
            assignments = state["topics"].get(turn.topic_id, {}).get("assignments", [])
            recorded = any(a.get("round_id") == turn.id and a["agent_id"] == m.get("agent_id")
                           and a["task"] == task for a in assignments)
            if len(ids) == 1 or recorded:
                source = {"agent_id": "host", "name": "", "message_id": ids[0] if len(ids) == 1 else None}
                m["dispatch"] = {**source, "task": task}
                if source["message_id"]:
                    refs.append(source)
        payload = _prompt_section(m["prompt"], "roundtable_materials").partition("\n\n")[2]
        try:
            materials = json.loads(payload) if payload else {}
        except ValueError:
            materials = {}
        for dep in materials.get("dependencies", []) if isinstance(materials, dict) else []:
            if not isinstance(dep, dict):
                continue
            matches = [r for r in feedback[turn.topic_id, dep.get("name"), dep.get("content")]
                       if r["message_id"] < m["id"]]
            if len(matches) == 1 and matches[0] not in refs:
                refs.append(matches[0])
        m["references"] = refs
