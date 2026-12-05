#!/usr/bin/env python3
"""一键准备、检查、提交、推送 Tag，并等待 GitHub 构建和发布所有应用。"""

from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
import errno
import hashlib
import html
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import time
import tomllib
from urllib.parse import urlparse

from release_checks import source_digest
from release_preflight import inventory
from release_privacy import safe_text, run_sanitized

ROOT = Path(__file__).resolve().parents[1]
BUILD_WORKFLOW = 'desktop-release.yml'
_GITHUB_TOKEN: ContextVar[str] = ContextVar('release_github_token', default='')
REQUIRED_ASSETS = {
    'WorkStep-windows-x64.exe', 'WorkStep-macos-arm64.dmg', 'WorkStep-macos-x64.dmg',
    'WorkStep-macos-arm64.zip', 'WorkStep-macos-x64.zip', 'WorkStep-linux-x64.AppImage',
    'WorkStep-android-unsigned.apk', 'WorkStep-ios-unsigned.app.zip',
    'WorkStep-web.zip', 'WorkStep-web-gateway-share.zip', 'WorkStep-gateway-web.zip',
    'WorkStep-landing.zip', 'WorkStep-server-source.tar.gz', 'WorkStep-release-manifest.json',
}


class ReleaseError(RuntimeError):
    """发布未完成时保留本地状态，禁止回退或覆盖用户代码。"""


def command(root: Path, *args: str) -> str:
    """通过参数数组调用 Git 和 gh，不在参数中传令牌，也不打印原始命令。"""
    env = None
    token = ''
    if args[0] == 'gh':
        env = dict(os.environ, GH_HOST='github.com', GH_PROMPT_DISABLED='1')
        token = _GITHUB_TOKEN.get()
        if token:
            env['GH_TOKEN'] = token
    result = subprocess.run(list(args), cwd=root, capture_output=True, text=True, env=env)
    if result.returncode:
        error = result.stderr or result.stdout
        if token:
            error = error.replace(token, '[redacted]')
        raise ReleaseError(safe_text(error[-1500:], root))
    return result.stdout.rstrip('\n')


@contextmanager
def github_auth(root: Path, repo: str):
    """优先使用已有 gh 登录，再按目标仓库向 Git 凭据助手请求认证。"""
    status = subprocess.run(['gh', 'auth', 'status', '--hostname', 'github.com', '--active'],
                            cwd=root, capture_output=True, text=True)
    if status.returncode == 0:
        yield
        return
    credential = subprocess.run(
        ['git', 'credential', 'fill'], cwd=root, capture_output=True, text=True,
        input=f'url=https://github.com/{repo}.git\n\n',
        env=dict(os.environ, GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='never', GIT_ASKPASS=''),
    )
    password = next((line.removeprefix('password=') for line in credential.stdout.splitlines()
                     if line.startswith('password=')), '')
    if credential.returncode or not password:
        raise ReleaseError('本机 Git 和 GitHub CLI 均未提供可用认证。请运行 gh auth login --hostname github.com。')
    context = _GITHUB_TOKEN.set(password)
    try:
        yield
    finally:
        _GITHUB_TOKEN.reset(context)


def normalize_version(value: str) -> str:
    """接受稳定的三段版本号，并生成统一的 v 前缀 Tag。"""
    value = value.removeprefix('v')
    if not re.fullmatch(r'(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)', value):
        raise ReleaseError('请提供稳定版本号，例如 1.0.29；当前安装验收不支持预发布后缀。')
    return value


def validate_version(target: str, current: str):
    """允许续跑同一未发布版本，但不允许版本倒退。"""
    if tuple(map(int, target.split('.'))) < tuple(map(int, current.split('.'))):
        raise ReleaseError('目标版本低于当前版本，已停止。')


