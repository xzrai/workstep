"""一键发布必须先检查、保持 Tag 不可变，并且能够安全续跑。"""

import hashlib
import io
import json
import os
from argparse import Namespace
from contextlib import nullcontext
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import release
import release_privacy


class ReleaseCommandTests(unittest.TestCase):
    def setUp(self):
        """准备不连接 GitHub 的隔离 Git 仓库。"""
        temporary = Path(__file__).resolve().parents[2] / 'tmp/release-tests'
        temporary.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=temporary)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.git('init', '-b', 'dev')
        self.git('config', 'user.email', 'release@example.org')
        self.git('config', 'user.name', 'Release test')
        self.write('apps/desktop/package.json', '{"version":"1.0.28"}\n')
        self.write('CHANGELOG.md', '# Changelog\n\n## Unreleased\n\n## 1.0.28\n\n- Previous release.\n')
        self.write('.gitignore', '/tmp/\n')
        self.git('add', '.')
        self.git('commit', '-m', 'Initial release source')

    def git(self, *args):
        """仅对临时仓库执行 Git 操作。"""
        return subprocess.check_output(['git', *args], cwd=self.root, stderr=subprocess.DEVNULL).decode().strip()

    def write(self, path, text):
        """写入独立样例文件。"""
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def test_versions_are_normalized_and_downgrades_rejected(self):
        """只接受明确的稳定版本，不隐式降级或重用旧版。"""
        self.assertEqual(release.normalize_version('v1.0.29'), '1.0.29')
        for value in ['1.0', '1.0.29;echo bad', '../v1.0.29', '1.0.29-beta']:
            with self.assertRaises(release.ReleaseError):
                release.normalize_version(value)
        with self.assertRaises(release.ReleaseError):
            release.validate_version('1.0.27', '1.0.28')

    def test_omitted_version_increments_patch_and_reuses_prepared_candidate(self):
        """未填版本自动加一，已有候选版本重复运行时保持原号。"""
        self.assertEqual(release.select_version(self.root, None, resume=False), '1.0.29')
        self.write('apps/desktop/package.json', '{"version":"1.0.29"}\n')
        self.write('tmp/releases/v1.0.29/state.json', json.dumps({
            'tag': 'v1.0.29', 'version': '1.0.29', 'stage': 'prepared', 'base_commit': self.git('rev-parse', 'HEAD')}))
        self.assertEqual(release.select_version(self.root, None, resume=False), '1.0.29')
        self.assertEqual(release.select_version(self.root, '1.1.0', resume=False), '1.1.0')

    def test_omitted_version_resumes_an_unfinished_release(self):
        """重复点击同一个按钮应续跑已提交版本，发布完成后才自动加一。"""
        self.write('apps/desktop/package.json', '{"version":"1.0.29"}\n')
        state = {'tag': 'v1.0.29', 'version': '1.0.29', 'commit': self.git('rev-parse', 'HEAD')}
        for stage in ('committed', 'branches_pushed', 'tagged', 'pushed', 'published'):
            self.write('tmp/releases/v1.0.29/state.json', json.dumps({**state, 'stage': stage}))
            self.assertEqual(release.select_version(self.root, None, resume=False), '1.0.29')
        self.write('tmp/releases/v1.0.29/state.json', json.dumps({**state, 'stage': 'complete'}))
        self.assertEqual(release.select_version(self.root, None, resume=False), '1.0.30')

    def test_release_button_resumes_without_preparing_or_rechecking_the_candidate(self):
        """模拟快捷按钮重跑；已提交的版本直接进入现有续跑链路。"""
        self.git('remote', 'add', 'origin', 'https://github.com/owner/repo.git')
        self.write('apps/desktop/package.json', '{"version":"1.0.29"}\n')
        state = {'tag': 'v1.0.29', 'version': '1.0.29', 'commit': self.git('rev-parse', 'HEAD'), 'stage': 'pushed'}
        path = self.root / 'tmp/releases/v1.0.29/state.json'
        self.write(path.relative_to(self.root), json.dumps(state))
        args = Namespace(root=self.root, version=None, dry_run=False, prepare_only=False, resume=False)
        with patch.object(release, 'github_auth', return_value=nullcontext()), patch.object(
            release, 'command', side_effect=['https://github.com/owner/repo.git', '{"isPrivate":false}'],
        ), patch.object(release, 'preflight') as audit, patch.object(release, 'finish') as finish:
            self.assertEqual(release.publish(args), 0)
        finish.assert_called_once_with(self.root, 'owner/repo', state, path, args)
        audit.assert_not_called()

    def test_status_reports_failed_candidate_run_without_changing_checkout(self):
        """排查只查询原 Tag 和精确提交，忽略同名 Tag 的其他提交。"""
        self.git('remote', 'add', 'origin', 'https://github.com/owner/repo.git')
        self.write('apps/desktop/package.json', '{"version":"1.0.29"}\n')
        sha = self.git('rev-parse', 'HEAD')
        self.write('tmp/releases/v1.0.29/state.json', json.dumps({
            'version': '1.0.29', 'tag': 'v1.0.29', 'commit': sha, 'stage': 'pushed',
        }))
        run = {'databaseId': 12, 'headBranch': 'v1.0.29', 'headSha': sha, 'status': 'completed',
               'conclusion': 'failure', 'url': 'https://example.test/run'}
        before = self.git('status', '--porcelain')
        real_command = release.command

        def local_command(root, *argv):
            """为真实候选查询提供隔离的 GitHub 运行记录。"""
            if argv[:3] == ('gh', 'release', 'view'):
                return '{"tagName":"v1.0.28"}'
            if argv[:3] == ('gh', 'run', 'list'):
                return json.dumps([run, {**run, 'databaseId': 13, 'headSha': 'another-sha'}])
            if argv[:3] == ('gh', 'run', 'view'):
                self.assertEqual(argv[3], '12')
                return json.dumps({'attempt': 1, 'jobs': [{'name': 'validate', 'conclusion': 'failure',
                                   'steps': [{'name': 'Release preflight gate', 'conclusion': 'failure'}]}]})
            return real_command(root, *argv)

        with patch.object(release, 'github_auth', return_value=nullcontext()), patch.object(
            release, 'command', side_effect=local_command,
        ):
            status = release.release_status(self.root, None, resume=False)
        self.assertEqual(status['baseline'], 'v1.0.28')
        self.assertEqual(status['stage'], 'pushed')
        self.assertEqual(status['build']['conclusion'], 'failure')
        self.assertEqual(status['build']['failed_jobs'], [{'name': 'validate', 'steps': ['Release preflight gate']}])
        self.assertEqual(self.git('status', '--porcelain'), before)
        self.assertEqual(self.git('tag', '--list'), '')

    def test_status_reports_new_candidate_and_latest_public_baseline(self):
        """新版本排查返回可用于整理说明的正式发布基线。"""
        self.git('remote', 'add', 'origin', 'https://github.com/owner/repo.git')
        responses = ['https://github.com/owner/repo.git', '{"tagName":"v1.0.27"}']
        with patch.object(release, 'github_auth', return_value=nullcontext()), patch.object(
            release, 'command', side_effect=responses,
        ):
            status = release.release_status(self.root, None, resume=False)
        self.assertEqual(status, {'tag': 'v1.0.29', 'stage': 'new', 'baseline': 'v1.0.27'})

    def test_explicit_release_notes_replace_an_existing_summary(self):
        """明确提供的新说明覆盖旧摘要，自动提交清单仍会追加。"""
        original = '# Changelog\n\n## Unreleased\n\n- Previous summary.\n'
        updated = release.prepare_changelog(original, '1.0.29', '- Commit link', '- New user-facing summary.')
        self.assertIn('- New user-facing summary.', updated)
        self.assertNotIn('- Previous summary.', updated)
        self.assertIn('- Commit link', updated)

    def test_release_lock_rejects_overlap_and_releases_after_exit(self):
        """另一次执行必须等现有进程持有的锁释放。"""
        with release.release_lock(self.root):
            with self.assertRaisesRegex(release.ReleaseError, '发布正在运行'):
                with release.release_lock(self.root):
                    self.fail('unexpected concurrent release')
        with release.release_lock(self.root):
            pass

    def test_interrupted_release_does_not_leave_an_active_lock(self):
        """发布进程被强制终止后，操作系统应释放锁。"""
        script = (
            "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
            "from release import release_lock; "
            "lock = release_lock(Path(sys.argv[2])); lock.__enter__(); "
            "print('locked', flush=True); sys.stdin.read()"
        )
        with subprocess.Popen(
            [sys.executable, '-c', script, str(Path(release.__file__).parent), str(self.root)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        ) as child:
            try:
                self.assertEqual(child.stdout.readline().strip(), 'locked')
                with self.assertRaisesRegex(release.ReleaseError, '发布正在运行'):
                    with release.release_lock(self.root):
                        self.fail('unexpected concurrent release')
            finally:
                child.kill()
                child.wait(timeout=5)
        with release.release_lock(self.root):
            pass

    def test_changelog_uses_english_commits_without_an_llm(self):
        """中文提交保留可追溯链接，不能生成不合规范的中文发布正文。"""
        body = release.notes_from_commits([('a' * 40, 'Fix streaming'), ('b' * 40, '修复聊天')], 'owner/repo')
        self.assertIn('Fix streaming', body)
        self.assertNotIn('修复聊天', body)
        self.assertIn('b' * 40, body)
        updated = release.prepare_changelog((self.root / 'CHANGELOG.md').read_text(), '1.0.29', body)
        self.assertEqual(updated.count('## 1.0.29\n'), 1)
        self.assertEqual(release.prepare_changelog(updated, '1.0.29', body), updated)

    def test_release_notes_list_commits_after_previous_tag_and_preserve_manual_text(self):
        """上一版本的提交不重复列出，更新提交列表时保留手写说明。"""
        self.git('tag', 'v1.0.28')
        self.git('commit', '--allow-empty', '-m', 'Fix connection recovery')
        body = release.commit_notes(self.root, 'owner/repo', 'v1.0.28', 'HEAD')
        self.assertIn('Fix connection recovery', body)
        self.assertNotIn('Initial release source', body)
        original = '# Changelog\n\n## Unreleased\n\n- Handwritten notes.\n'
        prepared = release.prepare_changelog(original, '1.0.29', body)
        self.assertIn('- Handwritten notes.', prepared)
        self.assertIn('Fix connection recovery', prepared)
        self.assertEqual(prepared, release.prepare_changelog(prepared, '1.0.29', body))
        revised = release.prepare_changelog(prepared, '1.0.29', '- New commit link')
        self.assertIn('- Handwritten notes.', revised)
        self.assertIn('- New commit link', revised)
        self.assertNotIn('Fix connection recovery', revised)

    def test_native_versions_only_advance_build_numbers_once(self):
        """重复准备同一版本不能重复增加 Android 和 iOS 构建号。"""
        self.write('apps/android/app/build.gradle', "versionCode 91\nversionName '1.0.90'\n")
        self.write('apps/ios/WorkStep.xcodeproj/project.pbxproj', 'MARKETING_VERSION = 0.1.2;\nCURRENT_PROJECT_VERSION = 3;\n' * 2)
        self.write('apps/ios/scripts/generate-project.py', 'settings = {"MARKETING_VERSION": "0.1.2", "CURRENT_PROJECT_VERSION": "3"}\n')
        release.sync_native_versions(self.root, '1.0.29')
        first = (self.root / 'apps/android/app/build.gradle').read_text()
        release.sync_native_versions(self.root, '1.0.29')
        self.assertEqual((self.root / 'apps/android/app/build.gradle').read_text(), first)
        self.assertIn('versionCode 92', first)
        self.assertIn('CURRENT_PROJECT_VERSION = 4;', (self.root / 'apps/ios/WorkStep.xcodeproj/project.pbxproj').read_text())
        self.assertIn('"CURRENT_PROJECT_VERSION": "4"', (self.root / 'apps/ios/scripts/generate-project.py').read_text())

    def test_privacy_redacts_paths_credentials_and_nested_values(self):
        """使用合成凭据验证脱敏，不读取或打印真实密钥。"""
        token = 'fixture-' + 'credential-value'
        release_privacy.environment_secrets.cache_clear()
        self.addCleanup(release_privacy.environment_secrets.cache_clear)
        with patch.dict('os.environ', {'FIXTURE_API_KEY': token}):
            value = release_privacy.safe_structure({'log': [str(self.root), str(Path.home()), token,
                                                       'https://user:password@example.org/repo']}, self.root)
        serialized = json.dumps(value)
        for forbidden in (str(self.root), str(Path.home()), token, 'user:password'):
            self.assertNotIn(forbidden, serialized)
        self.assertIn('<repo>', serialized)

    def test_github_auth_reuses_git_helper_only_for_gh(self):
        """缺少 gh 登录时使用目标仓库的 Git 凭据，向其他子进程隔离凭据。"""
        token = 'fixture-' + 'git-helper-token'
        failure = subprocess.CompletedProcess([], 1, '', f'error {token}')
        with patch.dict(os.environ, {}, clear=True), patch.object(release.subprocess, 'run', side_effect=[
            failure, subprocess.CompletedProcess([], 0, f'username=fixture\npassword={token}\n', ''),
            failure, subprocess.CompletedProcess([], 0, 'ok', ''),
        ]) as run:
            with release.github_auth(self.root, 'owner/repo'):
                with self.assertRaises(release.ReleaseError) as error:
                    release.command(self.root, 'gh', 'api', 'repos/owner/repo')
                self.assertNotIn(token, str(error.exception))
                self.assertNotIn('GH_TOKEN', os.environ)
            release.command(self.root, 'gh', 'api', 'repos/owner/repo')
        probe, helper, gh, after = run.call_args_list
        self.assertEqual(probe.args[0], ['gh', 'auth', 'status', '--hostname', 'github.com', '--active'])
        self.assertEqual(helper.args[0], ['git', 'credential', 'fill'])
        self.assertEqual(helper.kwargs['input'], 'url=https://github.com/owner/repo.git\n\n')
        self.assertEqual(helper.kwargs['env']['GIT_TERMINAL_PROMPT'], '0')
        self.assertEqual(gh.kwargs['env']['GH_TOKEN'], token)
        self.assertNotIn('GH_TOKEN', after.kwargs['env'])

    def test_github_auth_keeps_existing_gh_authentication(self):
        """GitHub CLI 已登录时不调用 Git 凭据助手。"""
        with patch.object(release.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')) as run:
            with release.github_auth(self.root, 'owner/repo'):
                pass
        self.assertEqual(run.call_count, 1)

    def test_native_validation_does_not_partially_write(self):
        """iOS 配置不一致时，Android 的构建号也不能被提前增加。"""
        original = "versionCode 91\nversionName '1.0.90'\n"
        self.write('apps/android/app/build.gradle', original)
        self.write('apps/ios/WorkStep.xcodeproj/project.pbxproj', 'MARKETING_VERSION = 1.0.0;\nMARKETING_VERSION = 1.0.1;')
        with self.assertRaises(release.ReleaseError):
            release.sync_native_versions(self.root, '1.0.29')
        self.assertEqual((self.root / 'apps/android/app/build.gradle').read_text(), original)

    def test_checked_git_tree_matches_source_hash(self):
        """真正提交的树必须与自动检查覆盖的内容相同。"""
        self.write('app.txt', 'release source')
        self.git('add', '.')
        tree = self.git('write-tree')
        digest = release.git_snapshot(self.root, tree)
        self.assertEqual(digest, release.working_snapshot(self.root))
        self.write('apps/desktop/package.json', '{"version":"9.9.9"}')
        self.assertNotEqual(digest, release.working_snapshot(self.root))

    def test_retention_never_deletes_drafts_or_newest_versions(self):
        """默认保留四个正式版本，不清理其他正在构建的草稿。"""
        releases = [{'tag_name': f'v1.0.{i}', 'published_at': f'2026-12-{i:02d}T00:00:00Z', 'draft': False} for i in range(1, 7)]
        releases.append({'tag_name': 'v9.0.0', 'published_at': None, 'draft': True})
        self.assertEqual(release.retention_candidates(releases, 4, 'v1.0.6'), ['v1.0.2', 'v1.0.1'])
        with self.assertRaises(release.ReleaseError):
            release.retention_candidates(releases, 4, 'v1.0.1')
        with self.assertRaises(release.ReleaseError):
            release.retention_candidates(releases, 5, 'v1.0.6')

    def test_manifest_must_match_commit_assets_and_checksum(self):
        """附件齐全仍须匹配目标提交与清单内容摘要。"""
        output = self.root / 'tmp/release'
        output.mkdir(parents=True)
        manifest = {'tag': 'v1.0.29', 'version': '1.0.29', 'source_commit': 'a' * 40,
                    'required_assets': sorted(release.REQUIRED_ASSETS)}
        file = output / 'WorkStep-release-manifest.json'
        file.write_text(json.dumps(manifest))
        sums = {name: '0' * 64 for name in release.REQUIRED_ASSETS}
        sums[file.name] = hashlib.sha256(file.read_bytes()).hexdigest()
        (output / 'SHA256SUMS.txt').write_text('\n'.join(f'{digest}  {name}' for name, digest in sums.items()))
        info = {'assets': [{'name': name} for name in release.REQUIRED_ASSETS | {'SHA256SUMS.txt'}], 'isDraft': True}
        with patch.object(release, 'command', side_effect=[json.dumps(info), '']):
            self.assertTrue(release.verify_assets(self.root, 'owner/repo', 'v1.0.29', 'a' * 40, output)['isDraft'])
        file.write_text(json.dumps({**manifest, 'source_commit': 'b' * 40}))
        with patch.object(release, 'command', side_effect=[json.dumps(info), '']):
            with self.assertRaises(release.ReleaseError):
                release.verify_assets(self.root, 'owner/repo', 'v1.0.29', 'a' * 40, output)

    def test_failed_checks_cannot_reach_commit_or_tag(self):
        """前置检查失败时只保留本地准备结果，不提交或推送。"""
        calls = []

        def runner(command, **_kwargs):
            """模拟失败的检查进程。"""
            calls.append(command)
            return 1

        with self.assertRaises(release.ReleaseError):
            release.preflight(self.root, self.root / 'tmp/report', runner=runner)
        self.assertEqual(len(calls), 1)
        self.assertFalse(any('commit' in call or 'push' in call or 'tag' in call for call in calls))

    def test_prepare_candidate_then_publish_without_local_review_file(self):
        """准备版本可重复执行，实际发布直接运行自动检查并提交候选。"""
        self.git('remote', 'add', 'origin', 'https://github.com/owner/repo.git')
        self.git('branch', 'main')
        for ref in ('origin/main', 'origin/dev'):
            self.git('update-ref', 'refs/remotes/' + ref, 'HEAD')
        for app in ('web', 'gateway-web', 'landing'):
            self.write(f'apps/{app}/package.json', '{"version":"0.1.0"}\n')
        for app, name in [('daemon', 'workstep-daemon'), ('gateway', 'workstep-gateway'), ('webrtc-signal', 'workstep-webrtc-signal-server')]:
            self.write(f'apps/{app}/pyproject.toml', f'[project]\nname = "{name}"\nversion = "0.1.0"\n')
            self.write(f'apps/{app}/uv.lock', f'[[package]]\nname = "{name}"\nversion = "0.1.0"\n')
        self.write('apps/android/app/build.gradle', "versionCode 91\nversionName '1.0.90'\n")
        self.write('apps/ios/WorkStep.xcodeproj/project.pbxproj', 'MARKETING_VERSION = 0.1.2;\nCURRENT_PROJECT_VERSION = 3;\n')
        self.write('apps/ios/scripts/generate-project.py', 'settings = {"MARKETING_VERSION": "0.1.2", "CURRENT_PROJECT_VERSION": "3"}\n')
        for name in ('sync-app-version.cjs', 'extract-release-notes.cjs'):
            destination = self.root / 'scripts' / name
            destination.parent.mkdir(exist_ok=True)
            shutil.copy2(Path(__file__).resolve().parents[1] / name, destination)
        args = Namespace(root=self.root, version='1.0.29', dry_run=False, prepare_only=True, include_worktree=True,
                         resume=False, notes=None, keep=4, timeout=1, draft_only=False)
        head = self.git('rev-parse', 'HEAD')
        with patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(release.publish(args), 0)
            first = release.working_snapshot(self.root)
            args.version = None
            self.assertEqual(release.publish(args), 0)
        self.assertEqual(release.working_snapshot(self.root), first)
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual(self.git('tag', '--list'), '')
        release.validate_application_versions(self.root, '1.0.29')

        self.git('tag', 'v1.0.28', head)
        real_command = release.command

        def local_command(root, *argv):
            """模拟 GitHub 只读查询，版本准备和候选提交使用真实 Git。"""
            if argv[:3] == ('git', 'fetch', 'origin'):
                return ''
            if argv[:3] == ('gh', 'repo', 'view'):
                return '{"isPrivate":false}'
            if argv[:3] == ('gh', 'release', 'view'):
                return '{"tagName":"v1.0.28"}'
            return real_command(root, *argv)

        args.prepare_only = False
        with patch.object(release, 'github_auth', return_value=nullcontext()), patch.object(
            release, 'command', side_effect=local_command,
        ), patch.object(release, 'preflight', side_effect=lambda root, _output: release.working_snapshot(root)) as audit, \
                patch.object(release, 'finish') as finish, patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(release.publish(args), 0)
        audit.assert_called_once()
        finish.assert_called_once()
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'release: v1.0.29')

    def test_source_cannot_change_during_preflight(self):
        """本地预检报告通过后，发布仍须核对同一份源码。"""
        self.write('app.txt', 'original')
        output = self.root / 'tmp/audit'
        digest = release.working_snapshot(self.root)

        def runner(_command, **_kwargs):
            """模拟工具报告通过，但源码被另一进程改写。"""
            (output / 'report.json').write_text(json.dumps({'release_ready': True, 'source_sha256': digest}))
            self.write('app.txt', 'changed')
            return 0

        with self.assertRaises(release.ReleaseError):
            release.preflight(self.root, output, runner=runner)

    def test_main_is_pushed_before_tag_is_created_and_release_is_published(self):
        """使用本地裸仓库和模拟 GitHub 验证分支、Tag、验收、公开及清理的顺序。"""
        remote = self.root / 'tmp/origin.git'
        remote.parent.mkdir()
        self.git('init', '--bare', str(remote))
        self.git('remote', 'add', 'origin', str(remote))
        self.git('branch', 'main')
        self.git('push', 'origin', 'main', 'dev')
        self.write('release.txt', 'Release candidate\n')
        self.git('add', 'release.txt')
        self.git('commit', '-m', 'Release candidate')
        sha = self.git('rev-parse', 'HEAD')
        state = {'tag': 'v1.0.29', 'commit': sha, 'stage': 'committed', 'baseline': 'v1.0.28'}
        path = self.root / 'tmp/state.json'
        real_command = release.command
        steps = []

        def checked_command(root, *args):
            """切 Tag 的瞬间检查 main 已推送，且显式以 main 为标签来源。"""
            if args[:3] == ('git', 'tag', '-a'):
                self.assertEqual(args[-1], 'main')
                self.assertEqual(self.git('ls-remote', 'origin', 'refs/heads/main').split()[0], sha)
                steps.append('tag')
            if args[:3] == ('gh', 'workflow', 'run'):
                if args[3] == 'pages.yml':
                    self.assertEqual(args[6:], ('--ref', 'main', '-f', 'release_tag=v1.0.29', '-f', f'release_sha={sha}'))
                steps.append('dispatch')
                return ''
            if args[:3] == ('gh', 'release', 'edit'):
                steps.append('public')
                return ''
            if args[:2] == ('gh', 'api'):
                return json.dumps([[{'tag_name': f'v1.0.{number}', 'draft': False,
                                     'published_at': f'2026-12-{number:02d}T00:00:00Z'}
                                    for number in range(25, 30)]])
            if args[:3] == ('gh', 'release', 'delete'):
                steps.append(('delete', args[3]))
                return ''
            return real_command(root, *args)

        def completed_run(_root, _repo, workflow, _tag, _sha, event, _timeout, *, title=None):
            """工作流验收入口只能读取已经推送的同一个 Tag。"""
            self.assertEqual(self.git('ls-remote', 'origin', 'refs/tags/v1.0.29^{}').split()[0], sha)
            if workflow == 'pages.yml':
                self.assertEqual(event, 'workflow_dispatch')
                self.assertEqual(title, f'Pages v1.0.29 ({sha})')
            steps.append(workflow)
            return 1

        def verified_assets(*_args):
            """通过制品校验后才能公开构建完成的草稿。"""
            steps.append('assets')
            return {'isDraft': True}

        with patch.object(release, 'command', side_effect=checked_command), \
                patch.object(release, 'wait_run', side_effect=completed_run), \
                patch.object(release, 'verify_assets', side_effect=verified_assets), patch('sys.stdout', new_callable=io.StringIO):
            release.finish(self.root, 'owner/repo', state, path, Namespace(timeout=1, draft_only=False, keep=4))
        self.assertEqual(steps, ['tag', release.BUILD_WORKFLOW, 'assets', 'dispatch', 'linux-desktop-acceptance.yml',
                                 'dispatch', 'pages.yml', 'assets', 'public', ('delete', 'v1.0.25')])
        self.assertEqual(json.loads(path.read_text())['stage'], 'complete')
        self.assertTrue(json.loads(path.read_text())['pages_dispatched'])
        self.assertEqual(self.git('rev-parse', 'main'), sha)
        self.assertEqual(self.git('rev-parse', 'v1.0.29^{}'), sha)
        self.assertEqual(self.git('ls-remote', 'origin', 'refs/tags/v1.0.29^{}').split()[0], sha)

    def test_main_push_failure_prevents_tag_creation(self):
        """main 推送被拒绝时，不能留下本地或远端发布 Tag。"""
        remote = self.root / 'tmp/origin.git'
        remote.parent.mkdir()
        self.git('init', '--bare', str(remote))
        self.git('remote', 'add', 'origin', str(remote))
        self.git('branch', 'main')
        hook = remote / 'hooks/pre-receive'
        hook.write_text('#!/bin/sh\nexit 1\n')
        hook.chmod(0o755)
        state = {'tag': 'v1.0.29', 'commit': self.git('rev-parse', 'HEAD'), 'stage': 'committed'}
        with self.assertRaises(release.ReleaseError):
            release.finish(self.root, 'owner/repo', state, self.root / 'tmp/state.json', Namespace(timeout=1, draft_only=True))
        self.assertEqual(self.git('tag', '--list'), '')

    def test_pages_wait_matches_main_dispatch_of_the_exact_release_source(self):
        """官网工作流的运行提交可以晚于发布 Tag，通过标题核对实际发布源码。"""
        title = 'Pages v1.0.29 (release-sha)'
        runs = [
            {'databaseId': 11, 'headBranch': 'main', 'displayTitle': 'Pages v1.0.29 (other-sha)'},
            {'databaseId': 12, 'headBranch': 'other', 'displayTitle': title},
            {'databaseId': 13, 'headBranch': 'main', 'headSha': 'newer-main', 'displayTitle': title,
             'status': 'completed', 'conclusion': 'success', 'url': 'https://example.test/run'},
        ]
        with patch.object(release, 'command', return_value=json.dumps(runs)), patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(release.wait_run(
                self.root, 'owner/repo', 'pages.yml', 'v1.0.29', 'release-sha', 'workflow_dispatch', 1, title=title,
            ), 13)


if __name__ == '__main__':
    unittest.main()
