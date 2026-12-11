"""应用发布包必须绑定版本和提交，并排除本机文件及敏感候选。"""

import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
import zipfile

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import package_application_bundles as bundles


class ApplicationBundlesTests(unittest.TestCase):
    def setUp(self):
        """所有样例和构建产物仅存入仓库 tmp。"""
        temporary = SCRIPTS.parent / 'tmp/release-tests'
        temporary.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=temporary)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.write('apps/desktop/package.json', '{"version":"1.0.29"}')
        for source, _ in bundles.WEB_BUNDLES.values():
            self.write(source + '/index.html', '<main>WorkStep</main>')
            self.write(source + '/bundle.js.map', 'private source map')
        for source in bundles.SERVER_SOURCES:
            self.write(source + '/runtime.py', '# 运行入口\n')
            self.write(source + '/.env', 'LOCAL_SETTING=fixture')
            self.write(source + '/tests/test_runtime.py', '# 测试不分发\n')
        for name in ('LICENSE', 'NOTICE', 'THIRD_PARTY_NOTICES.md'):
            self.write(name, 'License fixture\n')

    def write(self, path, content):
        """写入可控样例，不读取个人配置。"""
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)

    def test_filtered_packages_preserve_sources_and_cover_every_app(self):
        """过滤发生在新复制目录，发布清单覆盖九个应用。"""
        self.write('apps/daemon/services/git/credentials.py', 'def load_credentials(): pass\n')
        self.write('apps/daemon/services/git/credentials.json', '{}')
        output = self.root / 'tmp/packages'
        manifest = bundles.package_bundles(self.root, output, 'v1.0.29', 'a' * 40)
        self.assertEqual(len(manifest['applications']), 9)
        self.assertEqual(manifest['source_commit'], 'a' * 40)
        with tarfile.open(output / 'WorkStep-server-source.tar.gz') as archive:
            names = archive.getnames()
        self.assertIn('apps/daemon/runtime.py', names)
        self.assertIn('apps/daemon/services/git/credentials.py', names)
        self.assertNotIn('apps/daemon/services/git/credentials.json', names)
        self.assertFalse(any('.env' in name or '/tests/' in name for name in names))
        self.assertTrue((self.root / 'apps/daemon/.env').is_file())
        with zipfile.ZipFile(output / 'WorkStep-web.zip') as archive:
            self.assertEqual(archive.namelist(), ['index.html'])
        text = json.dumps(manifest)
        self.assertNotIn(str(self.root), text)
        self.assertNotIn(str(Path.home()), text)

    def test_symlink_or_secret_candidate_stops_packaging(self):
        """第一方源码中的符号链接和密钥候选不能进入发布包。"""
        target = self.root / 'apps/daemon/runtime.py'
        target.unlink()
        target.symlink_to(self.root / 'LICENSE')
        with self.assertRaises(ValueError):
            bundles.package_bundles(self.root, self.root / 'tmp/symlink', 'v1.0.29', 'a' * 40)
        target.unlink()
        target.write_text('ghp_' + 'A' * 36)
        with self.assertRaises(ValueError):
            bundles.package_bundles(self.root, self.root / 'tmp/secret', 'v1.0.29', 'a' * 40)

    def test_tag_version_mismatch_stops_before_output(self):
        """不能把旧版本包命名为新 Tag。"""
        output = self.root / 'tmp/mismatch'
        with self.assertRaises(ValueError):
            bundles.package_bundles(self.root, output, 'v1.0.30', 'a' * 40)
        self.assertFalse(output.exists())


if __name__ == '__main__':
    unittest.main()