def select_version(root: Path, requested: str | None, *, resume: bool) -> str:
    """省略版本时递增补丁号；复用当前候选版本，避免重复准备使复核失效。"""
    if requested:
        return normalize_version(requested)
    current = normalize_version(json.loads((root / 'apps/desktop/package.json').read_text())['version'])
    path = root / 'tmp/releases' / ('v' + current) / 'state.json'
    state = json.loads(path.read_text()) if path.is_file() else {}
    if state:
        if state.get('version') != current or state.get('tag') != 'v' + current:
            raise ReleaseError('本地候选版本状态不一致，请显式指定版本并核对状态。')
        if resume:
            return current
        if state.get('stage') == 'prepared':
            if state.get('base_commit') != command(root, 'git', 'rev-parse', 'HEAD'):
                raise ReleaseError('候选版本准备后分支已更新，请显式指定目标版本重新检查。')
            return current
        if state.get('stage') != 'complete':
            if state.get('commit'):
                return current
            raise ReleaseError('上次发布状态缺少提交号，请核对本地候选记录。')
    if resume:
        raise ReleaseError('没有找到当前版本的发布状态，请显式指定要续跑的版本号。')
    major, minor, patch = map(int, current.split('.'))
    return f'{major}.{minor}.{patch + 1}'


def repository(root: Path) -> str:
    """从 origin 读取仓库标识，不把带凭据的远端地址写进日志。"""
    remote = command(root, 'git', 'remote', 'get-url', 'origin')
    if remote.startswith('git@github.com:'):
        path = remote.split(':', 1)[1]
    else:
        parsed = urlparse(remote)
        if parsed.hostname != 'github.com':
            raise ReleaseError('origin 必须指向 GitHub；不会向其他服务发送发布请求。')
        path = parsed.path.lstrip('/')
    path = path.removesuffix('.git').rstrip('/')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', path) or any(part in {'.', '..'} for part in path.split('/')):
        raise ReleaseError('无法识别 origin 的仓库标识。')
    return path


def notes_from_commits(commits: list[tuple[str, str]], repo: str) -> str:
    """直接生成可追溯的英文提交清单，中文标题使用提交链接而不是自动翻译。"""
    lines = []
    for sha, title in commits:
        label = title.strip()
        if not label or re.search(r'[\u3400-\u9fff]', label):
            label = f'Change recorded in commit {sha[:8]}'
        label = html.escape(label, quote=False)
        lines.append(f'- {label} ([{sha[:8]}](https://github.com/{repo}/commit/{sha})).')
    return '\n'.join(lines)


def commit_notes(root: Path, repo: str, baseline: str | None, head: str) -> str:
    """列出最新正式发布以来的提交；离线准备时选取已合入的最新稳定 Tag。"""
    if not baseline:
        tags = command(root, 'git', 'tag', '--merged', head, '--sort=-version:refname', '--list', 'v[0-9]*')
        baseline = next((tag for tag in tags.splitlines() if re.fullmatch(r'v\d+\.\d+\.\d+', tag)), None)
    revision = f'refs/tags/{baseline}..{head}' if baseline else head
    commits = []
    for line in command(root, 'git', 'log', '--format=%H%x09%s', revision, '--').splitlines():
        sha, title = line.split('\t', 1)
        commits.append((sha, safe_text(title, root)))
    return notes_from_commits(commits, repo)


def prepare_changelog(source: str, version: str, commits: str, supplied_notes: str = '') -> str:
    """以显式说明更新摘要，未提供时保留手写内容，始终刷新提交列表。"""
    section_pattern = r'^## {}[^\S\n]*\n([\s\S]*?)(?=^## |\Z)'
    current = re.search(section_pattern.format(re.escape(version)), source, re.M)
    unreleased = re.search(section_pattern.format('Unreleased'), source, re.M)
    match = current or unreleased
    notes = match.group(1).strip() if match else ''
    notes = re.sub(r'(?ms)^<!-- release-commits:start -->\n.*?^<!-- release-commits:end -->\n?', '', notes).strip()
    first, separator, rest = notes.partition('\n\n')
    if first.startswith('- Publish all application bundles from the same Git tag.\n') and all(
        re.search(r'\)\)\.$', line) for line in first.splitlines()[1:]
    ):
        notes = rest.strip() if separator else ''
    notes = supplied_notes.strip() or notes
    if commits:
        changes = f'<!-- release-commits:start -->\n### Commits\n\n{commits}\n<!-- release-commits:end -->'
        notes = '\n\n'.join(part for part in (notes, changes) if part)
    if not notes:
        notes = '- Publish all application bundles from the same Git tag.'
    if re.search(r'[\u3400-\u9fff]', notes):
        raise ReleaseError('发布说明必须为非空英文；请填写 CHANGELOG 的 Unreleased 或提供 --notes。')
    section = f'## {version}\n\n{notes}\n\n'
    if not current:
        section = '## Unreleased\n\n' + section
    if match:
        return source[:match.start()] + section + source[match.end():]
    position = source.find('\n## ')
    position = position if position >= 0 else len(source)
    return source[:position].rstrip() + '\n\n' + section + source[position:].lstrip()


