"""发布检查的纯规则：只报告问题，不删除源码或伪造人工结论。"""

from __future__ import annotations

import ast
from datetime import date
from functools import lru_cache
import hashlib
import json
import re
import subprocess
from pathlib import Path

MANUAL_CHECKS = ('dead_code', 'fonts', 'routes', 'comments', 'licenses', 'vulnerabilities')
LANGUAGES = {'.py': 'python', '.ts': 'typescript', '.tsx': 'tsx', '.js': 'javascript',
             '.jsx': 'javascript', '.mjs': 'javascript', '.cjs': 'javascript',
             '.java': 'java', '.swift': 'swift', '.sh': 'bash', '.ps1': 'powershell'}
FUNCTION_NODES = {'function_definition', 'function_declaration', 'function_expression',
                  'arrow_function', 'generator_function', 'generator_function_declaration',
                  'method_definition', 'method_declaration', 'constructor_declaration',
                  'lambda', 'lambda_expression', 'lambda_literal', 'init_declaration',
                  'deinit_declaration', 'function_statement'}
WRAPPERS = {'export_statement', 'lexical_declaration', 'variable_declarator',
            'variable_declaration', 'decorated_definition', 'assignment', 'expression_statement'}
CHINESE = re.compile(r'[\u3400-\u9fff]')
FONT_EXTENSIONS = {'.ttf', '.otf', '.woff', '.woff2', '.eot', '.ttc'}
REVIEW_PATH = '.github/release-review.json'


def file_hash(path: Path) -> str:
    """计算文件内容摘要，避免旧的授权或例外覆盖新内容。"""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source_digest(root: Path, paths: list[str]) -> str:
    """绑定源码、策略和锁文件；复核记录本身不参与摘要，避免循环依赖。"""
    digest = hashlib.sha256()
    for path in sorted(set(paths) - {REVIEW_PATH}):
        target = root / path
        if target.is_symlink():
            raise ValueError(f'Symlink requires review: {path}')
        if target.is_file():
            digest.update(path.encode() + b'\0' + bytes.fromhex(file_hash(target)))
    return digest.hexdigest()


def is_first_party(path: str) -> bool:
    """检查运行代码与维护脚本，不把测试样例或已声明的第三方源码当作自有函数。"""
    parts = Path(path).parts
    return (path.startswith(('apps/', 'packages/', 'scripts/'))
            and not set(parts) & {'tests', 'test', 'androidTest', 'node_modules', 'dist', 'build'}
            and not path.startswith(('apps/mobile/', 'apps/daemon/services/_moss_nano/'))
            and not path.endswith('.d.ts'))


@lru_cache(maxsize=None)
def parser_for(language: str):
    """复用固定版本的语法解析器；缺失或下载失败会使检查失败。"""
    from tree_sitter_language_pack import get_parser
    return get_parser(language)


def walk(node):
    """迭代遍历语法树，避免深层代码造成 Python 递归溢出。"""
    pending = [node]
    while pending:
        current = pending.pop()
        yield current
        pending.extend(reversed(current.named_children))


def documented(node) -> bool:
    """只接受紧邻声明的中文注释或函数开头的中文说明。"""
    body = node.child_by_field_name('body')
    if body and body.named_children:
        first = body.named_children[0]
        if first.type == 'docstring' and CHINESE.search(first.text.decode()):
            return True
        if 'comment' in first.type and CHINESE.search(first.text.decode()):
            return True
        if first.type == 'expression_statement' and first.named_children:
            literal = first.named_children[0]
            if literal.type == 'string' and CHINESE.search(literal.text.decode()):
                return True
    current = node
    while True:
        previous = current.prev_named_sibling
        while previous and 'comment' in previous.type and current.start_point.row - previous.end_point.row <= 2:
            if CHINESE.search(previous.text.decode()):
                return True
            current, previous = previous, previous.prev_named_sibling
        parent = current.parent
        if not parent or parent.type not in WRAPPERS:
            return False
        current = parent


