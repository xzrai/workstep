#!/usr/bin/env python3
"""Scan tracked content and reachable Git history for high-confidence secrets."""

from __future__ import annotations

import hashlib
import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PATTERNS = {
    # Access-key IDs have exactly 20 characters. Do not match substrings of
    # longer encoded data; keep this pattern compatible with Git's POSIX ERE.
    "AWS access key": r"(^|[^A-Za-z0-9])(AKIA|ASIA)[0-9A-Z]{16}([^A-Za-z0-9]|$)",
    "GitHub token": r"(gh[pousr]_[A-Za-z0-9_]{30,}|github_pat_[A-Za-z0-9_]{30,})",
    "OpenAI key": r"(sk-(proj|svcacct)-[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9]{48})",
    "Anthropic key": r"sk-ant-api[0-9]{2}-[A-Za-z0-9_-]{20,}",
    "Google API key": r"AIza[0-9A-Za-z_-]{30,}",
    "Slack token": r"xox[baprs]-[0-9A-Za-z-]{20,}",
    "private key": r"-----BEGIN (RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----",
}
COMBINED = "(" + "|".join(PATTERNS.values()) + ")"
# Reviewed 2026-10-16: the SecOps role lists two bare PEM opening markers
# as detection examples, with no key body or closing marker. Pin the entire
# content, not a directory/pattern: any edit must be reviewed again.
REVIEWED_DOCUMENTATION = {
    'apps/daemon/data/role-center/roles/agency-367eccc119495783b1e97dc108c4b3ea.json':
        '6b670257b64f8746208e74c5b09621e169ea57c133033946f14e72181e8be7fd',
}


def matching_kinds(text: str) -> list[str]:
    return [name for name, pattern in PATTERNS.items() if re.search(pattern, text)]


def unreviewed_kinds(path: str, content: str) -> list[str]:
    kinds = matching_kinds(content)
    if (kinds == ['private key'] and REVIEWED_DOCUMENTATION.get(path)
            == hashlib.sha256(content.encode('utf-8')).hexdigest()):
        return []
    return kinds


def _run(*args: str, check: bool = True, input: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        args,
        cwd=ROOT,
        check=check,
        capture_output=True,
        input=input,
    )


def scan_history() -> list[str]:
    """Scan each reachable blob once, then confirm candidates at their historical paths."""
    commits = _run("git", "rev-list", "--all").stdout.splitlines()
    if not commits:
        return []
    objects = _run("git", "rev-list", "--objects", "--no-object-names", "--stdin",
                   input=b"\n".join(commits) + b"\n").stdout
    inventory = _run("git", "cat-file", "--batch-check=%(objectname) %(objecttype)", input=objects)
    blobs = []
    for entry in inventory.stdout.splitlines():
        object_id, object_type = entry.split()
        if object_type == b"missing":
            raise RuntimeError("Git history contains a missing object")
        if object_type == b"blob":
            blobs.append(object_id.decode("ascii"))

    grep_options = ("-l", "-z", "-E", COMBINED)
    matching_blobs = set()
    for index in range(0, len(blobs), 256):
        result = _run("git", "grep", *grep_options, *blobs[index:index + 256], "--", check=False)
        if result.returncode not in (0, 1):
            raise RuntimeError(result.stderr.decode(errors="replace"))
        matching_blobs.update(result.stdout.split(b"\0"))
    matching_blobs.discard(b"")
    if not matching_blobs:
        return []

    findings = set()
    reviewed_blobs: dict[tuple[bytes, str], bool] = {}
    for commit_bytes in commits:
        commit = commit_bytes.decode("ascii")
        entries = _run("git", "ls-tree", "-rz", commit).stdout
        paths = []
        for entry in entries.split(b"\0"):
            if not entry:
                continue
            header, raw_path = entry.split(b"\t", 1)
            mode, _, blob = header.split()
            if not mode.startswith(b"100") or blob not in matching_blobs:
                continue
            path = raw_path.decode("utf-8", errors="surrogateescape")
            if path in REVIEWED_DOCUMENTATION:
                key = (blob, path)
                if key not in reviewed_blobs:
                    content = _run("git", "cat-file", "blob", blob.decode("ascii")).stdout.decode("utf-8")
                    reviewed_blobs[key] = not unreviewed_kinds(path, content)
                if reviewed_blobs[key]:
                    continue
            paths.append(path)
        if not paths:
            continue
        # The commit/path lookup preserves Git's binary and attribute handling.
        result = _run("git", "--literal-pathspecs", "grep", "-I", *grep_options, commit, "--", *paths, check=False)
        if result.returncode not in (0, 1):
            raise RuntimeError(result.stderr.decode(errors="replace"))
        for raw in result.stdout.decode(errors="replace").split("\0"):
            if raw:
                findings.add(f"{commit[:12]}:{raw.split(':', 1)[1]}")
    return sorted(findings)


def scan() -> list[str]:
    findings: set[str] = set()
    worktree_files = _run(
        "git",
        "ls-files",
        "-co",
        "--exclude-standard",
        "-z",
    ).stdout.split(b"\0")
    for encoded in worktree_files:
        if not encoded:
            continue
        relative = encoded.decode("utf-8", errors="surrogateescape")
        try:
            content = (ROOT / relative).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if unreviewed_kinds(relative, content):
            findings.add(f"worktree:{relative}")

    findings.update(scan_history())
    return sorted(findings)


if __name__ == "__main__":
    matches = scan()
    if matches:
        print("High-confidence secret candidates found (values suppressed):")
        print(*matches, sep="\n- ")
        raise SystemExit(1)
    print("Secret scan passed")
    raise SystemExit(0)