def sync_native_versions(root: Path, version: str):
    """统一原生营销版本，仅在版本变化时各递增一次构建号。"""
    android = root / 'apps/android/app/build.gradle'
    data = android.read_text()
    name = re.search(r'\bversionName\s+[\'"]([^\'"]+)[\'"]', data)
    code = re.search(r'\bversionCode\s+(\d+)', data)
    if not name or not code:
        raise ReleaseError('Android 版本字段缺失。')
    if name.group(1) != version:
        number = int(code.group(1)) + 1
        if number > 2100000000:
            raise ReleaseError('Android versionCode 已超出上限。')
        data = data[:name.start(1)] + version + data[name.end(1):]
        data = re.sub(r'\bversionCode\s+\d+', f'versionCode {number}', data, count=1)
    android_data = data
    ios = root / 'apps/ios/WorkStep.xcodeproj/project.pbxproj'
    data = ios.read_text()
    marketing = re.findall(r'"?MARKETING_VERSION"?\s*=\s*"?([^";\s]+)', data)
    builds = re.findall(r'"?CURRENT_PROJECT_VERSION"?\s*=\s*"?(\d+)', data)
    if not marketing or not builds or len(set(marketing)) != 1 or len(set(builds)) != 1:
        raise ReleaseError('iOS 各配置的版本或构建号不一致，不能自动覆盖。')
    if marketing[0] != version:
        data = re.sub(r'("?MARKETING_VERSION"?\s*=\s*"?)[^";\s]+', rf'\g<1>{version}', data)
        data = re.sub(r'("?CURRENT_PROJECT_VERSION"?\s*=\s*"?)\d+', rf'\g<1>{int(builds[0]) + 1}', data)
    generator = root / 'apps/ios/scripts/generate-project.py'
    generator_data = generator.read_text()
    for key, value in [('MARKETING_VERSION', version), ('CURRENT_PROJECT_VERSION', re.search(r'CURRENT_PROJECT_VERSION"?\s*=\s*"?(\d+)', data).group(1))]:
        pattern = rf'("{key}"\s*:\s*")[^"]+(\")'
        if not re.search(pattern, generator_data):
            raise ReleaseError('iOS 工程生成器缺少版本字段。')
        generator_data = re.sub(pattern, rf'\g<1>{value}\g<2>', generator_data)
    android.write_text(android_data)
    ios.write_text(data)
    generator.write_text(generator_data)


def working_snapshot(root: Path) -> str:
    """绑定检查时的源码，避免其他会话的改动混入发版提交。"""
    return source_digest(root, inventory(root))


