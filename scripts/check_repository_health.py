#!/usr/bin/env python3
"""Fail CI when public repository essentials drift or leak internal URLs."""

from pathlib import Path
import ipaddress
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
REQUIRED = (
    "README.md",
    "README.zh-CN.md",
    "LICENSE",
    "NOTICE",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "SUPPORT.md",
    "CODE_OF_CONDUCT.md",
    "CHANGELOG.md",
    ".github/ISSUE_TEMPLATE/bug_report.yml",
    ".github/ISSUE_TEMPLATE/feature_request.yml",
    ".github/pull_request_template.md",
    ".github/workflows/ci.yml",
    ".github/workflows/pages.yml",
    ".github/workflows/desktop-release.yml",
    "plans/README.md",
)
PUBLIC_TEXT = (
    "README.md",
    "README.zh-CN.md",
    "CONTRIBUTING.md",
    "SUPPORT.md",
    "apps/landing/src/config/downloads.ts",
    "apps/landing/src/i18n/en-US.ts",
    "apps/landing/src/i18n/zh-CN.ts",
)
FORBIDDEN = (
    "gitlab.base." + "packer" + "tec" + ".com",
    "your-org",
    "your-username",
    "example/repository.git",
)
PRIVATE_MARKERS = (
    "/Users/" + "x" + "zr/",
    "@" + "qq.com",
)
GENERIC_HOME_USERS = {
    "...",
    "a",
    "alice",
    "demo",
    "example",
    "host",
    "me",
    "private",
    "test",
    "user",
    "username",
    "you",
}
HOME_PATH_PATTERNS = (
    re.compile(r"/Users/([A-Za-z0-9._-]+)"),
    re.compile(r"/home/([A-Za-z0-9._-]+)"),
    re.compile(r"[Cc]:\\+Users\\+([A-Za-z0-9._-]+)"),
    re.compile(r"[Cc]:/+Users/+([A-Za-z0-9._-]+)"),
)
# Self-hosted infrastructure domains must never appear in tracked files.
# Assembled from parts so this checker does not flag its own definitions.
PRIVATE_DOMAINS = ("packer" + "tec" + ".com",)
IPV4_PATTERN = re.compile(r"(?<![\w/.-])(\d{1,3}(?:\.\d{1,3}){3})(?![\w.-])")
IPV6_PATTERN = re.compile(
    r"(?<![\w:.])((?:[0-9a-fA-F]{1,4}:){2,7}[0-9a-fA-F]{1,4}"
    r"|(?:[0-9a-fA-F]{1,4}:){1,7}:"
    r"|::[0-9a-fA-F]{1,4}(?::[0-9a-fA-F]{1,4})*"
    r"|(?:[0-9a-fA-F]{1,4}:){1,6}:[0-9a-fA-F]{1,4})(?![\w:.])"
)
# Public addresses that are shared infrastructure or obvious synthetics,
# never a developer's own network identity.
ALLOWED_PUBLIC_IPS = {
    "1.1.1.1",  # public DNS
    "8.8.8.8",  # public DNS
    "223.5.5.5",  # public DNS
    "114.114.114.114",  # public DNS
    "3.22.142.132",  # public STUN server
    "3.135.212.85",  # public STUN server
    "93.184.216.34",  # example.com
    "1.2.3.4",  # synthetic sequence
    "5.6.7.8",  # synthetic sequence
    # Synthetic public fixtures: UDP/WebRTC code under test requires
    # is_global addresses, so documentation ranges cannot be used there.
    "203.0.114.20",
    "203.0.114.21",
    "203.0.114.22",
    "2001:4860::1",  # synthetic Google-DNS-style fixture
    "240e:1234::1",  # synthetic fixture
    "240e:3bc:50:9999::1",  # synthetic fixture
}
GLOBAL_UNICAST_V6 = ipaddress.ip_network("2000::/3")
# Bundled third-party prompt corpus; IP examples there are upstream content.
IP_SCAN_EXEMPT_PREFIXES = ("apps/daemon/data/role-center/",)


