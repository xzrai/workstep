import asyncio
import copy

import pytest

from services.decision_evaluation import load_suite, run_suite, summarize


def run_case(identifier, choices):
    suite = copy.deepcopy(load_suite())
    suite['cases'] = [next(c for c in suite['cases'] if c['id'] == identifier)]
    calls = []
    answers = iter(choices)

    async def gate(_):
        return {'choice': suite['gate']['execute_choice'], 'probability': .99}

    async def choose(state, question):
        calls.append((state, question))
        value = next(answers)
        if isinstance(value, Exception):
            raise value
        return {'choice': value, 'probability': .99}

    rows = asyncio.run(run_suite(suite, gate, mode='hierarchy', choose=choose))
    return suite, rows, calls


def test_repeated_category_is_selected_in_order_and_finished_explicitly():
    suite, rows, calls = run_case('multi_05', [
        'creation', 'create.session', 'configuration', 'chat.model.select', 'gpt62',
        'configuration', 'chat.thinking.select', 'high', '__end__'])
    row, = rows
    assert row['output_steps'] == suite['cases'][0]['steps']
    assert row['dispatch'] == 'ui_plan'
    assert not row['planner_called']
    assert len(calls[0][1]['criteria']) == 12
    assert set(calls[1][1]['criteria']) == {'create.session', 'create.project_form', 'create.workflow_form', '__unknown__'}
    assert set(calls[4][1]['criteria']) == set(suite['options']['chat.model.select'])
    assert '<user_message>\n' in calls[0][0]
    assert '<decision_progress>\n' in calls[-1][0]
    assert 'chat.thinking.select' in calls[-1][0]
    report = summarize(suite, rows, 'hierarchy')
    assert report['multi_full_plan'] == {'correct': 1, 'total': 1}
    assert report['hierarchy_stages']['category'] == {'correct': 4, 'total': 4, 'attempted': 4}
    assert report['hierarchy_stages']['count']['correct'] == 1


def test_same_command_can_repeat_with_different_options():
    suite, rows, _ = run_case('repeat_02', [
        'configuration', 'chat.model.select', 'gpt61',
        'configuration', 'chat.model.select', 'gpt62', '__end__'])
    assert rows[0]['output_steps'] == suite['cases'][0]['steps']
    assert len(rows[0]['output_steps']) == 2


def test_wrong_order_is_not_a_correct_plan():
    suite, rows, _ = run_case('multi_01', [
        'configuration', 'chat.model.select', 'gpt61', 'creation', 'create.session', '__end__'])
    report = summarize(suite, rows, 'hierarchy')
    assert report['ui_full_plan']['correct'] == 0
    assert report['wrong_ready_plans'] == 1


@pytest.mark.parametrize('choices,reason', [
    (['__end__'], 'empty'),
    (['__unknown__'], 'unknown'),
    (['configuration', '__unknown__'], 'unknown'),
    (['creation', 'create.session', '__unknown__'], 'unknown'),
])
def test_uncertain_and_empty_plans_never_publish_partial_actions(choices, reason):
    suite, rows, _ = run_case('multi_01', choices)
    assert rows[0]['dispatch'] == 'hierarchy_fallback'
    assert rows[0]['output_steps'] == []
    assert rows[0]['stop_reason'] == reason
    assert summarize(suite, rows, 'hierarchy')['ui_full_plan']['correct'] == 0


def test_missing_model_uses_picker_option():
    suite = load_suite()
    case = next(c for c in suite['cases'] if c['steps'] == [{'command_id': 'chat.model.select', 'option': '__pick__'}])
    _, rows, _ = run_case(case['id'], ['configuration', 'chat.model.select', '__pick__', '__end__'])
    assert rows[0]['output_steps'] == case['steps']


def test_six_actions_require_end_and_overflow_falls_back():
    choices = ['creation', 'create.session'] * 6 + ['creation']
    _, rows, calls = run_case('multi_01', choices)
    assert len(calls) == 13
    assert rows[0]['stop_reason'] == 'limit'
    assert rows[0]['output_steps'] == []


def test_stage_errors_retain_trace_without_leaking_upstream_details():
    _, rows, _ = run_case('multi_01', ['creation', RuntimeError('secret upstream body')])
    assert rows[0]['error_stage'] == 'command'
    assert rows[0]['hierarchy_trace'][-1]['error'] == 'RuntimeError'
    assert 'secret upstream body' not in str(rows)


def test_error_after_a_recognized_operation_retains_diagnostics_but_no_partial_plan():
    _, rows, _ = run_case('multi_01', ['creation', 'create.session', RuntimeError('private')])
    assert rows[0]['recognized_steps'] == [{'command_id': 'create.session', 'option': None}]
    assert rows[0]['output_steps'] == []


def test_low_probability_stage_preserves_answer_but_rejects_plan():
    suite = load_suite()
    suite['cases'] = suite['cases'][:1]

    async def gate(_):
        return {'choice': suite['gate']['execute_choice'], 'probability': .99}

    async def choose(*_):
        return {'choice': 'navigation', 'probability': .49}

    rows = asyncio.run(run_suite(suite, gate, mode='hierarchy', choose=choose))
    assert rows[0]['stop_reason'] == 'low_probability'
    assert rows[0]['hierarchy_trace'][0]['choice'] == 'navigation'
    assert rows[0]['output_steps'] == []


def test_hierarchy_profile_changes_are_detected(tmp_path, monkeypatch):
    from services import decision_hierarchy
    original = decision_hierarchy.PROFILE
    altered = tmp_path / original.name
    altered.write_bytes(original.read_bytes().replace(b'0.5', b'0.4', 1))
    altered.with_suffix('.manifest.json').write_bytes(original.with_suffix('.manifest.json').read_bytes())
    monkeypatch.setattr(decision_hierarchy, 'PROFILE', altered)
    with pytest.raises(ValueError, match='hash'):
        load_suite()


def test_rejected_gate_never_calls_hierarchy_and_totals_still_include_ui_cases():
    suite = load_suite()

    async def gate(_):
        return {'choice': '不执行界面操作', 'probability': .99}

    async def forbidden(*_):
        pytest.fail('rejected gate called hierarchy')

    rows = asyncio.run(run_suite(suite, gate, mode='hierarchy', choose=forbidden))
    report = summarize(suite, rows, 'hierarchy')
    assert report['ui_full_plan'] == {'correct': 0, 'total': 126}
    assert report['hierarchy_stages']['count'] == {'correct': 0, 'total': 126, 'attempted': 0}
    assert report['non_ui_no_action_plan'] == {'correct': 40, 'total': 40}