def validate_application_versions(root: Path, version: str):
    """CI 和本地共同核对九个应用的实际元数据，不修改共享库版本。"""
    for app in ('desktop', 'web', 'gateway-web', 'landing'):
        if json.loads((root / f'apps/{app}/package.json').read_text())['version'] != version:
            raise ReleaseError(f'{app} 版本与 Tag 不一致。')
    for app in ('daemon', 'gateway', 'webrtc-signal'):
        metadata = tomllib.loads((root / f'apps/{app}/pyproject.toml').read_text())['project']
        if metadata['version'] != version:
            raise ReleaseError(f'{app} 版本与 Tag 不一致。')
        lock = root / f'apps/{app}/uv.lock'
        if lock.is_file():
            packages = tomllib.loads(lock.read_text())['package']
            if not any(item['name'] == metadata['name'] and item['version'] == version for item in packages):
                raise ReleaseError(f'{app} 锁文件版本与 Tag 不一致。')
    android = (root / 'apps/android/app/build.gradle').read_text()
    if not re.search(r'\bversionName\s+[\'"]' + re.escape(version) + r'[\'"]', android):
        raise ReleaseError('Android 版本与 Tag 不一致。')
    ios = (root / 'apps/ios/WorkStep.xcodeproj/project.pbxproj').read_text()
    if set(re.findall(r'"?MARKETING_VERSION"?\s*=\s*"?([^";\s]+)', ios)) != {version}:
        raise ReleaseError('iOS 版本与 Tag 不一致。')


def git_snapshot(root: Path, ref: str) -> str:
    """从真实 Git 树读取内容摘要，防止暂存区或提交钩子改动未经检查的源码。"""
    process = subprocess.Popen(['git', 'archive', '--format=tar', ref], cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    hashes = {}
    try:
        with tarfile.open(fileobj=process.stdout, mode='r|') as archive:
            for item in archive:
                if item.issym() or item.islnk():
                    raise ReleaseError('Git 树包含未复核的符号链接。')
                if not item.isfile():
                    continue
                with archive.extractfile(item) as content:
                    hashes[item.name] = hashlib.sha256(content.read()).digest()
        error = process.stderr.read().decode(errors='replace')
        if process.wait():
            raise ReleaseError(safe_text(error, root))
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdout.close()
        process.stderr.close()
    digest = hashlib.sha256()
    for name in sorted(hashes):
        digest.update(name.encode() + b'\0' + hashes[name])
    return digest.hexdigest()


def preflight(root: Path, output: Path, runner=run_sanitized):
    """完整前置检查失败时，禁止进入提交、打 Tag 或推送阶段。"""
    output.mkdir(parents=True, exist_ok=True)
    approved = working_snapshot(root)
    result = runner(['python', 'scripts/release_preflight.py', '--prepare', '--mode', 'full',
                     '--output', output.relative_to(root).as_posix()], cwd=root)
    if result:
        raise ReleaseError(f'自动发布检查未通过。请查看 {output.relative_to(root)}/summary.md。')
    report = json.loads((output / 'report.json').read_text())
    if (report.get('release_ready') is not True or report.get('source_sha256') != approved
            or working_snapshot(root) != approved):
        raise ReleaseError('检查结果未批准当前源码，已停止。')
    return approved


def retention_candidates(releases: list[dict], keep: int, current: str) -> list[str]:
    """只清理最新保留数量以外的公开 Release，绝不删除草稿或 Git Tag。"""
    if not 1 <= keep <= 4:
        raise ReleaseError('公开 Release 保留数量必须在 1 到 4 之间。')
    published = sorted((item for item in releases if not item.get('draft')),
                       key=published_time, reverse=True)
    protected = {item['tag_name'] for item in published[:keep]}
    if current not in protected:
        raise ReleaseError('本版本已不在最新保留范围内，拒绝从旧版本续跑清理。')
    return [item['tag_name'] for item in published[keep:] if item['tag_name'] != current]


def published_time(item: dict) -> str:
    """按 GitHub 的实际公开时间排序，不依赖版本字符串字典序。"""
    return item.get('published_at') or ''


def save_state(path: Path, state: dict):
    """只在忽略的 tmp 下记录 Tag、提交号和执行阶段，不保存凭据。"""
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + '\n')


@contextmanager
def release_lock(root: Path):
    """使用进程退出后自动释放的文件锁，保护分支、版本与 Tag。"""
    path = root / 'tmp/releases/.publish.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.with_name('.publish-lock').exists():
        raise ReleaseError('检测到旧版发布锁。请先查看上一次发布任务的状态。')
    with path.open('a+b') as lock:
        try:
            if os.name == 'nt':
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise ReleaseError('发布正在运行，请查看原任务的进度。') from None
            raise
        yield