def function_comments(root: Path, paths: list[str]) -> tuple[list[dict], int]:
    """按语法树检查各语言函数与回调，报告位置但不批量插入空洞注释。"""
    issues, count = [], 0
    javascript = [path for path in paths if Path(path).suffix in {'.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx'}]
    if javascript:
        script = Path(__file__).with_name('release_function_comments.mjs')
        result = subprocess.run(['node', str(script)], input=json.dumps({'root': str(root), 'paths': javascript}),
                                capture_output=True, text=True, check=True, timeout=300)
        data = json.loads(result.stdout)
        issues.extend(data['findings'])
        count += data['count']
    for path in paths:
        if path in javascript:
            continue
        language = LANGUAGES.get(Path(path).suffix)
        if not language:
            continue
        tree = parser_for(language).parse((root / path).read_bytes())
        if tree.root_node.has_error:
            issues.append({'kind': 'parse_error', 'path': path, 'name': '<parse>'})
        for node in walk(tree.root_node):
            if node.type not in FUNCTION_NODES:
                continue
            count += 1
            if not documented(node):
                name = node.child_by_field_name('name')
                issues.append({'kind': 'missing_chinese_comment', 'path': path,
                               'line': node.start_point.row + 1,
                               'name': name.text.decode() if name else '<anonymous>'})
    return issues, count


def route_inventory(root: Path, paths: list[str], reviews: dict) -> tuple[list[dict], list[dict]]:
    """枚举 FastAPI 静态路由，对测试、调试及动态注册要求人工逐项复核。"""
    routes, issues = [], []
    suspicious = re.compile(r'(?:^|/)(?:_?(?:test|tests|debug|dev|mock|internal)(?:[-_/]|$)|[^/]+-(?:test|debug)(?:/|$))', re.I)
    for path in paths:
        if not path.endswith('.py') or '/api/' not in path and not path.endswith('/main.py'):
            continue
        tree = ast.parse((root / path).read_text(), filename=path)
        prefixes = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                call = node.value
                if isinstance(call.func, ast.Name) and call.func.id == 'APIRouter':
                    prefix = next((item.value for item in call.keywords if item.arg == 'prefix'), None)
                    value = prefix.value if isinstance(prefix, ast.Constant) and isinstance(prefix.value, str) else ''
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            prefixes[target.id] = value
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
                    continue
                method = decorator.func.attr
                if method not in {'get', 'post', 'put', 'patch', 'delete', 'options', 'head', 'websocket', 'api_route'}:
                    continue
                argument = decorator.args[0] if decorator.args else next((item.value for item in decorator.keywords if item.arg == 'path'), None)
                suffix = argument.value if isinstance(argument, ast.Constant) and isinstance(argument.value, str) else '<dynamic>'
                owner = decorator.func.value
                route = prefixes.get(owner.id, '') + suffix if isinstance(owner, ast.Name) else suffix
                item = {'id': f'{path}:{node.name}:{method}:{route}', 'path': path,
                        'line': node.lineno, 'method': method.upper(), 'route': route}
                routes.append(item)
                if suspicious.search(route) or suffix == '<dynamic>':
                    reviewed = reviews.get(item['id'], {})
                    if reviewed.get('sha256') != file_hash(root / path) or not reviewed.get('reason', '').strip():
                        issues.append({'kind': 'route_review_required', **item})
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in {'add_api_route', 'add_api_websocket_route', 'add_route'}:
                issues.append({'kind': 'dynamic_route_registration', 'path': path, 'line': node.lineno})
    return routes, issues


def font_inventory(root: Path, paths: list[str], reviews: dict) -> tuple[list[dict], list[dict]]:
    """核对字体来源、商用复核、许可证文件及源码引用，拒绝未固定内容的远程字体。"""
    text_files = {path: (root / path).read_text(errors='replace') for path in paths
                  if Path(path).suffix in {'.css', '.scss', '.ts', '.tsx', '.js', '.html', '.json'}}
    fonts, issues = [], []
    for path in paths:
        if Path(path).suffix.lower() not in FONT_EXTENSIONS:
            continue
        references = [name for name, text in text_files.items() if Path(path).name in text]
        item = {'path': path, 'sha256': file_hash(root / path), 'references': references}
        fonts.append(item)
        reviewed = reviews.get(path, {})
        license_path = root / reviewed.get('license_file', '')
        if (reviewed.get('sha256') != item['sha256'] or reviewed.get('commercial_use_reviewed') is not True
                or not str(reviewed.get('source', '')).startswith('https://') or not license_path.is_file()
                or reviewed.get('license_file') not in paths or license_path.stat().st_size == 0
                or not license_path.resolve().is_relative_to(root.resolve())):
            issues.append({'kind': 'font_license_review_required', **item})
        if not references:
            issues.append({'kind': 'possibly_unused_font', **item})
    for path, text in text_files.items():
        if re.search(r'fonts\.(?:googleapis|gstatic)\.com|@font-face\s*\{[^}]*https?://', text, re.I | re.S):
            issues.append({'kind': 'remote_font_requires_vendoring', 'path': path})
    return fonts, issues


