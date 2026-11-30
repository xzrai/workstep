"""Stable scoring and real routing tests; no model/network access."""
import asyncio
import copy
import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'decision_evaluation.py'
spec = importlib.util.spec_from_file_location('decision_evaluation', SCRIPT)
evaluation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluation)


def test_standard_fixture_is_complete_and_covers_every_command():
    suite = evaluation.load_suite()
    cases = suite['cases']
    assert len(cases) == 166
    assert sum(c['kind'] == 'ui_command' for c in cases) == 126
    assert sum(len(c['steps']) > 1 for c in cases) == 21
    assert {s['command_id'] for c in cases for s in c['steps']} == {c['id'] for c in suite['catalog']}
    assert suite['threshold'] == .9
    assert suite['planner']['model'] == 'gpt-6.2-sol'


def test_fixture_change_is_detected_before_any_model_call(tmp_path):
    data = evaluation.DATA.read_bytes()
    tampered = tmp_path / evaluation.DATA.name
    tampered.write_bytes(data.replace('打开数字中枢'.encode(), '关闭数字中枢'.encode(), 1))
    with pytest.raises(ValueError, match='hash'):
        evaluation.load_suite(tampered)


@pytest.mark.parametrize('bad', [True, float('nan'), -1, 1.1])
def test_invalid_gate_probabilities_fail_closed(bad):
    suite = evaluation.load_suite()
    choices = list(suite['gate']['question']['criteria'])
    raw = {'answers': {'kind': {'type': 'choice', 'choice': choices[0],
                               'probabilities': {choices[0]: bad, choices[1]: 0}}}}
    with pytest.raises(ValueError):
        evaluation.normalize_gate(raw, suite)


def test_response_protocols_use_the_same_semantic_gate():
    suite = evaluation.load_suite()
    choices = list(suite['gate']['question']['criteria'])
    native = {'answers': {'kind': {'type': 'choice', 'choice': choices[0],
                                  'probabilities': {choices[0]: .91, choices[1]: .09}}}}
    openai = {'answers': [{'name': 'kind', 'type': 'choice', 'choice': choices[0],
                          'probabilities': [{'value': choices[0], 'probability': .91},
                                            {'value': choices[1], 'probability': .09}]}]}
    assert evaluation.normalize_gate(native, suite) == evaluation.normalize_gate(openai, suite)


def tiny_suite():
    suite = copy.deepcopy(evaluation.load_suite())
    by_id = {c['id']: c for c in suite['cases']}
    suite['cases'] = [by_id[k] for k in ('catalog_001', 'chat_11', 'other_05')]
    return suite


def test_only_accepted_gate_calls_planner_and_non_ui_subtypes_are_not_errors():
    suite = tiny_suite()
    positive, negative = list(suite['gate']['question']['criteria'])
    planner_calls = []

    async def decide(text):
        # One actual UI request, one correctly rejected translation, one false positive.
        choice = negative if text.startswith('请翻译') else positive
        return {'choice': choice, 'probability': .99}

    async def plan(text):
        planner_calls.append(text)
        if text.startswith('删除'):
            return {'kind': 'other_command', 'steps': []}
        return {'kind': 'ui_command', 'steps': [
            {'category': 'navigation', 'command_id': 'page.hub.open', 'option': None}]}

    rows = asyncio.run(evaluation.run_suite(suite, decide, plan))
    summary = evaluation.summarize(suite, rows, 'pipeline')
    assert len(planner_calls) == 2
    assert suite['cases'][1]['text'] not in planner_calls
    assert summary['ui_full_plan'] == {'correct': 1, 'total': 1}
    assert summary['non_ui_no_action_plan'] == {'correct': 2, 'total': 2}
    assert summary['gate_non_ui_passed'] == 1
    assert summary['wrong_ready_plans'] == 0
    assert not summary['standard_complete']  # Subsets can never claim a standard run.


