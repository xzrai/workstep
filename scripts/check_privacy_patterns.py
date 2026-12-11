#!/usr/bin/env python3
"""Run the repository privacy rules against staged content only.

``check_repository_health.py`` owns the rules and their allowlists; this module
owns only *scope*. A pre-commit hook must not fail on a problem that predates
the commit, so it scans the index rather than the whole tree — and a full walk
of every tracked file is too slow to run on every commit anyway.

Use ``check_repository_health.py`` directly for a repository-wide audit; CI
already does that.
"""

from __future__ import annotations

import subprocess
import sys

from check_repository_health import (
    IP_SCAN_EXEMPT_PREFIXES,
    PRIVATE_DOMAINS,
    PRIVATE_MARKERS,
    find_personal_home_users,
    find_public_ip_leaks,
)

# Generated, vendored and lock content is not authored here, and scanning it
# would dominate the hook's runtime.
SKIP_PREFIXES = ("apps/desktop/resources-placeholder/", "node_modules/")
SKIP_NAMES = frozenset({
    "uv.lock", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
    "Cargo.lock", "poetry.lock",
})
# The rules live in this module; checking it against itself is circular.
SELF = "scripts/check_repository_health.py"


def _git(*args: str) -> bytes:
    return subprocess.run(("git", *args), check=True, capture_output=True).stdout


def staged_paths() -> list[str]:
    names = _git("diff", "--cached", "--name-only", "--diff-filter=ACM", "-z")
    paths = []
    for encoded in names.decode("utf-8", "surrogateescape").split("\0"):
        if not encoded or encoded == SELF:
            continue
        if encoded.startswith(SKIP_PREFIXES) or encoded.rsplit("/", 1)[-1] in SKIP_NAMES:
            continue
        paths.append(encoded)
    return paths


def staged_text(path: str) -> str | None:
    """Read the blob that is about to be committed, not the working-tree copy."""
    result = subprocess.run(("git", "show", f":{path}"), capture_output=True)
    if result.returncode != 0:
        return None
    try:
        return result.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return None


def findings(paths: list[str]) -> list[str]:
    failures: list[str] = []
    for path in paths:
        text = staged_text(path)
        if text is None:
            continue
        lowered = text.lower()
        for marker in PRIVATE_MARKERS:
            if marker.lower() in lowered:
                failures.append(f"{path}: private marker {marker!r}")
        for user in find_personal_home_users(text):
            failures.append(f"{path}: personal home path for user {user!r}")
        for domain in PRIVATE_DOMAINS:
            if domain in lowered:
                failures.append(f"{path}: private domain {domain!r}")
        if not path.startswith(IP_SCAN_EXEMPT_PREFIXES):
            for line, address in find_public_ip_leaks(text):
                failures.append(f"{path}:{line}: non-documentation public IP {address}")
    return failures


def main(argv: list[str]) -> int:
    if "--staged" not in argv and argv:
        print(__doc__)
        print(f"usage: {sys.argv[0]} [--staged]")
        return 2

    paths = staged_paths()
    failures = findings(paths)
    if failures:
        print("Privacy scan failed — staged content contains:",
              *failures, sep="\n- ")
        print("\nUse a placeholder (/Users/demo, 198.51.100.10, "
              "2001:db8::1, gateway.example.com). If a value is genuinely "
              "shared infrastructure, add it to ALLOWED_PUBLIC_IPS in "
              "check_repository_health.py with a reason.")
        return 1
    print(f"Privacy scan passed ({len(paths)} staged files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))