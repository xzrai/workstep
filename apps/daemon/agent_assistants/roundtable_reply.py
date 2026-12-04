"""Separate public Markdown from the roundtable's trailing control object."""

import json
import re

from pydantic_core import from_json

from services.llm_json import JsonEnvelopeError, response_payload

_CONTROL_FIELDS = frozenset({
    "content", "action", "summary", "board", "board_goal", "goal_complete", "topic", "new_topic",
    "replace_clarification", "assignments", "cancel_assignments", "lookup_models", "source_ids",
    "lookup", "follow_up", "follow_ups", "finding_kind", "verified_findings", "defer_work", "answer_evidence",
})


def _legacy_result(data):
    return isinstance(data, dict) and bool(_CONTROL_FIELDS.intersection(data))


def _control_start(text, *, partial=False):
    fence = None
    offset = 0
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if marker:
            token = marker[1]
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence) and stripped == token:
                fence = None
        # Four spaces or a leading tab form Markdown code, not a control tag.
        elif fence is None and re.match(r"^ {0,3}<", line) and (stripped.startswith("<json>") or (
            partial and stripped and "<json>".startswith(stripped) and not line.endswith("\n")
        )):
            return offset
        offset += len(line)
    return None


def _legacy_reply(text, *, partial=False):
    """Recognize a whole old result, rather than a JSON-looking Markdown prefix."""
    stripped = text.lstrip()
    fenced = stripped.startswith("```json")
    if not fenced and not stripped.startswith("{"):
        return None
    payload = stripped[len("```json"):].lstrip() if fenced else stripped
    try:
        data, end = json.JSONDecoder().raw_decode(payload)
    except ValueError:
        try:
            data = from_json(payload, allow_partial="trailing-strings")
        except ValueError:
            return None
        if partial and not data:
            return "", {}
        if not _legacy_result(data):
            return None
        if not partial:
            raise JsonEnvelopeError("Incomplete legacy roundtable result")
        return payload, data
    if not _legacy_result(data):
        return None
    suffix = payload[end:].strip()
    if fenced and suffix.startswith("```"):
        suffix = suffix[3:].strip()
    if not suffix or (partial and fenced and suffix in {"`", "``"}):
        return payload[:end], data
    # Keep malformed duplicate old results on the format-correction path.
    # Ordinary prose after an example instead makes the entire reply Markdown.
    try:
        following, _ = json.JSONDecoder().raw_decode(suffix)
    except ValueError:
        return None
    if _legacy_result(following):
        if not partial:
            raise JsonEnvelopeError("Expected one legacy roundtable result")
        return payload[:end], data
    return None


def public_text(text):
    """Extract the partial body; never expose an unfinished control tag."""
    start = _control_start(text, partial=True)
    if start is not None:
        body = text[:start].rstrip()
        if body:
            return body
        # Older resumed sessions can still put the public content inside <json>.
        try:
            data = from_json(response_payload(text, partial=True), allow_partial="trailing-strings")
        except ValueError:
            return ""
        return data.get("content", "") if isinstance(data, dict) and isinstance(data.get("content"), str) else ""
    legacy = _legacy_reply(text, partial=True)
    if legacy is not None:
        data = legacy[1]
        return data.get("content", "") if isinstance(data.get("content"), str) else ""
    # Wait for enough of an initial fenced legacy response to identify it.
    if text.strip() and "```json".startswith(text.strip()):
        return ""
    return text.rstrip()


def result_payload(text):
    """Produce the existing internal result schema only after commands are complete."""
    start = _control_start(text)
    if start is None:
        if _control_start(text, partial=True) is not None:
            raise JsonEnvelopeError("Incomplete roundtable control tag")
        legacy = _legacy_reply(text)
        if legacy is not None:
            return legacy[0]
        return json.dumps({"content": text.rstrip()}, ensure_ascii=False)
    body = text[:start].rstrip()
    control = text[start:].strip().removeprefix("<json>").lstrip()
    try:
        data, end = json.JSONDecoder().raw_decode(control)
    except ValueError as exc:
        raise JsonEnvelopeError(f"Invalid roundtable control JSON: {exc}") from exc
    closing = control[end:].strip()
    if not isinstance(data, dict) or not closing.startswith("</json>"):
        raise JsonEnvelopeError("Expected one complete trailing <json> control object")
    suffix = closing[len("</json>"):].strip()
    if suffix:
        raise JsonEnvelopeError("Expected one complete trailing <json> control object")
    if body:
        data["content"] = body
    return json.dumps(data, ensure_ascii=False)
