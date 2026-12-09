import asyncio
import json

import pytest

from engines.antigravity import AntigravityEngine
from engines.antigravity.quota import parse_quota
from engines.core.quota import query_quota

REPORT = ('Gemini Models\tWeekly Limit Remaining\t85%\t2026-12-02T03:20:26Z\n'
          'Claude and GPT models\tWeekly Limit Remaining\t73%\t2026-12-02T03:31:21Z\n'
          'Claude and GPT models\tFive Hour Limit Remaining\t73%\t2026-11-25T08:31:21Z\n')
JSON_REPORT = json.dumps({'status': 'SUCCESS', 'command': {'name': 'usage', 'data': {'groups': [
    {'name': 'Gemini Models', 'buckets': [
        {'window': 'weekly', 'remaining_fraction': .85125, 'reset_time': '2026-12-02T03:20:26Z'},
        {'window': '5h', 'remaining_fraction': 1},
    ]},
]}}})


def test_native_quota_report_preserves_groups_windows_and_reset_times():
    quota = parse_quota(REPORT)
    assert quota['primary']['remaining_percent'] == 85
    assert quota['primary'] == quota['groups'][0]['windows'][0]
    assert len(quota['groups']) == 2
    assert quota['groups'][0]['name'] == 'Gemini Models'
    assert [w['window_duration_mins'] for w in quota['groups'][1]['windows']] == [10080, 300]
    assert quota['groups'][1]['windows'][1]['resets_at'] == 1795595481
    assert parse_quota('Authentication required') is None
    assert parse_quota(REPORT.replace('85%', '185%')) is None


def test_native_report_keeps_valid_windows_when_another_is_disabled():
    disabled = 'Gemini Models\tFive Hour Limit Remaining\tdisabled\t\n'
    assert parse_quota(disabled + REPORT) == parse_quota(REPORT)
    assert parse_quota(disabled) is None


@pytest.mark.asyncio
async def test_quota_calls_native_report_without_a_model_turn(monkeypatch, tmp_path):
    import sys
    original = asyncio.create_subprocess_exec
    script = tmp_path / 'report.py'
    script.write_text(f'import sys\nprint("CLI warning", file=sys.stderr)\nprint({JSON_REPORT!r})')
    commands = []
    async def start(*command, **kwargs):
        commands.append(command)
        return await original(sys.executable, str(script), **kwargs)
    monkeypatch.setattr(AntigravityEngine, 'resolve_binary', staticmethod(lambda: '/managed/agy'))
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', start)
    result = await query_quota(AntigravityEngine(), str(tmp_path))
    assert result['status'] == 'ok'
    quota = result['quota']
    weekly, five_hour = quota['groups'][0]['windows']
    assert quota['engine_id'] == 'antigravity'
    assert quota['limit_name'] == 'Antigravity'
    assert quota['primary'] == weekly
    assert weekly['remaining_percent'] == 85.125
    assert weekly['resets_at'] == parse_quota(REPORT)['primary']['resets_at']
    assert five_hour['remaining_percent'] == 100
    assert 'resets_at' not in five_hour
    assert commands == [('/managed/agy', 'usage', '--json')]


@pytest.mark.asyncio
@pytest.mark.parametrize('diagnostic', [
    'Error: unexpected argument "usage".',
    'Error: unknown command "usage" for "agy"',
    'Error: unknown flag: --json',
])
async def test_legacy_quota_fallback_is_default_account_only(monkeypatch, tmp_path, diagnostic):
    import sys

    from engines.antigravity.quota import read_quota
    from engines.core.quota import QuotaUnavailable

    original = asyncio.create_subprocess_exec
    commands = []

    async def start(*command, **kwargs):
        commands.append(command)
        source = (f'import sys; print({diagnostic!r}, file=sys.stderr); raise SystemExit(2)'
                  if command[1] == 'usage' else f'print({REPORT!r})')
        return await original(sys.executable, '-c', source, **kwargs)

    monkeypatch.setattr(asyncio, 'create_subprocess_exec', start)
    assert await read_quota('/managed/agy', str(tmp_path), 12) == parse_quota(REPORT)
    with pytest.raises(QuotaUnavailable, match='command_failed'):
        await read_quota('/managed/agy', str(tmp_path), 12, account=True)
    assert commands == [('/managed/agy', 'usage', '--json'),
                        ('/managed/agy', '-p', '/usage', '--print-timeout', '12s'),
                        ('/managed/agy', 'usage', '--json')]


