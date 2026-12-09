"""Recover a shell denial omitted from codex exec JSONL in code mode."""

import json
import re
from pathlib import Path
from uuid import UUID

from engines.codex.compaction import _find_rollout_path


# Only accept a direct tool call whose result is forwarded verbatim. Code mode
# can run arbitrary JavaScript, including printing unrelated or invented JSON.
_SHELL_CALL = r'await\s+tools\.exec_command\(\s*(?P<args>\{.*\})\s*\)'
_RESULT_FIELDS = (
    r'\{\s*(?:exit_code\s*:\s*(?P=var)\.exit_code\s*,\s*output\s*:\s*(?P=var)\.output'
    r'|output\s*:\s*(?P=var)\.output\s*,\s*exit_code\s*:\s*(?P=var)\.exit_code)\s*\}'
)
_ASSIGNED = re.compile(
    r'const\s+(?P<var>[A-Za-z_$][\w$]*)\s*=\s*' + _SHELL_CALL
    + r'\s*;\s*text\(\s*(?:JSON\.stringify\(\s*(?:(?P=var)|' + _RESULT_FIELDS
    + r')\s*\)|(?P=var))\s*\)\s*;?',
    re.DOTALL,
)
_DIRECT = re.compile(
    r'text\(\s*(?P<json>JSON\.stringify\(\s*)?' + _SHELL_CALL
    + r'(?(json)\s*\))\s*\)\s*;?', re.DOTALL,
)
_KEY = re.compile(r'\s*(?:"(\w+)"|(\w+))\s*:\s*')
_DENIED = re.compile(r'operation not permitted|permission denied|read-only file system', re.I)


def _literal_command(script: str, cwd: str) -> str | None:
    if len(script) > 16384:
        return None
    script = script.strip()
    match = _ASSIGNED.fullmatch(script) or _DIRECT.fullmatch(script)
    if not match:
        return None
    source = match['args']
    decoder = json.JSONDecoder()
    fields = {}
    pos = 1
    while key := _KEY.match(source, pos):
        name = key[1] or key[2]
        if name in fields or name not in {'cmd', 'workdir', 'yield_time_ms', 'max_output_tokens'}:
            return None
        try:
            value, pos = decoder.raw_decode(source, key.end())
        except (ValueError, RecursionError):
            return None
        expected_type = str if name in {'cmd', 'workdir'} else int
        if type(value) is not expected_type:
            return None
        fields[name] = value
        delimiter = source[pos:].lstrip()
        if delimiter == '}':
            if fields.get('workdir', cwd) != cwd:
                return None
            return fields.get('cmd') or None
        if not delimiter.startswith(','):
            return None
        pos = len(source) - len(delimiter) + 1
    return None


def _denied_result(parts: object) -> dict | None:
    if not isinstance(parts, list) or len(parts) != 2:
        return None
    if not all(isinstance(part, dict) and part.get('type') == 'input_text' for part in parts):
        return None
    if not isinstance(parts[0].get('text'), str) or not parts[0]['text'].startswith('Script completed'):
        return None
    try:
        result = json.loads(parts[1].get('text', ''))
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(result, dict) or type(result.get('exit_code')) is not int or result['exit_code'] == 0:
        return None
    output = result.get('output')
    return result if isinstance(output, str) and _DENIED.search(output) else None


def _last_denied_item(path: Path, offset: int, cwd: str) -> dict | None:
    with path.open('rb') as stream:
        size = stream.seek(0, 2)
        stream.seek(max(offset, size - 2 * 1024 * 1024))
        lines = stream.read(2 * 1024 * 1024).splitlines()
    call_id = command = denied = None
    for line in lines:
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(record, dict):
            continue
        payload = record.get('payload')
        if not isinstance(payload, dict):
            continue
        kind = payload.get('type')
        if record.get('type') == 'event_msg' and kind == 'task_started':
            call_id = command = denied = None
        if record.get('type') != 'response_item':
            continue
        if kind in {'function_call', 'custom_tool_call'}:
            call_id = command = denied = None
            if kind == 'custom_tool_call' and payload.get('name') == 'exec' and isinstance(payload.get('input'), str):
                command = _literal_command(payload['input'], cwd)
                call_id = payload.get('call_id')
        elif kind == 'custom_tool_call_output' and command and call_id and call_id == payload.get('call_id'):
            result = _denied_result(payload.get('output'))
            if result:
                denied = {
                    'type': 'command_execution', 'id': call_id, 'command': command,
                    'exit_code': result['exit_code'], 'aggregated_output': result['output'],
                }
            command = None
    return denied


def last_denied_item(thread_id: str, codex_home: str | None, offset: int, cwd: str) -> dict | None:
    try:
        UUID(thread_id)
        path = _find_rollout_path(thread_id, None, codex_home=codex_home)
        return _last_denied_item(path, offset, cwd) if path else None
    except (OSError, ValueError):
        return None
