"""一键发布必须先检查、保持 Tag 不可变，并且能够安全续跑。"""

import hashlib
import io
import json
from argparse import Namespace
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

    def test_changelog_uses_english_commits_without_an_llm(self):
        """中文提交保留可追溯链接，不能生成不合规范的中文发布正文。"""
        body = release.notes_from_commits([('a' * 40, 'Fix streaming'), ('b' * 40, '修复聊天')], 'owner/repo')
        self.assertIn('Fix streaming', body)
        self.assertNotIn('修复聊天', body)
        self.assertIn('b' * 40, body)
        updated = release.prepare_changelog((self.root / 'CHANGELOG.md').read_text(), '1.0.29', body)
        self.assertEqual(updated.count('## 1.0.29\n'), 1)
        self.assertEqual(release.prepare_changelog(updated, '1.0.29', body), updated)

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

    def test_native_validation_does_not_partially_write(self):
        """iOS 配置不一致时，Android 的构建号也不能被提前增加。"""
        original = "versionCode 91\nversionName '1.0.90'\n"
        self.write('apps/android/app/build.gradle', original)
        self.write('apps/ios/WorkStep.xcodeproj/project.pbxproj', 'MARKETING_VERSION = 1.0.0;\nMARKETING_VERSION = 1.0.1;')
        with self.assertRaises(release.ReleaseError):
            release.sync_native_versions(self.root, '1.0.29')
        self.assertEqual((self.root / 'apps/android/app/build.gradle').read_text(), original)

    def test_checked_git_tree_matches_source_hash(self):
        """真正提交的树必须与审核过的内容相同，包括人工复核记录。"""
        self.write('.github/release-review.json', '{"reviewer":"Maintainer"}')
        self.git('add', '.')
        tree = self.git('write-tree')
        digest, review = release.git_snapshot(self.root, tree)
        self.assertEqual(digest, release.working_snapshot(self.root)[0])
        self.assertEqual(review, hashlib.sha256(b'{"reviewer":"Maintainer"}').hexdigest())
        self.write('apps/desktop/package.json', '{"version":"9.9.9"}')
        self.assertNotEqual(digest, release.working_snapshot(self.root)[0])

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

    def test_prepare_candidate_is_local_and_idempotent(self):
        """真实运行版本准备两次，无须认证，不提交或改 Tag，并保持全部应用一致。"""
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

    def test_review_record_cannot_change_during_preflight(self):
        """检查源码时也绑定人工记录本身，避免扫描期间替换批准内容。"""
        self.write('.github/release-review.json', '{"reviewer":"Maintainer"}')
        output = self.root / 'tmp/audit'
        digest = release.working_snapshot(self.root)[0]

        def runner(_command, **_kwargs):
            """模拟工具报告通过，但复核记录被另一进程改写。"""
            (output / 'report.json').write_text(json.dumps({'release_ready': True, 'source_sha256': digest}))
            self.write('.github/release-review.json', '{"reviewer":"Changed"}')
            return 0

        with self.assertRaises(release.ReleaseError):
            release.preflight(self.root, output, runner=runner)

    def test_main_is_pushed_before_tag_is_created(self):
        """使用本地裸仓库验证发布顺序：先远端 main，再基于 main 切 Tag。"""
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
        state = {'tag': 'v1.0.29', 'commit': sha, 'stage': 'committed'}
        path = self.root / 'tmp/state.json'
        real_command = release.command

        def checked_command(root, *args):
            """切 Tag 的瞬间检查 main 已推送，且显式以 main 为标签来源。"""
            if args[:3] == ('git', 'tag', '-a'):
                self.assertEqual(args[-1], 'main')
                self.assertEqual(self.git('ls-remote', 'origin', 'refs/heads/main').split()[0], sha)
            return real_command(root, *args)

        with patch.object(release, 'command', side_effect=checked_command), \
                patch.object(release, 'wait_run', return_value=1), \
                patch.object(release, 'verify_assets', return_value={}), patch('sys.stdout', new_callable=io.StringIO):
            release.finish(self.root, 'owner/repo', state, path, Namespace(timeout=1, draft_only=True))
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


if __name__ == '__main__':
    unittest.main()