def latest_run(root: Path, repo: str, workflow: str, tag: str, sha: str, event: str, *,
               title: str | None = None) -> dict | None:
    """按 Tag 及提交匹配打包任务，或按标题匹配从 main 调度的官网任务。"""
    runs = json.loads(command(root, 'gh', 'run', 'list', '--repo', repo, '--workflow', workflow,
                              '--event', event, '--limit', '50', '--json',
                              'databaseId,headSha,headBranch,displayTitle,status,conclusion,url'))
    if title is None:
        matches = [item for item in runs if item['headSha'] == sha and item.get('headBranch') == tag]
    else:
        matches = [item for item in runs if item.get('headBranch') == 'main' and item.get('displayTitle') == title]
    return max(matches, key=run_id, default=None)


def release_status(root: Path, requested: str | None, *, resume: bool) -> dict:
    """只读查询候选、正式版基线和原 Tag 的 CI 失败步骤。"""
    tag = 'v' + select_version(root, requested, resume=resume)
    repo = repository(root)
    path = root / 'tmp/releases' / tag / 'state.json'
    state = json.loads(path.read_text()) if path.is_file() else {}
    status = {'tag': tag, 'stage': state.get('stage', 'new')}
    with github_auth(root, repo):
        baseline = json.loads(command(root, 'gh', 'release', 'view', '--repo', repo, '--json', 'tagName'))
        status['baseline'] = baseline['tagName']
        if sha := state.get('commit'):
            status['commit'] = sha
            build = latest_run(root, repo, BUILD_WORKFLOW, tag, sha, 'push')
            if build:
                details = json.loads(command(root, 'gh', 'run', 'view', str(build['databaseId']),
                                             '--repo', repo, '--json', 'attempt,jobs'))
                build['attempt'] = details['attempt']
                build['failed_jobs'] = [
                    {'name': job['name'], 'steps': [step['name'] for step in job['steps']
                                                   if step['conclusion'] == 'failure']}
                    for job in details['jobs'] if job['conclusion'] == 'failure'
                ]
            status['build'] = build
    return status


def wait_run(root: Path, repo: str, workflow: str, tag: str, sha: str, event: str, timeout: int, *,
             title: str | None = None) -> int:
    """等待与当前发布源码匹配的工作流执行完成。"""
    deadline = time.monotonic() + timeout
    last = ''
    while time.monotonic() < deadline:
        run = latest_run(root, repo, workflow, tag, sha, event, title=title)
        if run:
            if run['status'] != last:
                print(f"{workflow}: {run['status']} — {run['url']}", flush=True)
                last = run['status']
            if run['status'] == 'completed':
                if run['conclusion'] != 'success':
                    raise ReleaseError(f"{workflow} 执行结果为 {run['conclusion']}：{run['url']}。修复失败原因后续跑当前版本。")
                return run['databaseId']
        time.sleep(10)
    raise ReleaseError('等待 GitHub 工作流超时，再点击发布可继续当前版本。')


def run_id(item: dict) -> int:
    """选择同一不可变源码上最近一次重新运行的任务。"""
    return int(item['databaseId'])


def verify_assets(root: Path, repo: str, tag: str, sha: str, directory: Path):
    """校验完整应用清单及其校验和，防止遗漏某个平台却继续公开。"""
    info = json.loads(command(root, 'gh', 'release', 'view', tag, '--repo', repo, '--json', 'assets,isDraft,url'))
    names = {item['name'] for item in info['assets']}
    if not REQUIRED_ASSETS.issubset(names) or 'SHA256SUMS.txt' not in names:
        raise ReleaseError('GitHub Release 缺少必需应用包或校验和，已停止。')
    command(root, 'gh', 'release', 'download', tag, '--repo', repo, '--dir', str(directory),
            '--pattern', 'WorkStep-release-manifest.json', '--pattern', 'SHA256SUMS.txt', '--clobber')
    manifest_file = directory / 'WorkStep-release-manifest.json'
    manifest = json.loads(manifest_file.read_text())
    sums = {}
    for line in (directory / 'SHA256SUMS.txt').read_text().splitlines():
        match = re.fullmatch(r'([0-9a-f]{64})\s+\*?([^/\\]+)', line)
        if match:
            sums[match.group(2)] = match.group(1)
    if (manifest.get('tag') != tag or manifest.get('source_commit') != sha
            or manifest.get('version') != tag[1:]
            or not REQUIRED_ASSETS.issubset(set(manifest.get('required_assets', [])))
            or not REQUIRED_ASSETS.issubset(sums)
            or sums.get(manifest_file.name) != hashlib.sha256(manifest_file.read_bytes()).hexdigest()):
        raise ReleaseError('Release 清单、源码提交或校验和不一致。')
    return info


