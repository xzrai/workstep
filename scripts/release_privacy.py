"""发布工具的日志脱敏：认证由系统工具处理，不将凭据或本机目录写进报告。"""

from functools import lru_cache
import argparse
import json
import os
from pathlib import Path
import re
import subprocess

from check_secrets import PATTERNS


@lru_cache(maxsize=1)
def environment_secrets() -> tuple[str, ...]:
    """只读取用于隐藏的凭据值，不记录环境变量清单。"""
    return tuple(value for name, value in os.environ.items()
                 if re.search(r'TOKEN|SECRET|PASSWORD|API_KEY|CREDENTIAL', name, re.I) and len(value) >= 8)


def safe_text(value: str, root: Path) -> str:
    """隐藏当前目录、用户目录、已知令牌、URL 凭据和私钥正文。"""
    for path, label in ((root.resolve(), '<repo>'), (Path.home(), '<home>')):
        for variant in {str(path), path.as_posix()}:
            if len(variant) > 1:
                value = value.replace(variant, label)
    for secret in environment_secrets():
        value = value.replace(secret, '[redacted]')
    value = re.sub(r'https?://[^\s/@]+@', 'https://[redacted]@', value)
    value = re.sub(r'-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----[\s\S]*?(?:-----END (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----|$)',
                   '[redacted private key]', value)
    for name, pattern in PATTERNS.items():
        if name != 'private key':
            value = re.sub(pattern, '[redacted]', value)
    return value


def safe_structure(value, root: Path):
    """递归处理 JSON 报告中的路径和错误信息，保持原有数据类型。"""
    if isinstance(value, str):
        return safe_text(value, root)
    if isinstance(value, list):
        return [safe_structure(item, root) for item in value]
    if isinstance(value, dict):
        return {safe_text(key, root): safe_structure(item, root) for key, item in value.items()}
    return value


def run_sanitized(command: list[str], *, cwd: Path) -> int:
    """隔离子进程标准输出，连工具启动时的环境路径提示也先脱敏再显示。"""
    result = subprocess.run(command, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if result.stdout:
        print(safe_text(result.stdout, cwd), end='', flush=True)
    return result.returncode


def sanitize_directory(directory: Path, root: Path):
    """上传审计附件前再次脱敏，包括扫描中断时留下的工具报告。"""
    if not directory.resolve().is_relative_to(root.resolve() / 'tmp'):
        raise ValueError('Only repository tmp/ reports may be sanitized')
    if not directory.exists():
        return
    for path in directory.rglob('*'):
        if path.is_symlink():
            raise ValueError('Report symlink is not allowed')
        if not path.is_file() or path.suffix not in {'.log', '.json', '.md'}:
            continue
        content = path.read_text(errors='replace')
        if path.suffix == '.json':
            try:
                content = json.dumps(safe_structure(json.loads(content), root), ensure_ascii=False, indent=2) + '\n'
            except ValueError:
                content = safe_text(content, root)
        else:
            content = safe_text(content, root)
        path.write_text(content)


def main():
    """CI 在上传附件前使用统一脱敏入口，不访问用户配置目录。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    sanitize_directory(root / args.directory, root)


if __name__ == '__main__':
    main()