def test_low_probability_fallback_is_not_ui_success():
    suite = tiny_suite()

    async def decide(_):
        return {'choice': suite['gate']['execute_choice'], 'probability': .89}

    async def forbidden(_):
        pytest.fail('A rejected gate must not call the planner')

    rows = asyncio.run(evaluation.run_suite(suite, decide, forbidden))
    summary = evaluation.summarize(suite, rows, 'pipeline')
    assert summary['ui_full_plan'] == {'correct': 0, 'total': 1}
    assert summary['gate_ui_fallback'] == 1


def test_incomplete_and_error_runs_keep_the_full_denominator():
    suite = evaluation.load_suite()
    summary = evaluation.summarize(suite, [], 'pipeline')
    assert not summary['complete'] and not summary['standard_complete']
    assert summary['ui_full_plan'] == {'correct': 0, 'total': 126}
    assert summary['multi_full_plan'] == {'correct': 0, 'total': 21}
    assert summary['non_ui_no_action_plan'] == {'correct': 0, 'total': 40}


def test_unknown_and_duplicate_result_ids_are_rejected():
    suite = tiny_suite()
    with pytest.raises(ValueError):
        evaluation.summarize(suite, [{'case': 'invented'}], 'pipeline')
    with pytest.raises(ValueError):
        evaluation.summarize(suite, [{'case': 'chat_11'}] * 2, 'pipeline')


def test_wrong_order_duplicate_actions_and_invalid_target_do_not_pass():
    suite = evaluation.load_suite()
    target = next(c for c in suite['cases'] if c['id'] == 'repeat_02')
    plan = {'kind': 'ui_command', 'steps': [
        {'category': 'configuration', 'command_id': 'chat.model.select', 'option': 'gpt62'},
        {'category': 'configuration', 'command_id': 'chat.model.select', 'option': 'gpt61'}]}
    assert evaluation.validate_plan(plan, suite)
    assert [{'command_id': x['command_id'], 'option': x['option']} for x in plan['steps']] != target['steps']
    plan['steps'][0]['option'] = 'made_up_model'
    assert not evaluation.validate_plan(plan, suite)
    plan['steps'][0]['option'] = 'gpt62'
    plan['steps'][0]['category'] = 'settings'
    assert not evaluation.validate_plan(plan, suite)


def test_complete_gate_track_never_claims_pipeline_plan_success():
    suite = tiny_suite()

    async def decide(_):
        return {'choice': suite['gate']['execute_choice'], 'probability': .99}

    rows = asyncio.run(evaluation.run_suite(suite, decide, mode='gate'))
    report = evaluation.summarize(suite, rows, 'gate')
    assert report['complete']
    assert report['ui_full_plan'] is None


def test_output_must_be_new_and_under_repository_tmp(tmp_path):
    with pytest.raises(ValueError, match='tmp'):
        evaluation.prepare_output(tmp_path / 'outside')


def test_planner_failure_does_not_become_a_decision_model_error():
    suite = tiny_suite()

    async def decide(text):
        positive, negative = list(suite['gate']['question']['criteria'])
        return {'choice': positive if text == suite['cases'][0]['text'] else negative, 'probability': .99}

    async def fail(_):
        raise RuntimeError('private upstream error that must not enter results')

    rows = asyncio.run(evaluation.run_suite(suite, decide, fail))
    result = evaluation.summarize(suite, rows, 'pipeline')
    assert result['gate_raw_correct'] == 3
    assert result['ui_full_plan']['correct'] == 0
    assert rows[0]['error_stage'] == 'planner'
    assert 'private upstream' not in str(rows)


def test_three_upstream_errors_stop_without_losing_unrun_cases():
    suite = evaluation.load_suite()

    async def fail(_):
        raise RuntimeError('failure')

    rows = asyncio.run(evaluation.run_suite(suite, fail, mode='gate'))
    result = evaluation.summarize(suite, rows, 'gate')
    assert len(rows) == 3
    assert result['gate_raw_total'] == 166
    assert result['gate_raw_correct'] == 0
    assert not result['complete']


