"""Reviewed documentation must not hide later credential additions."""
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('check_secrets', ROOT / 'scripts/check_secrets.py')
scanner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scanner)
ROLE = 'apps/daemon/data/role-center/roles/agency-367eccc119495783b1e97dc108c4b3ea.json'


class ReviewedDocumentationTests(unittest.TestCase):
    def test_aws_access_key_requires_a_complete_identifier(self):
        candidate = 'AK' + 'IA' + 'A' * 16
        for text in [candidate, f'key="{candidate}"', f'\n{candidate}\n']:
            self.assertIn('AWS access key', scanner.matching_kinds(text))
        self.assertNotIn('AWS access key', scanner.matching_kinds('base64' + candidate + 'moredata'))

    def test_git_history_regex_keeps_aws_detection(self):
        candidate = 'AS' + 'IA' + 'B' * 16
        # The history scan uses a POSIX ERE, unlike Python's regex engine.
        result = subprocess.run(['grep', '-E', scanner.COMBINED], input=candidate,
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0)

    def test_reviewed_role_contains_only_documentation_markers(self):
        content = (ROOT / ROLE).read_text(encoding='utf-8')
        self.assertEqual(scanner.matching_kinds(content), ['private key'])
        self.assertEqual(scanner.unreviewed_kinds(ROLE, content), [])

    def test_same_documentation_elsewhere_is_not_exempt(self):
        content = (ROOT / ROLE).read_text(encoding='utf-8')
        self.assertEqual(scanner.unreviewed_kinds('another.json', content), ['private key'])

    def test_changed_role_is_scanned_again(self):
        content = (ROOT / ROLE).read_text(encoding='utf-8') + '\n'
        self.assertEqual(scanner.unreviewed_kinds(ROLE, content), ['private key'])

    def test_added_credential_is_not_exempt(self):
        content = (ROOT / ROLE).read_text(encoding='utf-8') + 'gh' + 'p_' + 'x' * 36
        self.assertIn('GitHub token', scanner.unreviewed_kinds(ROLE, content))

    def test_private_key_markers_remain_detected_by_default(self):
        header = '-' * 5 + 'BEGIN PRIVATE KEY' + '-' * 5
        self.assertEqual(scanner.unreviewed_kinds('credential.pem', header), ['private key'])

    def test_history_matches_git_grep_with_exact_content_review(self):
        """核对跨分支历史、文件类型和同一内容在不同路径下的复核结果。"""
        temporary = ROOT / 'tmp'
        temporary.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=temporary) as directory:
            root = Path(directory)

            def git(*args):
                """在隔离仓库创建合成历史并读取原扫描结果。"""
                return subprocess.check_output(['git', *args], cwd=root, stderr=subprocess.PIPE)

            git('init', '-b', 'main')
            git('config', 'user.email', 'scanner@example.org')
            git('config', 'user.name', 'Scanner test')
            role = root / ROLE
            role.parent.mkdir(parents=True)
            original = (ROOT / ROLE).read_bytes()
            role.write_bytes(original)
            (root / 'fake.bin').write_bytes(b'prefix\0' + ('gh' + 'p_' + 'x' * 36).encode())
            git('add', '.')
            git('commit', '-m', 'Reviewed documentation')
            git('switch', '-c', 'side')
            role.write_bytes(original + b'\n')
            (root / 'copied role.json').write_bytes(original)
            (root / '.gitattributes').write_text('fake.bin diff\n')
            git('add', '.')
            git('commit', '-m', 'Add historical findings')
            git('switch', 'main')

            commits = git('rev-list', '--all').decode().splitlines()
            expected = []
            for commit in commits:
                result = subprocess.run(['git', 'grep', '-I', '-l', '-E', scanner.COMBINED, commit, '--'],
                                        cwd=root, capture_output=True)
                self.assertIn(result.returncode, (0, 1))
                for line in result.stdout.decode().splitlines():
                    path = line.split(':', 1)[1]
                    if path == ROLE and git('show', f'{commit}:{path}') == original:
                        continue
                    expected.append(f'{commit[:12]}:{path}')
            self.assertTrue(any(item.endswith(':copied role.json') for item in expected))
            with patch.object(scanner, 'ROOT', root), patch.object(scanner, '_run', wraps=scanner._run) as run:
                self.assertEqual(scanner.scan_history(), sorted(expected))
            self.assertTrue(any(call.args[1] == 'cat-file' for call in run.call_args_list))


if __name__ == '__main__':
    unittest.main()