@pytest.mark.asyncio
async def test_quota_timeout_reaps_its_owned_process(monkeypatch, tmp_path):
    import sys
    original = asyncio.create_subprocess_exec
    processes = []
    started = asyncio.Event()
    async def start(*command, **kwargs):
        process = await original(sys.executable, '-c', 'import time; time.sleep(60)', **kwargs)
        processes.append(process)
        started.set()
        return process
    monkeypatch.setattr(AntigravityEngine, 'resolve_binary', staticmethod(lambda: '/managed/agy'))
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', start)
    monkeypatch.setattr(AntigravityEngine, 'QUOTA_TIMEOUT_SECONDS', .1, raising=False)
    task = asyncio.create_task(query_quota(AntigravityEngine(), str(tmp_path)))
    await asyncio.wait_for(started.wait(), 1)
    await asyncio.sleep(0)
    assert not task.done()
    assert processes[0].returncode is None
    result = await task
    assert result['status'] == 'unavailable'
    assert result['reason'] == 'timeout'
    assert processes[0].returncode is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(('report', 'stderr', 'exit_code', 'status', 'reason'), [
    ('Authentication required', False, 1, 'unauthenticated', None),
    ('Error: Please sign in to view account usage. Launch the CLI without arguments to sign in.',
     True, 1, 'unauthenticated', None),
    ('unexpected report with private contents', False, 0, 'unavailable', 'invalid_report'),
    ('private CLI diagnostics', True, 1, 'unavailable', 'command_failed'),
    ('Error: unknown command "other" while fetching usage', True, 2, 'unavailable', 'command_failed'),
])
async def test_quota_reports_safe_failure_reason(monkeypatch, tmp_path, report, stderr, exit_code, status, reason):
    import sys
    original = asyncio.create_subprocess_exec
    commands = []

    async def start(*command, **kwargs):
        commands.append(command[1:])
        stream = 'stderr' if stderr else 'stdout'
        source = f'import sys; print({report!r}, file=sys.{stream}); raise SystemExit({exit_code})'
        return await original(sys.executable, '-c', source, **kwargs)

    monkeypatch.setattr(AntigravityEngine, 'resolve_binary', staticmethod(lambda: '/managed/agy'))
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', start)
    result = await query_quota(AntigravityEngine(), str(tmp_path))
    assert result['status'] == status
    assert result.get('reason') == reason
    assert result['quota'] is None
    assert report not in str(result)
    assert commands == [('usage', '--json')]


@pytest.mark.asyncio
async def test_quota_cancellation_during_launch_does_not_leak_process(monkeypatch, tmp_path):
    import sys
    original = asyncio.create_subprocess_exec
    created, finish = asyncio.Event(), asyncio.Event()
    processes = []
    async def start(*command, **kwargs):
        process = await original(sys.executable, '-c', 'import time; time.sleep(60)', **kwargs)
        processes.append(process)
        created.set()
        await finish.wait()
        return process
    monkeypatch.setattr(AntigravityEngine, 'resolve_binary', staticmethod(lambda: '/managed/agy'))
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', start)
    task = asyncio.create_task(AntigravityEngine().get_quota(str(tmp_path)))
    await created.wait()
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()
    finish.set()
    await asyncio.gather(task, return_exceptions=True)
    assert processes[0].returncode is not None


def test_account_usage_json_preserves_groups_and_ignores_disabled_windows():
    from engines.antigravity.quota import parse_account_quota
    report = {'status': 'SUCCESS', 'command': {'name': 'usage', 'data': {'groups': [
        {'name': 'Gemini', 'buckets': [
            {'window': 'weekly', 'remaining_fraction': .85, 'reset_time': '1970-01-01T00:00:00Z'},
            {'window': '5h'},
        ]},
        {'name': 'Claude & GPT', 'buckets': [{'window': '5h', 'remaining_fraction': 0}]},
    ]}}}
    quota = parse_account_quota(json.dumps(report))
    assert quota['primary']['remaining_percent'] == 85
    assert 'resets_at' not in quota['primary']
    assert len(quota['groups'][0]['windows']) == 1
    assert quota['groups'][1]['windows'][0]['remaining_percent'] == 0
