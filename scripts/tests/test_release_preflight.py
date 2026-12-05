"""发布前检查必须发现缺口，不能把工具失败或过期复核当成通过。"""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import release_checks as checks
import release_preflight as preflight


class ReleaseChecksTests(unittest.TestCase):
    def setUp(self):
        """为每个用例提供独立源码目录。"""
        temporary = SCRIPTS.parent / 'tmp/release-tests'
        temporary.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=temporary)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def write(self, path, text):
        """写入隔离样例并返回相对路径。"""
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        return path

    def test_function_comments_are_attached_not_arbitrary_chinese_strings(self):
        """中文业务字符串和其他函数的注释不能充当函数说明。"""
        cases = {
            "sample.py": 'def good():\n    """读取配置。"""\n    return 1\n\ndef bad():\n    return "中文界面"\n',
            "sample.ts": '// 保存配置。\nexport const good = () => 1;\nfunction bad() { return "中文"; }',
            "Sample.java": 'class Sample {\n/** 读取配置。 */\nint good() { return 1; }\nint bad() { return 2; }\n}',
            "Sample.swift": '/// 读取配置。\nfunc good() -> Int { return 1 }\nfunc bad() -> Int { return 2 }',
        }
        for path, content in cases.items():
            with self.subTest(path=path):
                self.write(path, content)
                findings, count = checks.function_comments(self.root, [path])
                self.assertEqual(count, 2)
                self.assertEqual([item['name'] for item in findings], ['bad'])

    def test_route_inventory_includes_prefix_and_requires_exact_review(self):
        """业务连接测试也必须显式复核，不能按名称直接删除。"""
        path = self.write('apps/daemon/api/sample.py', 'from fastapi import APIRouter\n'
                          'router = APIRouter(prefix="/api/provider")\n'
                          '@router.post("/test")\ndef test_connection(): pass\n'
                          '@router.get("/devices")\ndef devices(): pass\n')
        routes, issues = checks.route_inventory(self.root, [path], {})
        self.assertEqual(len(routes), 2)
        self.assertEqual(issues[0]['route'], '/api/provider/test')
        review = {issues[0]['id']: {'sha256': checks.file_hash(self.root / path), 'reason': '用户主动测试供应商连接'}}
        self.assertFalse(checks.route_inventory(self.root, [path], review)[1])
        self.write(path, (self.root / path).read_text() + '\n# changed\n')
        self.assertTrue(checks.route_inventory(self.root, [path], review)[1])

    def test_font_requires_review_and_reference_even_with_license(self):
        """字体授权、内容摘要和实际引用缺一不可。"""
        font = self.write('apps/web/public/demo.woff2', 'font bytes')
        license_path = self.write('legal/OFL.txt', 'SIL OPEN FONT LICENSE')
        css = self.write('apps/web/src/app.css', '@font-face { src: url(/demo.woff2); }')
        review = {font: {'sha256': checks.file_hash(self.root / font), 'license_file': license_path,
                         'source': 'https://example.org/font', 'commercial_use_reviewed': True}}
        self.assertFalse(checks.font_inventory(self.root, [font, license_path, css], review)[1])
        self.assertTrue(checks.font_inventory(self.root, [font, license_path], review)[1])
        self.write(font, 'different font')
        self.assertTrue(checks.font_inventory(self.root, [font, license_path, css], review)[1])

    def test_manual_review_is_invalidated_by_source_changes(self):
        """复核记录只认可完全相同的源码内容。"""
        source = self.write('app.py', '# source')
        digest = checks.source_digest(self.root, [source])
        review = {'source_sha256': digest, 'reviewer': 'Maintainer', 'reviewed_at': '2026-12-04',
                  'checks': {name: {'approved': True, 'evidence': 'review record'} for name in checks.MANUAL_CHECKS}}
        self.assertFalse(checks.manual_review(review, digest))
        self.write(source, '# changed')
        self.assertTrue(checks.manual_review(review, checks.source_digest(self.root, [source])))
        review['checks']['fonts']['approved'] = False
        self.assertTrue(checks.manual_review(review, digest))
        review['checks']['fonts']['approved'] = True
        review['reviewed_at'] = '2999-01-01'
        self.assertTrue(checks.manual_review(review, digest))

    def test_trivy_reports_unknown_licenses_and_high_vulnerabilities(self):
        """许可证缺失和高危漏洞不能依靠退出码被遗漏。"""
        report = {'Results': [{'Target': 'yarn.lock', 'Packages': [
            {'Name': 'a', 'Version': '1', 'Licenses': ['MIT']}, {'Name': 'b', 'Version': '2'}],
            'Vulnerabilities': [{'PkgName': 'a', 'InstalledVersion': '1', 'VulnerabilityID': 'CVE-test', 'Severity': 'HIGH'}],
            'Licenses': [{'PkgName': 'c', 'Name': 'BUSL-1.1', 'Category': 'restricted'}]}]}
        issues = checks.trivy_findings(report)
        self.assertEqual({item['kind'] for item in issues}, {'vulnerability', 'missing_license', 'license'})

    def test_empty_or_unrecognized_scan_report_fails(self):
        """空报告不能证明依赖清单确实得到扫描。"""
        self.assertTrue(checks.trivy_findings({}))
        self.assertTrue(checks.trivy_findings({'Results': []}))

    def test_license_review_is_specific_and_cannot_suppress_vulnerabilities(self):
        """许可分类误报可以具名复核，但锁文件变化后失效且不影响漏洞。"""
        target = self.write('yarn.lock', 'component@1')
        evidence = self.write('legal/component.txt', 'Reviewed license terms')
        issues = [{'kind': 'missing_license', 'target': target, 'package': 'component', 'version': '1'},
                  {'kind': 'vulnerability', 'id': 'CVE-test'}]
        unresolved, _ = checks.review_dependency_licenses(self.root, issues, {})
        key = unresolved[0]['review_id']
        review = {key: {'target_sha256': checks.file_hash(self.root / target), 'license_id': 'MIT',
                        'evidence_file': evidence, 'source': 'https://example.org/license',
                        'reviewer': 'Maintainer', 'reason': '核对上游许可证与分发声明'}}
        unresolved, accepted = checks.review_dependency_licenses(self.root, issues, review)
        self.assertEqual([item['kind'] for item in unresolved], ['vulnerability'])
        self.assertEqual(len(accepted), 1)
        self.write(target, 'component@2')
        self.assertEqual(len(checks.review_dependency_licenses(self.root, issues, review)[0]), 2)

    def test_tool_failure_is_recorded_not_approved(self):
        """可执行文件缺失必须返回明确的失败状态。"""
        result = preflight.execute(['workstep-deliberately-missing-tool'], self.root, self.root / 'tool.log')
        self.assertEqual(result['exit_code'], -1)

    def test_preparation_stops_before_using_a_failed_environment(self):
        """安装失败后不能继续运行扫描或依赖旧环境。"""
        with patch.object(preflight, 'execute', return_value={'exit_code': 1}) as execute:
            runs = preflight.prepare_environment(self.root, self.root)
        self.assertEqual(len(runs), 1)
        self.assertEqual(execute.call_count, 1)

    def test_source_change_during_full_audit_invalidates_approval(self):
        """扫描期间发生改动时，先前有效的人工记录也不能批准新源码。"""
        source = self.write('app.py', '# old')
        digest = checks.source_digest(self.root, [source])
        review = {'source_sha256': digest, 'reviewer': 'Maintainer', 'reviewed_at': '2026-12-04',
                  'checks': {name: {'approved': True, 'evidence': 'review record'} for name in checks.MANUAL_CHECKS}}
        self.write(checks.REVIEW_PATH, json.dumps(review))

        def change_source(*_args):
            """模拟另一会话在扫描尚未完成时修改源码。"""
            self.write(source, '# new')
            return [], []

        with patch.object(preflight, 'inventory', return_value=[source, checks.REVIEW_PATH]), \
                patch.object(preflight, 'external_checks', side_effect=change_source):
            result = preflight.run(self.root, self.root, 'full')
        self.assertFalse(result['release_ready'])
        self.assertIn('source_changed_during_audit', [item['kind'] for item in result['findings']])

    def test_static_only_run_cannot_approve_release(self):
        """静态预检即使没有缺口，也不能替代完整发布门禁。"""
        with patch.object(preflight, 'inventory', return_value=[]):
            result = preflight.run(self.root, self.root, 'static')
        self.assertFalse(result['release_ready'])

    def test_every_release_job_is_transitively_gated(self):
        """真实工作流中的镜像和安装包任务必须经过统一校验任务。"""
        import yaml
        jobs = yaml.safe_load((SCRIPTS.parent / '.github/workflows/desktop-release.yml').read_text())['jobs']

        def gated(name):
            """沿任务依赖图寻找校验门禁。"""
            if name == 'validate':
                return True
            needs = jobs[name].get('needs', [])
            needs = [needs] if isinstance(needs, str) else needs
            return any(gated(parent) for parent in needs)

        self.assertTrue(all(gated(name) for name in jobs))


if __name__ == '__main__':
    unittest.main()
