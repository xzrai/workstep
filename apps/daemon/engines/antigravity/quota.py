"""Read agy's native account usage without starting a model turn."""
import asyncio
import json
import re
from datetime import datetime

from engines.core.process_cleanup import close_subprocess, finish_cleanup
from engines.core.quota import QuotaAuthenticationRequired, QuotaUnavailable
from engines.core.stream_lines import iter_stream_chunks

_WINDOWS = {'Weekly Limit Remaining': ('weekly', 10080), 'Five Hour Limit Remaining': ('five-hour', 300)}
MAX_REPORT_BYTES = 256 * 1024
_AUTH_REQUIRED = re.compile(
    r'^(?:error:\s*)?(?:authentication required|(?:please )?sign in|not logged in)\b', re.I | re.M,
)
_UNSUPPORTED_JSON_USAGE = re.compile(
    r'^(?:error:\s*)?(?:(?:unknown command|unexpected argument)[: ]+[\'\"]?usage(?=[\'\".\s]|$)'
    r'|(?:unknown|unrecognized|unexpected) (?:option|flag|argument)[: ]+[\'\"]?--json(?=[\'\".\s]|$))',
    re.I | re.M,
)


def parse_quota(report: str) -> dict | None:
    groups = {}
    windows = []
    for line in report.splitlines():
        if not line.strip():
            continue
        columns = line.split('\t')
        if len(columns) != 4:
            return None
        name, label, percent, reset = (part.strip() for part in columns)
        if not name or label not in _WINDOWS:
            return None
        if percent == 'disabled' and not reset:
            continue
        if not re.fullmatch(r'\d+(?:\.\d+)?%', percent):
            return None
        remaining = float(percent[:-1])
        if not 0 <= remaining <= 100:
            return None
        try:
            date = datetime.fromisoformat(reset.replace('Z', '+00:00'))
            if date.tzinfo is None:
                return None
        except ValueError:
            return None
        kind, minutes = _WINDOWS[label]
        window = {'kind': kind, 'remaining_percent': remaining, 'used_percent': 100 - remaining,
                  'window_duration_mins': minutes, 'resets_at': int(date.timestamp())}
        groups.setdefault(name, {'name': name, 'windows': []})['windows'].append(window)
        windows.append(window)
    if not windows:
        return None
    return {'engine_id': 'antigravity', 'limit_name': 'Antigravity',
            'primary': windows[0],
            'groups': list(groups.values())}


def parse_account_quota(report: str) -> dict | None:
    payload = json.loads(report)
    if payload.get('status') != 'SUCCESS' or payload.get('command', {}).get('name') != 'usage':
        return None
    groups = []
    periods = {'5h': ('five-hour', 300), 'weekly': ('weekly', 10080)}
    for row in payload['command']['data']['groups']:
        windows = []
        for bucket in row.get('buckets', []):
            fraction = bucket.get('remaining_fraction')
            if not isinstance(fraction, (int, float)) or isinstance(fraction, bool) or not 0 <= fraction <= 1:
                continue
            kind, duration = periods.get(bucket.get('window'), (None, None))
            window = {'remaining_percent': round(fraction * 100, 10), 'kind': kind,
                      'window_duration_mins': duration}
            if not kind and isinstance(bucket.get('name'), str):
                window['label'] = bucket['name']
            try:
                date = datetime.fromisoformat(bucket['reset_time'])
                if date.tzinfo is not None and date.timestamp() > 0:
                    window['resets_at'] = int(date.timestamp())
            except (KeyError, TypeError, ValueError, OverflowError):
                pass
            windows.append(window)
        if windows:
            groups.append({'name': str(row.get('name') or 'Antigravity'), 'windows': windows})
    return {'engine_id': 'antigravity', 'limit_name': 'Antigravity',
            'primary': groups[0]['windows'][0], 'groups': groups} if groups else None


async def _read_output(stream, *, strict=False):
    output = bytearray()
    async for chunk in iter_stream_chunks(stream):
        remaining = MAX_REPORT_BYTES - len(output)
        if strict and len(chunk) > remaining:
            raise QuotaUnavailable('invalid_report')
        output.extend(chunk[:remaining])
    return output


async def _run_usage(binary, args, cwd, env):
    process = None
    diagnostics = None
    options = {'env': env} if env is not None else {}
    launching = asyncio.create_task(asyncio.create_subprocess_exec(
        binary, *args, cwd=cwd or None,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **options,
    ))
    try:
        process = await asyncio.shield(launching)
        diagnostics = asyncio.create_task(_read_output(process.stderr))
        stdout = await _read_output(process.stdout, strict=True)
        stderr = await asyncio.shield(diagnostics)
        await process.wait()
        return process.returncode, stdout.decode('utf-8', errors='replace'), stderr.decode('utf-8', errors='replace')
    finally:
        async def cleanup():
            try:
                owned = process if process is not None else await launching
            except OSError:
                return
            # Keep the pipes draining while reaping a cancelled or oversized report.
            drain_stdout = asyncio.create_task(_read_output(owned.stdout))
            drain_stderr = diagnostics or asyncio.create_task(_read_output(owned.stderr))
            try:
                await close_subprocess(owned)
            finally:
                drain_stdout.cancel()
                drain_stderr.cancel()
                await asyncio.gather(drain_stdout, drain_stderr, return_exceptions=True)
        await finish_cleanup(cleanup())


async def read_quota(binary: str, cwd: str, timeout: float, *, env=None, account=False) -> dict:
    json_args = ('usage', '--json')
    legacy_args = ('-p', '/usage', '--print-timeout', f'{timeout}s')
    try:
        async with asyncio.timeout(timeout):
            for args in (json_args,) if account else (json_args, legacy_args):
                code, report, stderr = await _run_usage(binary, args, cwd, env)
                diagnostics = (report.strip(), stderr.strip())
                if report.strip().casefold() == 'authentication required' or (
                    code and any(_AUTH_REQUIRED.search(output) for output in diagnostics)
                ):
                    raise QuotaAuthenticationRequired()
                if code:
                    if args == json_args and not account and any(
                        _UNSUPPORTED_JSON_USAGE.search(output) for output in diagnostics
                    ):
                        continue
                    raise QuotaUnavailable('command_failed')
                parser = parse_account_quota if args == json_args else parse_quota
                try:
                    quota = await asyncio.to_thread(parser, report)
                except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                    raise QuotaUnavailable('invalid_report') from None
                if quota is None:
                    raise QuotaUnavailable('invalid_report')
                return quota
    except TimeoutError as error:
        raise QuotaUnavailable('timeout') from error
    except OSError as error:
        raise QuotaUnavailable('command_failed') from error