def test_http_adapter_preserves_frozen_payloads_and_real_branching(monkeypatch):
    import httpx
    import json
    from services.config import config_store
    suite = tiny_suite()
    provider = {'id': 'test', 'name': 'Test', 'enabled': True, 'type': 'custom',
                'protocols': ['openai_responses'], 'base_url': 'https://models.invalid/v1',
                'api_key': 'test-only-secret-canary'}
    monkeypatch.setattr(config_store, 'get_providers', lambda **_: [provider])
    decision = evaluation.HttpModel('test', 'test-decider', 'openai', suite)
    planner = evaluation.HttpModel('test', suite['planner']['model'], 'planner', suite)
    calls = []

    def handle(request):
        data = json.loads(request.content)
        calls.append(request.url.path)
        if request.url.path.endswith('decisions'):
            q = data['questions'][0]
            assert q['instructions'] == suite['gate']['question']['instructions']
            assert {x['value']: x['description'] for x in q['choices']} == suite['gate']['question']['criteria']
            assert data['input'].startswith(suite['gate']['input_prefix'])
            first, second = list(suite['gate']['question']['criteria'])
            choice = first if suite['cases'][0]['text'] in data['input'] else second
            return httpx.Response(200, json={'answers': [{'name': 'kind', 'type': 'choice', 'choice': choice,
                'probabilities': [{'value': x, 'probability': .99 if x == choice else .01} for x in (first, second)]}]})
        assert data['model'] == suite['planner']['model']
        assert data['input'][0]['content'] == suite['planner']['prompt']
        assert data['text']['format']['schema'] == suite['planner']['schema']
        return httpx.Response(200, json={'status': 'completed', 'output': [{'content': [
            {'type': 'output_text', 'text': json.dumps({'kind': 'ui_command', 'steps': [
                {'category': 'navigation', 'command_id': 'page.hub.open', 'option': None}]})}]}]})

    async def execute():
        await decision.close()
        await planner.close()
        decision.client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        planner.client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        try:
            return await evaluation.run_suite(suite, decision, planner)
        finally:
            await decision.close()
            await planner.close()

    rows = asyncio.run(execute())
    assert calls == ['/v1/decisions', '/v1/responses', '/v1/decisions', '/v1/decisions']
    assert 'test-only-secret-canary' not in json.dumps(rows)


def test_systemone_adapter_keeps_native_question_and_input(monkeypatch):
    import httpx
    import json
    from services.config import config_store
    suite = tiny_suite()
    provider = {'id': 'test', 'enabled': True, 'type': 'custom', 'base_url': 'https://models.invalid/v1'}
    monkeypatch.setattr(config_store, 'get_providers', lambda **_: [provider])
    model = evaluation.HttpModel('test', 'native-model', 'systemone', suite)
    first, second = list(suite['gate']['question']['criteria'])

    def handle(request):
        payload = json.loads(request.content)
        assert request.url.path == '/v1/systemone'
        assert payload['state'] == suite['gate']['input_prefix'] + '打开设置' + suite['gate']['input_suffix']
        assert payload['questions'] == {'kind': suite['gate']['question']}
        return httpx.Response(200, json={'answers': {'kind': {'type': 'choice', 'choice': first,
            'probabilities': {first: .9, second: .1}}}})

    async def execute():
        await model.close()
        model.client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        try:
            return await model('打开设置')
        finally:
            await model.close()

    assert asyncio.run(execute()) == {'choice': first, 'probability': .9}


def test_check_cli_does_not_construct_models(monkeypatch, capsys):
    import json
    import sys

    def forbidden(*args, **kwargs):
        pytest.fail('Offline fixture checking must not read model credentials')

    monkeypatch.setattr(evaluation, 'HttpModel', forbidden)
    monkeypatch.setattr(evaluation, 'ManagedModel', forbidden)
    monkeypatch.setattr(sys, 'argv', [str(SCRIPT), '--check'])
    assert evaluation.main() == 0
    assert json.loads(capsys.readouterr().out)['cases'] == 166