def manual_review(review: dict, digest: str) -> list[dict]:
    """验证具名人工复核及逐项证据，源码变化后旧记录自动失效。"""
    issues = []
    try:
        valid_date = date.fromisoformat(str(review.get('reviewed_at', ''))) <= date.today()
    except ValueError:
        valid_date = False
    if (review.get('source_sha256') != digest or not str(review.get('reviewer', '')).strip()
            or not valid_date):
        issues.append({'kind': 'manual_review_missing_or_stale'})
    for name in MANUAL_CHECKS:
        item = review.get('checks', {}).get(name, {})
        if item.get('approved') is not True or not str(item.get('evidence', '')).strip():
            issues.append({'kind': 'manual_review_incomplete', 'check': name})
    return issues


def trivy_findings(report: dict) -> list[dict]:
    """解析完整扫描结果，未知许可证和高危漏洞均阻断发布。"""
    results = report.get('Results')
    if not isinstance(results, list) or not results:
        return [{'kind': 'invalid_or_empty_security_report'}]
    issues, packages = [], 0
    for result in results:
        target = result.get('Target', '')
        for item in result.get('Packages') or []:
            packages += 1
            if not item.get('Licenses') or any(str(value).upper() in {'UNKNOWN', 'NOASSERTION'} for value in item.get('Licenses', [])):
                issues.append({'kind': 'missing_license', 'target': target, 'package': item.get('Name'), 'version': item.get('Version')})
        for item in result.get('Licenses') or []:
            if str(item.get('Category', 'unknown')).lower() in {'forbidden', 'restricted', 'reciprocal', 'unknown'}:
                issues.append({'kind': 'license', 'target': target, 'package': item.get('PkgName'), 'license': item.get('Name'), 'category': item.get('Category')})
        for item in result.get('Vulnerabilities') or []:
            if item.get('Severity') in {'HIGH', 'CRITICAL', 'UNKNOWN'}:
                issues.append({'kind': 'vulnerability', 'target': target, 'package': item.get('PkgName'),
                               'version': item.get('InstalledVersion'), 'id': item.get('VulnerabilityID'), 'severity': item.get('Severity')})
    if not packages:
        issues.append({'kind': 'dependency_inventory_empty'})
    return issues


def review_dependency_licenses(root: Path, issues: list[dict], reviews: dict) -> tuple[list[dict], list[dict]]:
    """仅接受绑定具体组件、锁文件摘要和许可证据的人工结论，不豁免漏洞。"""
    pending, accepted = [], []
    for issue in issues:
        if issue['kind'] not in {'license', 'missing_license'}:
            pending.append(issue)
            continue
        identity = json.dumps([issue.get(key, '') for key in ('kind', 'target', 'package', 'version', 'license')], ensure_ascii=False)
        key = hashlib.sha256(identity.encode()).hexdigest()
        item = {**issue, 'review_id': key}
        review = reviews.get(key, {})
        target = root / issue.get('target', '')
        evidence = root / review.get('evidence_file', '')
        license_id = str(review.get('license_id', ''))
        valid = (target.is_file() and target.resolve().is_relative_to(root.resolve())
                 and review.get('target_sha256') == file_hash(target)
                 and evidence.is_file() and evidence.resolve().is_relative_to(root.resolve())
                 and evidence.stat().st_size > 0
                 and license_id.upper() not in {'', 'UNKNOWN', 'NOASSERTION'}
                 and str(review.get('source', '')).startswith('https://')
                 and str(review.get('reviewer', '')).strip() and str(review.get('reason', '')).strip())
        if valid:
            accepted.append({**item, 'review': review})
        else:
            pending.append(item)
    return pending, accepted
