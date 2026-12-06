"""Read agy's native /usage text report without starting a model turn."""
import asyncio
import json
import re
from datetime import datetime

from engines.core.process_cleanup import close_subprocess, finish_cleanup
from engines.core.quota import QuotaAuthenticationRequired, QuotaUnavailable

_WINDOWS = {'Weekly Limit Remaining': ('weekly', 10080), 'Five Hour Limit Remaining': ('five-hour', 300)}
MAX_REPORT_BYTES = 256 * 1024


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
    return {'primary': groups[0]['windows'][0], 'groups': groups} if groups else None


async def read_quota(binary: str, cwd: str, timeout: float, *, env=None, account=False) -> dict:
    process = None
    options = {'env': env} if env is not None else {}
    args = ('usage', '--json') if account else ('-p', '/usage', '--print-timeout', f'{timeout}s')
    launching = asyncio.create_task(asyncio.create_subprocess_exec(
        binary, *args, cwd=cwd or None,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, **options,
    ))
    try:
        async with asyncio.timeout(timeout):
            process = await asyncio.shield(launching)
            chunks, size = [], 0
            while chunk := await process.stdout.read(65536):
                size += len(chunk)
                if size > MAX_REPORT_BYTES:
                    raise QuotaUnavailable('invalid_report')
                chunks.append(chunk)
            await process.wait()
            report = b''.join(chunks).decode('utf-8', errors='replace')
            failure = report.strip().casefold()
            if failure == 'authentication required' or (
                account and process.returncode and ('sign in' in failure or 'not logged in' in failure)
            ):
                raise QuotaAuthenticationRequired()
            if process.returncode != 0:
                raise QuotaUnavailable('command_failed')
            try:
                quota = await asyncio.to_thread(parse_account_quota if account else parse_quota, report)
            except (ValueError, KeyError, TypeError, AttributeError):
                raise QuotaUnavailable('invalid_report') from None
            if quota is None:
                raise QuotaUnavailable('invalid_report')
            return quota
    except TimeoutError as error:
        raise QuotaUnavailable('timeout') from error
    except OSError as error:
        raise QuotaUnavailable('command_failed') from error
    finally:
        async def cleanup():
            nonlocal process
            if process is None:
                try:
                    process = await launching
                except OSError:
                    return
            await close_subprocess(process)
        await finish_cleanup(cleanup())
