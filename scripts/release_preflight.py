#!/usr/bin/env python3
"""统一发布前门禁：本地和 GitHub Actions 使用相同命令与失败条件。"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from importlib import metadata
import json
import os
from operator import itemgetter
from pathlib import Path
import subprocess
import sys
import time

import release_checks as checks
from release_privacy import safe_structure, safe_text, run_sanitized, write_evidence

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / 'scripts/release-audit'
TRIVY_IMAGE = 'ghcr.io/aquasecurity/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36'
FRONTENDS = ('web', 'gateway-web', 'landing', 'desktop')


def inventory(root: Path) -> list[str]:
    """读取 Git 管理及待新增文件，排除已删除文件与忽略目录。"""
    result = subprocess.run(['git', 'ls-files', '-co', '--exclude-standard', '-z'], cwd=root,
                            capture_output=True, check=True)
    return sorted({path for path in result.stdout.decode().split('\0')
                   if path and (root / path).is_file()})


def read_json(path: Path) -> dict:
    """读取扫描工具的 JSON 配置或报告。"""
    return json.loads(path.read_text()) if path.is_file() else {}


def execute(command: list[str], cwd: Path, output: Path, timeout: int = 1800) -> dict:
    """保留工具日志并区分执行失败、超时与扫描结论，不执行 shell 文本。"""
    started = time.monotonic()
    try:
        result = subprocess.run(command, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, timeout=timeout, check=False,
                                env={**os.environ, 'ELECTRON_SKIP_BINARY_DOWNLOAD': '1'})
        output.write_text(safe_text(result.stdout, cwd))
        return {'command': [safe_text(value, cwd) for value in command], 'exit_code': result.returncode,
                'seconds': round(time.monotonic() - started, 2), 'log': output.name}
    except (OSError, subprocess.TimeoutExpired) as exc:
        output.write_text(safe_text(f'{type(exc).__name__}: {exc}\n', cwd))
        return {'command': [safe_text(value, cwd) for value in command], 'exit_code': -1, 'log': output.name, 'error': type(exc).__name__}


def prepare_environment(root: Path, output: Path) -> list[dict]:
    """显式准备锁定工具与应用元数据；安装失败立即停止，不使用残留环境批准发布。"""
    commands = [
        ['uv', 'sync', '--project', str(TOOLS), '--frozen'],
        ['yarn', '--cwd', str(TOOLS), 'install', '--frozen-lockfile', '--ignore-scripts'],
    ]
    commands.extend(['yarn', '--cwd', str(root / 'apps' / app), 'install', '--frozen-lockfile', '--non-interactive']
                    for app in FRONTENDS)
    commands.extend(['uv', 'sync', '--project', str(root / 'apps' / app), '--frozen', '--inexact', '--group', 'dev']
                    for app in ('daemon', 'gateway'))
    commands.append(['uv', 'run', '--project', str(TOOLS), '--frozen', 'python', '-m',
                     'unittest', 'discover', '-s', str(ROOT / 'scripts/tests'), '-p', 'test_release_preflight.py'])
    runs = []
    for index, command in enumerate(commands):
        result = execute(command, root, output / f'prepare-{index + 1}.log')
        runs.append(result)
        if result['exit_code']:
            break
    return runs


def external_checks(root: Path, output: Path) -> tuple[list[dict], list[dict]]:
    """复用已有密钥检查，并执行固定版本的死代码、许可证和漏洞扫描。"""
    issues, runs = [], []
    commands = [
        ('repository-health', [sys.executable, str(root / 'scripts/check_repository_health.py')], root),
        ('secret-history', [sys.executable, str(root / 'scripts/check_secrets.py')], root),
        ('backend-sast', [sys.executable, '-m', 'bandit', '-r', 'apps/daemon', 'apps/gateway/src', 'packages',
                          '-x', '*/tests/*,*/.venv/*,*/_moss_nano/*', '--ignore-nosec', '-ll', '-ii',
                          '-f', 'json', '-o', str(output / 'backend-sast.json')], root),
    ]
    knip = TOOLS / 'node_modules/knip/bin/knip.js'
    for app in FRONTENDS:
        commands.append((f'dead-code-{app}', ['node', str(knip), '--directory', str(root / 'apps' / app),
                         '--config', str(TOOLS / f'knip-{app}.json'), '--production', '--reporter', 'json', '--no-progress'], root))
    security_report = output / 'security.json'
    security_report.unlink(missing_ok=True)
    cache = root / 'tmp/release-audit-cache'
    cache.mkdir(parents=True, exist_ok=True)
    command = ['docker', 'run', '--rm', '--read-only', '--tmpfs', '/tmp',
               '--mount', f'type=bind,source={root},target=/workspace,readonly',
               '--mount', f'type=bind,source={output},target=/reports',
               '--mount', f'type=bind,source={cache},target=/cache',
               TRIVY_IMAGE, 'fs', '--cache-dir', '/cache', '--scanners', 'vuln,license',
               '--license-full', '--list-all-pkgs', '--include-dev-deps', '--ignorefile', '/dev/null',
               '--format', 'json', '--output', '/reports/security.json', '--exit-code', '0',
               '--timeout', '20m']
    for directory in ('.git', 'tmp', '.workstep', '.agents', '.claude', '.od', 'build-artifacts', 'examples', 'plans',
                      'apps/mobile', 'apps/android/.gradle', 'apps/android/app/build',
                      'apps/ios/build', 'apps/desktop/resources-placeholder', 'apps/desktop/.nuitka-venv'):
        command.extend(['--skip-dirs', f'/workspace/{directory}'])
    command.append('/workspace')
    commands.append(('licenses-and-vulnerabilities', command, root))
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = {pool.submit(execute, argv, cwd, output / f'{name}.log'): name for name, argv, cwd in commands}
        for future in as_completed(pending):
            name, result = pending[future], future.result()
            runs.append({'check': name, **result})
            if result['exit_code'] != 0:
                issues.append({'kind': 'external_check_failed', 'check': name, 'log': result['log']})
    security = next(item for item in runs if item['check'] == 'licenses-and-vulnerabilities')
    if security['exit_code'] != 0 or not security_report.is_file():
        issues.append({'kind': 'security_scanner_failed', 'log': security['log']})
    else:
        try:
            issues.extend(checks.trivy_findings(read_json(security_report)))
        except (ValueError, TypeError, AttributeError):
            issues.append({'kind': 'invalid_security_report'})
    return issues, sorted(runs, key=itemgetter('check'))


def run(root: Path, output: Path, mode: str) -> dict:
    """收集所有检查结果；即使某一检查失败，也保留其他可完成的证据。"""
    paths = inventory(root)
    digest = checks.source_digest(root, paths)
    policy = read_json(TOOLS / 'policy.json')
    source = [path for path in paths if checks.is_first_party(path)]
    report = {'source_sha256': digest, 'mode': mode, 'release_ready': False,
              'created_at': datetime.now(timezone.utc).isoformat(), 'findings': [], 'advisories': [], 'commands': []}
    report['tools'] = {'trivy_image': TRIVY_IMAGE,
                       'node_tools': read_json(TOOLS / 'package.json').get('devDependencies', {}),
                       'python_tools': {name: metadata.version(name) for name in ('tree-sitter-language-pack', 'bandit')}}
    from check_secrets import unreviewed_kinds
    for path in paths:
        try:
            kinds = unreviewed_kinds(path, (root / path).read_text())
        except UnicodeDecodeError:
            continue
        if kinds:
            report['findings'].append({'kind': 'secret_candidate', 'path': path, 'signatures': kinds})
    try:
        comments, count = checks.function_comments(root, source)
        report['functions_scanned'] = count
        for finding in comments:
            category = 'advisories' if finding['kind'] == 'missing_chinese_comment' else 'findings'
            report[category].append(finding)
    except Exception as exc:
        report['findings'].append({'kind': 'comment_scanner_failed', 'error': str(exc)})
    try:
        routes, issues = checks.route_inventory(root, source, policy.get('reviewed_routes', {}))
        report['routes'] = routes
        report['findings'].extend(issues)
    except Exception as exc:
        report['findings'].append({'kind': 'route_scanner_failed', 'error': str(exc)})
    fonts, issues = checks.font_inventory(root, source, policy.get('reviewed_fonts', {}))
    report['fonts'] = fonts
    report['findings'].extend(issues)
    if mode == 'full':
        issues, commands = external_checks(root, output)
        issues, accepted = checks.review_dependency_licenses(root, issues, policy.get('reviewed_dependency_licenses', {}))
        report['reviewed_dependency_licenses'] = accepted
        report['findings'].extend(issues)
        report['commands'] = commands
        if checks.source_digest(root, inventory(root)) != digest:
            report['findings'].append({'kind': 'source_changed_during_audit'})
        report['release_ready'] = not report['findings']
    return report


def write_reports(report: dict, output: Path, root: Path = ROOT):
    """生成机器报告和摘要，不把可能含敏感信息的工具原始日志写入终端。"""
    for path in output.iterdir():
        if not path.is_file() or path.is_symlink() or path.suffix not in {'.log', '.json'}:
            continue
        if path.suffix == '.json':
            try:
                value = json.loads(path.read_text())
                write_evidence(path, json.dumps(safe_structure(value, root), ensure_ascii=False, indent=2) + '\n')
                continue
            except (ValueError, UnicodeDecodeError):
                pass
        write_evidence(path, safe_text(path.read_text(errors='replace'), root))
    report = safe_structure(report, root)
    (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    counts = {}
    for field, severity in (('findings', 'Blocking'), ('advisories', 'Advisory')):
        for finding in report.get(field, []):
            key = (finding['kind'], severity)
            counts[key] = counts.get(key, 0) + 1
    lines = ['# Release preflight', '', f"Source SHA-256: `{report['source_sha256']}`", '',
             f"Release ready: **{report['release_ready']}**", '', '| Finding | Severity | Count |', '| --- | --- | ---: |']
    lines.extend(f'| {name} | {severity} | {count} |' for (name, severity), count in sorted(counts.items()))
    lines.extend(['', 'See report.json and per-tool logs. A static-only run is never release approval.'])
    (output / 'summary.md').write_text('\n'.join(lines) + '\n')


def main() -> int:
    """提供唯一检查入口；发布模式不提供忽略失败或自动批准参数。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--output', type=Path, default=Path('tmp/release-preflight'))
    parser.add_argument('--mode', choices=('static', 'full'), default='full')
    parser.add_argument('--source-hash', action='store_true', help='Print the source snapshot hash')
    parser.add_argument('--prepare', action='store_true', help='Install frozen audit/application dependencies and verify the gate before scanning')
    args = parser.parse_args()
    root = args.root.resolve()
    if args.source_hash:
        print(checks.source_digest(root, inventory(root)))
        return 0
    output = (root / args.output).resolve()
    if not output.is_relative_to(root / 'tmp'):
        parser.error('--output must be inside the repository tmp/ directory')
    output.mkdir(parents=True, exist_ok=True)
    if args.prepare:
        prepared = prepare_environment(root, output)
        if prepared[-1]['exit_code']:
            report = {'source_sha256': '', 'mode': args.mode, 'release_ready': False,
                      'findings': [{'kind': 'preparation_failed', 'log': prepared[-1]['log']}], 'commands': prepared}
            write_reports(report, output, root)
            print(f"Release preparation failed; see {(output / 'report.json').relative_to(root)}")
            return 1
        command = ['uv', 'run', '--project', str(TOOLS), '--frozen', 'python', str(Path(__file__).resolve()),
                   '--root', str(root), '--output', str(output), '--mode', args.mode]
        return run_sanitized(command, cwd=root)
    try:
        report = run(root, output, args.mode)
    except Exception as exc:
        report = {'source_sha256': '', 'mode': args.mode, 'release_ready': False,
                  'findings': [{'kind': 'preflight_failed', 'error': str(exc)}]}
    write_reports(report, output, root)
    print(f"Release ready: {report['release_ready']}; blocking: {len(report['findings'])}; "
          f"advisories: {len(report.get('advisories', []))}; report: {(output / 'report.json').relative_to(root)}")
    return 1 if report['findings'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
