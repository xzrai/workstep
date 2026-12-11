"""Per-repository merge rules that refuse merging one branch into another.

A rule ``{source, target}`` means "``source`` must not be merged into ``target``".
Both sides are branch-name patterns where ``*`` matches any characters, ``/``
included, so ``feature/*`` covers ``feature/login`` and ``feature/a/b``. ``*``
is never a legal Git refname character, so using it as a wildcard is unambiguous.
"""
import json
import os
import re
import tempfile
from pathlib import Path

from .command import GitError

RULE_FILE = 'workstep-merge-rules.json'
MAX_RULES = 50
MAX_PATTERN = 255


def compile_pattern(pattern):
    """Translate a ``*`` wildcard pattern into an anchored regular expression."""
    return re.compile(re.escape(pattern).replace(r'\*', '.*'))


def matches(pattern, branch):
    """True when ``branch`` is covered by ``pattern``. An empty pattern never matches."""
    if not pattern:
        return False
    return compile_pattern(pattern).fullmatch(branch) is not None


def _clean_pattern(value, field):
    if not isinstance(value, str):
        raise GitError(f'Merge rule {field} must be a branch name.', 400)
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise GitError(f'Merge rule {field} cannot contain control characters.', 400)
    pattern = value.strip()
    if not pattern:
        raise GitError(f'Merge rule {field} cannot be empty.', 400)
    if len(pattern) > MAX_PATTERN:
        raise GitError(f'Merge rule {field} cannot exceed {MAX_PATTERN} characters.', 400)
    return pattern


def normalize_rules(value):
    """Validate a rule list, drop blanks and duplicates, and return it normalized."""
    if not isinstance(value, list):
        raise GitError('Merge rules must be a list.', 400)
    if len(value) > MAX_RULES:
        raise GitError(f'A repository cannot have more than {MAX_RULES} merge rules.', 400)
    rules, seen = [], set()
    for item in value:
        if not isinstance(item, dict):
            raise GitError('Merge rules must be objects with source and target.', 400)
        rule = {'source': _clean_pattern(item.get('source'), 'source'),
                'target': _clean_pattern(item.get('target'), 'target')}
        if (rule['source'], rule['target']) in seen:
            continue
        seen.add((rule['source'], rule['target']))
        rules.append(rule)
    return rules


def blocked_rule(rules, source, target):
    """Return the first rule that forbids merging ``source`` into ``target``."""
    return next((rule for rule in rules
                 if matches(rule['source'], source) and matches(rule['target'], target)), None)


def _rules_file(common_dir):
    file = Path(common_dir) / RULE_FILE
    if file.is_symlink():
        raise GitError('The merge rule file cannot be a symbolic link.', 409)
    return file


def read_rules(common_dir):
    file = _rules_file(common_dir)
    if not file.exists():
        return []
    try:
        value = json.loads(file.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise GitError('Merge rules cannot be read, please check repository metadata.', 409) from exc
    if not isinstance(value, list):
        raise GitError('Invalid merge rule format.', 409)
    try:
        return normalize_rules(value)
    except GitError as exc:
        raise GitError('Invalid merge rule format.', 409) from exc


def write_rules(common_dir, rules):
    file = _rules_file(common_dir)
    fd, temporary = tempfile.mkstemp(prefix='workstep-merge-rules-', dir=common_dir)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(rules, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, file)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)