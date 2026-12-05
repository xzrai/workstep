"""Text protocol for program-consumed JSON replies."""

import json
import re


class JsonEnvelopeError(ValueError):
    """A tagged reply did not contain one complete JSON value."""


def response_payload(text: str, *, partial: bool = False) -> str:
    """Unwrap one result, retaining support for bare and fenced JSON replies."""
    text = text.strip()
    if text.startswith("```"):
        text = text.removeprefix("```").removeprefix("json").removesuffix("```").strip()
    if text.startswith(("{", "[", '"')) or "<json>" not in text:
        return text

    prefix, _, body = text.partition("<json>")
    body = body.lstrip()
    if partial:
        return body
    try:
        _, end = json.JSONDecoder().raw_decode(body)
    except ValueError as exc:
        raise JsonEnvelopeError("Invalid JSON inside <json>") from exc
    closing = body[end:].lstrip()
    if not closing.startswith("</json>"):
        raise JsonEnvelopeError("Expected </json> after the JSON value")
    suffix = closing[len("</json>"):]
    if "</json>" in prefix or "<json>" in suffix or "</json>" in suffix:
        raise JsonEnvelopeError("Expected exactly one <json> result")
    return body[:end]


def trailing_json_start(
    text: str, *, partial: bool = False, allow_fenced: bool = False, allow_bare_verdict: bool = False,
) -> int | None:
    """Locate a standalone control tag outside Markdown code fences."""
    fence = None
    json_fence_at = None
    offset = 0
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if marker:
            token = marker[1]
            if fence is None:
                fence = token
                if allow_fenced:
                    if stripped == "```json":
                        json_fence_at = offset
                    elif partial and not line.endswith("\n") and "```json".startswith(stripped):
                        return offset
            elif token[0] == fence[0] and len(token) >= len(fence) and stripped == token:
                if json_fence_at is not None and not text[offset + len(line):].strip():
                    return json_fence_at
                fence = None
                json_fence_at = None
        elif allow_fenced and partial and fence is None and re.fullmatch(r" {0,3}`{1,2}", line):
            return offset
        elif allow_bare_verdict and fence is None and re.match(r"^ {0,3}\{", line):
            if re.fullmatch(r'\{[ \t]*"passed"[ \t]*:[ \t]*(?:true|false)[ \t]*\}', stripped):
                if not text[offset + len(line):].strip():
                    return offset
            elif partial and not line.endswith("\n"):
                compact = stripped.replace(" ", "").replace("\t", "")
                if any(verdict.startswith(compact) for verdict in ('{"passed":true}', '{"passed":false}')):
                    return offset
        # Four spaces or a leading tab form Markdown code, not a control tag.
        elif fence is None and re.match(r"^ {0,3}<", line) and (stripped.startswith("<json>") or (
            partial and stripped and "<json>".startswith(stripped) and not line.endswith("\n")
        )):
            return offset
        offset += len(line)
    return json_fence_at if partial else None
