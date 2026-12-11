"""Unit tests for per-repository merge rule matching and persistence."""
import json

import pytest

from services.git.command import GitError
from services.git.merge_rules import (
    MAX_RULES, blocked_rule, matches, normalize_rules, read_rules, write_rules,
)


def test_matches_literal_branch_names():
    assert matches('dev', 'dev')
    assert not matches('dev', 'develop')
    assert not matches('dev', 'feature/dev')
    assert not matches('release/1.0', 'release/10')


def test_matches_wildcard_covers_slashes_and_every_position():
    assert matches('feature/*', 'feature/login')
    assert matches('feature/*', 'feature/a/b')
    assert not matches('feature/*', 'hotfix/login')
    assert matches('*fix', 'hotfix')
    assert matches('*/hotfix', 'a/hotfix')
    assert matches('*', 'anything')


def test_matches_treats_regex_characters_literally():
    assert matches('v1.0', 'v1.0')
    assert not matches('v1.0', 'v1x0')
    assert not matches('a+b', 'aab')
    assert not matches('(x)', 'x')


def test_empty_pattern_never_blocks():
    assert not matches('', 'main')
    assert not matches('', '')


def test_normalize_rules_trims_and_deduplicates():
    assert normalize_rules([
        {'source': ' dev ', 'target': ' feature/* '},
        {'source': 'dev', 'target': 'feature/*'},
        {'source': 'hotfix', 'target': 'main'},
    ]) == [{'source': 'dev', 'target': 'feature/*'}, {'source': 'hotfix', 'target': 'main'}]


def test_normalize_rules_accepts_empty_list_and_rejects_bad_input():
    assert normalize_rules([]) == []
    for value in ([{'source': '  ', 'target': 'main'}], [{'source': 'dev'}], ['dev'],
                  'dev', [{'source': 'de\v vx', 'target': 'main'}], 'x' * 256):
        with pytest.raises(GitError) as exc:
            normalize_rules(value)
        assert exc.value.status == 400


def test_normalize_rules_enforces_the_cap():
    rules = [{'source': f'b{index}', 'target': 'main'} for index in range(MAX_RULES + 1)]
    with pytest.raises(GitError) as exc:
        normalize_rules(rules)
    assert exc.value.status == 400
    assert len(normalize_rules(rules[:MAX_RULES])) == MAX_RULES


def test_blocked_rule_reports_the_first_match_only():
    rules = [{'source': 'dev', 'target': 'main'}, {'source': 'dev', 'target': 'feature/*'}]
    assert blocked_rule(rules, 'dev', 'feature/login') == {'source': 'dev', 'target': 'feature/*'}
    assert blocked_rule(rules, 'hotfix', 'main') is None
    assert blocked_rule([], 'dev', 'main') is None


def test_rules_round_trip_through_the_repository_metadata(tmp_path):
    assert read_rules(tmp_path) == []
    write_rules(tmp_path, [{'source': 'dev', 'target': 'feature/*'}])
    assert read_rules(tmp_path) == [{'source': 'dev', 'target': 'feature/*'}]
    assert json.loads((tmp_path / 'workstep-merge-rules.json').read_text()) == [
        {'source': 'dev', 'target': 'feature/*'}]
    write_rules(tmp_path, [])
    assert read_rules(tmp_path) == []


def test_read_rules_reports_corrupt_metadata_as_conflict(tmp_path):
    (tmp_path / 'workstep-merge-rules.json').write_text('{not json')
    with pytest.raises(GitError) as exc:
        read_rules(tmp_path)
    assert exc.value.status == 409
    (tmp_path / 'workstep-merge-rules.json').write_text('{"source": "dev"}')
    with pytest.raises(GitError) as exc:
        read_rules(tmp_path)
    assert exc.value.status == 409


def test_rules_file_refuses_to_follow_a_symlink(tmp_path):
    import os
    real = tmp_path / 'elsewhere.json'
    real.write_text('[]')
    os.symlink(real, tmp_path / 'workstep-merge-rules.json')
    with pytest.raises(GitError) as exc:
        read_rules(tmp_path)
    assert exc.value.status == 409
    with pytest.raises(GitError):
        write_rules(tmp_path, [])