#!/usr/bin/env python3
"""从同一 Git Tag 生成 Web 与服务端发布包及全部应用的产物清单。"""

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import zipfile

from package_payload import copy_payload, inventory
from release import REQUIRED_ASSETS, normalize_version, validate_application_versions

ROOT = Path(__file__).resolve().parents[1]
WEB_BUNDLES = {'web': ('apps/web/dist', 'WorkStep-web.zip'),
               'web-gateway-share': ('apps/web/dist-gateway-share', 'WorkStep-web-gateway-share.zip'),
               'gateway-web': ('apps/gateway-web/dist', 'WorkStep-gateway-web.zip'),
               'landing': ('apps/landing/dist', 'WorkStep-landing.zip')}
SERVER_SOURCES = ('apps/daemon', 'apps/gateway', 'apps/webrtc-signal',
                  'packages/gateway-protocol', 'packages/webrtc-signal')


def package_bundles(root: Path, output: Path, tag: str, sha: str):
    """复用发布内容过滤器复制到新目录，不修改或删除原始工作区。"""
    version = normalize_version(tag)
    if json.loads((root / 'apps/desktop/package.json').read_text())['version'] != version:
        raise ValueError('Tag and application version differ')
    output.mkdir(parents=True, exist_ok=True)
    stage = output / 'payload'
    if stage.exists():
        raise ValueError('Payload staging directory already exists; use a new output directory')
    stage.mkdir()
    for name, (source, filename) in WEB_BUNDLES.items():
        target = stage / name
        copy_payload(root / source, target)
        if not (target / 'index.html').is_file():
            raise ValueError(f'Missing built index.html: {name}')
        with zipfile.ZipFile(output / filename, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for relative in inventory(target, copying=False):
                archive.write(target / relative, relative.as_posix())
    server = stage / 'server'
    for source in SERVER_SOURCES:
        copy_payload(root / source, server / source)
    legal = server / 'legal'
    legal.mkdir()
    for name in ('LICENSE', 'NOTICE', 'THIRD_PARTY_NOTICES.md'):
        shutil.copy2(root / name, legal / name)
    inventory(server, copying=False)
    with tarfile.open(output / 'WorkStep-server-source.tar.gz', 'w:gz') as archive:
        for relative in inventory(server, copying=False):
            archive.add(server / relative, arcname=relative.as_posix(), recursive=False)
    applications = {
        'desktop': ['WorkStep-windows-x64.exe', 'WorkStep-macos-arm64.dmg', 'WorkStep-macos-x64.dmg', 'WorkStep-linux-x64.AppImage'],
        'android': ['WorkStep-android-unsigned.apk'],
        'ios': ['WorkStep-ios-unsigned.app.zip'],
        'web': ['WorkStep-web.zip', 'WorkStep-web-gateway-share.zip'],
        'gateway-web': ['WorkStep-gateway-web.zip'],
        'landing': ['WorkStep-landing.zip'],
        'daemon': ['WorkStep-server-source.tar.gz'],
        'gateway': ['WorkStep-server-source.tar.gz'],
        'webrtc-signal': ['WorkStep-server-source.tar.gz'],
    }
    manifest = {'version': version, 'tag': 'v' + version, 'source_commit': sha,
                'required_assets': sorted(REQUIRED_ASSETS), 'applications': applications,
                'signing': {'android': 'unsigned; sign before installation',
                            'ios': 'unsigned application bundle; requires signing and provisioning; not an installable IPA'}}
    (output / 'WorkStep-release-manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    return manifest


def main() -> int:
    """CI 只从当前检出的 Tag 构建，产物与临时复制都放在根 tmp 下。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tag', required=True)
    parser.add_argument('--check-version-only', action='store_true')
    parser.add_argument('--output', type=Path, default=Path('tmp/application-bundles'))
    args = parser.parse_args()
    validate_application_versions(ROOT, normalize_version(args.tag))
    if args.check_version_only:
        print('All application versions match the tag')
        return 0
    output = (ROOT / args.output).resolve()
    if not output.is_relative_to(ROOT / 'tmp'):
        parser.error('Output must be inside repository tmp/')
    sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    package_bundles(ROOT, output, args.tag, sha)
    print(f'Application bundles created: {output.relative_to(ROOT)}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