def find_personal_home_users(text: str) -> list[str]:
    users: list[str] = []
    for pattern in HOME_PATH_PATTERNS:
        for user in pattern.findall(text):
            if user.startswith(".") or user.lower() in GENERIC_HOME_USERS:
                continue
            if user not in users:
                users.append(user)
    return users


def _line_number(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def find_public_ip_leaks(text: str) -> list[tuple[int, str]]:
    """Global IPs that look like a developer's real network identity.

    Documentation ranges (RFC 5737 / RFC 3849), private, loopback,
    link-local, multicast and shared-infrastructure addresses pass;
    anything else global is treated as a pasted real address.
    """
    leaks: list[tuple[int, str]] = []
    for pattern in (IPV4_PATTERN, IPV6_PATTERN):
        for match in pattern.finditer(text):
            candidate = match.group(1)
            try:
                address = ipaddress.ip_address(candidate)
            except ValueError:
                continue
            if not address.is_global or address.is_multicast:
                continue
            if isinstance(address, ipaddress.IPv6Address) and address not in GLOBAL_UNICAST_V6:
                continue
            if str(address) in ALLOWED_PUBLIC_IPS or candidate.lower() in ALLOWED_PUBLIC_IPS:
                continue
            leaks.append((_line_number(text, match.start()), candidate))
    return leaks


def check() -> list[str]:
    failures: list[str] = []
    for relative in REQUIRED:
        if not (ROOT / relative).is_file():
            failures.append(f"missing required file: {relative}")
    for relative in PUBLIC_TEXT:
        path = ROOT / relative
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8").lower()
        for marker in FORBIDDEN:
            if marker in text:
                failures.append(f"public file {relative} contains forbidden marker: {marker}")
    for readme, peer in (("README.md", "README.zh-CN.md"), ("README.zh-CN.md", "README.md")):
        if peer not in (ROOT / readme).read_text(encoding="utf-8"):
            failures.append(f"{readme} does not link to {peer}")
    if (ROOT / "apps/web/package-lock.json").exists():
        failures.append("apps/web has both package-lock.json and yarn.lock; keep one package manager")
    markdown_files = subprocess.run(
        ["git", "ls-files", "*.md"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    for relative in markdown_files:
        path = ROOT / relative
        text = path.read_text(encoding="utf-8")
        for target in re.findall(r"\[[^\]]*\]\(([^)]+)\)", text):
            local = target.strip().split("#", 1)[0]
            if not local or "://" in local or local.startswith(("mailto:", "<")):
                continue
            if not (path.parent / local).resolve().exists():
                failures.append(f"broken local link in {relative}: {target}")
    tracked = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "-z"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    ).stdout.split(b"\0")
    for encoded in tracked:
        if not encoded:
            continue
        path = ROOT / encoded.decode("utf-8", errors="surrogateescape")
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        relative = path.relative_to(ROOT)
        for marker in PRIVATE_MARKERS:
            if marker.lower() in text.lower():
                failures.append(f"source {relative} contains private marker: {marker}")
        for user in find_personal_home_users(text):
            failures.append(f"source {relative} contains personal home path for user: {user}")
        if relative.as_posix() != "scripts/check_repository_health.py":
            lowered = text.lower()
            for domain in PRIVATE_DOMAINS:
                if domain in lowered:
                    failures.append(f"source {relative} contains private domain: {domain}")
            if not relative.as_posix().startswith(IP_SCAN_EXEMPT_PREFIXES):
                for line, address in find_public_ip_leaks(text):
                    failures.append(
                        f"source {relative}:{line} contains non-documentation public IP: {address}"
                    )
    return failures


if __name__ == "__main__":
    problems = check()
    if problems:
        print("Repository health check failed:", *problems, sep="\n- ")
        raise SystemExit(1)
    print("Repository health check passed")
    raise SystemExit(0)
