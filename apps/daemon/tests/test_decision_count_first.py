import asyncio
import copy
import json

from services.decision_evaluation import load_suite, run_suite, summarize


def evaluate(identifier, choices):
    suite = copy.deepcopy(load_suite())
    suite['cases'] = [next(c for c in suite['cases'] if c['id'] == identifier)]
    answers = iter(choices)
    calls = []

    async def gate(_):
        return {'choice': suite['gate']['execute_choice'], 'probability': .99}

    async def choose(state, question):
        calls.append((state, question))
        return {'choice': next(answers), 'probability': .99}

    rows = asyncio.run(run_suite(suite, gate, mode='counted', choose=choose))
    return suite, rows, calls


def test_count_precedes_ordered_hierarchy_and_no_end_question_is_asked():
    suite, rows, calls = evaluate('multi_01', ['2', 'creation', 'create.session',
                                           'configuration', 'chat.model.select', 'gpt61'])
    assert rows[0]['output_steps'] == suite['cases'][0]['steps']
    assert rows[0]['stop_reason'] == 'count_complete'
    assert rows[0]['predicted_count'] == 2
    assert len(calls) == 6
    assert len(calls[0][1]['criteria']) == 7
    assert all('__end__' not in q['criteria'] for _, q in calls)
    context = calls[-1][0].split('<decision_progress>\n')[1].split('\n\n', 1)[1].split('</decision_progress>')[0]
    assert json.loads(context)['operation_count'] == 2
    report = summarize(suite, rows, 'counted')
    assert report['ui_full_plan']['correct'] == 1
    assert report['hierarchy_stages']['category'] == {'correct': 2, 'total': 2, 'attempted': 2}
    assert report['hierarchy_stages']['count'] == {'correct': 1, 'total': 1, 'attempted': 1}
    assert 'end' not in report['hierarchy_stages']


def test_same_command_repeats_are_kept_at_their_numbered_positions():
    suite, rows, _ = evaluate('repeat_02', ['2', 'configuration', 'chat.model.select', 'gpt61',
                                         'configuration', 'chat.model.select', 'gpt62'])
    assert rows[0]['output_steps'] == suite['cases'][0]['steps']


def test_wrong_count_is_scored_separately_from_valid_structure():
    suite, rows, _ = evaluate('multi_01', ['1', 'creation', 'create.session'])
    report = summarize(suite, rows, 'counted')
    assert report['hierarchy_stages']['count']['correct'] == 0
    assert report['ui_full_plan']['correct'] == 0
    assert report['wrong_ready_plans'] == 1


def test_unknown_count_and_partial_recognition_never_publish_actions():
    _, rows, calls = evaluate('multi_01', ['__unknown__'])
    assert len(calls) == 1
    assert rows[0]['output_steps'] == []
    _, rows, _ = evaluate('multi_01', ['2', 'creation', 'create.session', '__unknown__'])
    assert rows[0]['recognized_steps'] == [{'command_id': 'create.session', 'option': None}]
    assert rows[0]['output_steps'] == []