def finish(root: Path, repo: str, state: dict, path: Path, args):
    """续跑远端构建、验收、公开和旧版本清理，始终复用原 Tag。"""
    tag, sha = state['tag'], state['commit']
    if state.get('stage') in {'committed', 'branches_pushed'}:
        if command(root, 'git', 'rev-parse', 'dev') != sha:
            raise ReleaseError('发布提交后 dev 已变化，拒绝自动改写分支。')
        merge = path.parent / 'main-merge'
        if command(root, 'git', 'rev-parse', 'main') != sha:
            command(root, 'git', 'worktree', 'add', str(merge), 'main')
            try:
                command(merge, 'git', 'merge', '--ff-only', sha)
            finally:
                command(root, 'git', 'worktree', 'remove', str(merge))
        if command(root, 'git', 'rev-parse', 'main') != sha:
            raise ReleaseError('main 与已检查的发布提交不一致。')
        if state['stage'] == 'committed':
            command(root, 'git', 'push', '--atomic', 'origin', f'{sha}:refs/heads/main', f'{sha}:refs/heads/dev')
            state['stage'] = 'branches_pushed'
            save_state(path, state)
        require_remote_main(root, sha)
        existing = command(root, 'git', 'tag', '--list', tag)
        if not existing:
            command(root, 'git', 'tag', '-a', tag, '-m', tag, 'main')
        elif command(root, 'git', 'rev-parse', tag + '^{}') != sha:
            raise ReleaseError('Tag 已存在且指向其他提交，拒绝覆盖。')
        state['stage'] = 'tagged'
        save_state(path, state)
    if command(root, 'git', 'rev-parse', tag + '^{}') != sha:
        raise ReleaseError('本地 Tag 与发布状态不一致，拒绝移动 Tag。')
    remote = command(root, 'git', 'ls-remote', 'origin', f'refs/tags/{tag}', f'refs/tags/{tag}^{{}}')
    remote_sha = next((line.split()[0] for line in remote.splitlines() if line.endswith('^{}')), '')
    if not remote and state.get('stage') == 'tagged':
        if any(command(root, 'git', 'rev-parse', ref) != sha for ref in ('main', 'dev')):
            raise ReleaseError('推送失败后本地分支已变化；拒绝自动重试。')
        require_remote_main(root, sha)
        command(root, 'git', 'push', 'origin', f'refs/tags/{tag}')
        state['stage'] = 'pushed'
        save_state(path, state)
        remote_sha = sha
    if remote_sha != sha:
        raise ReleaseError('远端 Tag 缺失或不一致；请核对推送结果，不会强行覆盖。')
    if state.get('stage') == 'complete':
        print(f'该版本已经完成：https://github.com/{repo}/releases/tag/{tag}')
        return
    wait_run(root, repo, BUILD_WORKFLOW, tag, sha, 'push', args.timeout)
    verify_assets(root, repo, tag, sha, path.parent)
    if args.draft_only:
        print(f'各应用草稿包已就绪：https://github.com/{repo}/releases/tag/{tag}')
        return
    if not state.get('linux_dispatched'):
        command(root, 'gh', 'workflow', 'run', 'linux-desktop-acceptance.yml', '--repo', repo, '--ref', tag,
                '-f', f'release_tag={tag}', '-f', f'previous_tag={state["baseline"]}')
        state['linux_dispatched'] = True
        save_state(path, state)
    wait_run(root, repo, 'linux-desktop-acceptance.yml', tag, sha, 'workflow_dispatch', args.timeout)
    if not state.get('private'):
        if not state.get('pages_dispatched'):
            command(root, 'gh', 'workflow', 'run', 'pages.yml', '--repo', repo, '--ref', 'main',
                    '-f', f'release_tag={tag}', '-f', f'release_sha={sha}')
            state['pages_dispatched'] = True
            save_state(path, state)
        wait_run(root, repo, 'pages.yml', tag, sha, 'workflow_dispatch', args.timeout, title=f'Pages {tag} ({sha})')
    info = verify_assets(root, repo, tag, sha, path.parent)
    if info['isDraft']:
        command(root, 'gh', 'release', 'edit', tag, '--repo', repo, '--draft=false', '--latest')
    state['stage'] = 'published'
    save_state(path, state)
    pages = json.loads(command(root, 'gh', 'api', '--paginate', '--slurp', f'repos/{repo}/releases?per_page=100'))
    for old in retention_candidates([item for page in pages for item in page], args.keep, tag):
        print(f'清理旧公开 Release：{old}（保留 Git Tag）', flush=True)
        command(root, 'gh', 'release', 'delete', old, '--repo', repo, '--yes')
    state['stage'] = 'complete'
    save_state(path, state)
    print(f'发布完成：https://github.com/{repo}/releases/tag/{tag}')


def require_remote_main(root: Path, sha: str):
    """先确认发布提交已成为远端 main，再允许从本地 main 切发布 Tag。"""
    remote = command(root, 'git', 'ls-remote', 'origin', 'refs/heads/main')
    if not remote or remote.split()[0] != sha:
        raise ReleaseError('远端 main 与发布提交不一致，未创建或推送发布 Tag。')


def publish(args) -> int:
    """检查通过后提交并推送 main，再从 main 创建不可变 Tag 触发打包。"""
    root = args.root.resolve()
    lock = nullcontext() if args.dry_run else release_lock(root)
    with lock:
        return publish_version(args, root)


def publish_version(args, root: Path) -> int:
    """在发布锁内选择候选版本，已提交的候选直接续跑。"""
    version = select_version(root, args.version, resume=args.resume)
    tag = 'v' + version
    current = json.loads((root / 'apps/desktop/package.json').read_text())['version']
    validate_version(version, current)
    repo = repository(root)
    if args.dry_run:
        print(json.dumps({'version': version, 'tag': tag, 'repo': repo, 'mutates': False,
                          'steps': ['sync all app versions and increment native builds once', 'prepare release notes',
                                    'full preflight', 'commit', 'fast-forward main', 'atomic push main/dev',
                                    'verify remote main', 'create tag from main and push tag',
                                    'build all application packages on GitHub', 'Linux and Pages acceptance',
                                    'publish release', f'keep newest {args.keep} public releases']}, indent=2))
        return 0
    directory = root / 'tmp/releases' / tag
    path = directory / 'state.json'
    auth = nullcontext() if args.prepare_only else github_auth(root, repo)
    with auth:
        directory.mkdir(parents=True, exist_ok=True)
        info = {'isPrivate': False}
        if not args.prepare_only:
            info = json.loads(command(root, 'gh', 'repo', 'view', repo, '--json', 'isPrivate'))
        state = json.loads(path.read_text()) if path.is_file() else {}
        if state.get('commit'):
            if args.prepare_only:
                raise ReleaseError('此候选版本已提交，再点击发布可从当前阶段继续。')
            finish(root, repo, state, path, args)
            return 0
        if command(root, 'git', 'branch', '--show-current') != 'dev':
            raise ReleaseError('请从 dev 分支执行；脚本完成后仍停留在 dev。')
        if command(root, 'git', 'status', '--porcelain') and not args.include_worktree:
            raise ReleaseError('工作区有改动。确认包含本批全部 Git 文件时请加 --include-worktree。')
        if not args.prepare_only:
            command(root, 'git', 'fetch', 'origin', '--tags')
        if command(root, 'git', 'tag', '--list', tag):
            raise ReleaseError('Tag 已存在；不会重打或移动，续跑请使用 --resume。')
        head = command(root, 'git', 'rev-parse', 'HEAD')
        for ref in ('main', 'origin/main', 'origin/dev'):
            command(root, 'git', 'merge-base', '--is-ancestor', ref, head)
        baseline = None
        if not args.prepare_only:
            baseline = json.loads(command(root, 'gh', 'release', 'view', '--repo', repo, '--json', 'tagName'))['tagName']
            normalize_version(baseline)
        supplied_notes = safe_text(args.notes.read_text(encoding='utf-8'), root).strip() if args.notes else ''
        if args.notes and not supplied_notes:
            raise ReleaseError('--notes 文件缺少发布说明。')
        changelog = root / 'CHANGELOG.md'
        prepared = prepare_changelog(changelog.read_text(), version, commit_notes(root, repo, baseline, head),
                                     supplied_notes)
        command(root / 'apps/desktop', 'npm', 'version', version, '--no-git-tag-version', '--allow-same-version')
        command(root, 'node', 'scripts/sync-app-version.cjs', '--all-apps')
        sync_native_versions(root, version)
        validate_application_versions(root, version)
        changelog.write_text(prepared)
        command(root, 'node', 'scripts/extract-release-notes.cjs', tag)
        state = {'tag': tag, 'version': version, 'base_commit': head, 'baseline': baseline,
                 'private': info['isPrivate'], 'stage': 'prepared'}
        save_state(path, state)
        if args.prepare_only:
            print(f'版本已准备，未提交或推送。源码摘要：{working_snapshot(root)}')
            return 0
        print(f'{tag} 开始发布前检查，报告目录：{directory.relative_to(root)}/preflight', flush=True)
        approved = preflight(root, directory / 'preflight')
        if command(root, 'git', 'rev-parse', 'HEAD') != head:
            raise ReleaseError('检查期间分支提交发生变化，请重新检查。')
        changed = command(root, 'git', 'diff', '--name-only', 'HEAD', '-z').split('\0')
        changed += command(root, 'git', 'ls-files', '--others', '--exclude-standard', '-z').split('\0')
        changed = sorted({name for name in changed if name and not name.startswith('apps/mobile/')})
        command(root, 'git', 'add', '--all', '--', *changed)
        tree = command(root, 'git', 'write-tree')
        if git_snapshot(root, tree) != approved:
            raise ReleaseError('暂存内容与检查快照不一致，未创建 Tag。')
        command(root, 'git', 'commit', '-m', f'release: {tag}')
        sha = command(root, 'git', 'rev-parse', 'HEAD')
        if git_snapshot(root, sha) != approved or command(root, 'git', 'rev-parse', 'HEAD^') != head:
            raise ReleaseError('提交钩子或并行操作改变了内容，未推送。')
        state.update({'commit': sha, 'stage': 'committed'})
        save_state(path, state)
        finish(root, repo, state, path, args)
    return 0


def main() -> int:
    """省略版本时自动递增补丁号；所有发布都必须通过完整前置检查。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('version', nargs='?', help='Release version; omitted increments the patch version')
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--include-worktree', action='store_true')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--dry-run', action='store_true')
    modes.add_argument('--prepare-only', action='store_true')
    modes.add_argument('--status', action='store_true', help='Show the current candidate and GitHub build status')
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--draft-only', action='store_true')
    parser.add_argument('--notes', type=Path)
    parser.add_argument('--keep', type=int, default=4)
    parser.add_argument('--timeout', type=int, default=10800)
    args = parser.parse_args()
    if not 1 <= args.keep <= 4 or args.timeout < 1:
        parser.error('--keep must be between 1 and 4; --timeout must be positive')
    try:
        if args.status:
            status = release_status(args.root.resolve(), args.version, resume=args.resume)
            print(json.dumps(status, ensure_ascii=False, indent=2))
            return 0
        return publish(args)
    except (ReleaseError, OSError, ValueError, KeyError) as exc:
        print('发布未完成：' + safe_text(str(exc), args.root), flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
