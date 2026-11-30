"""Bounded, ordered Choice-only UI recognition; never executes the proposed actions."""
import hashlib
import json
from pathlib import Path
import time

from services.prompt_sections import prompt_context, prompt_section

PROFILE = Path(__file__).resolve().parents[1] / 'data/decision-evaluation/decision_ui_hierarchy_v1.json'


def load_profile(path=None):
    path = path or PROFILE
    content = path.read_bytes()
    manifest = json.loads(path.with_suffix('.manifest.json').read_text())
    if hashlib.sha256(content).hexdigest() != manifest['sha256']:
        raise ValueError('Hierarchy profile hash mismatch')
    result = json.loads(content)
    if result['id'] != manifest['profile']:
        raise ValueError('Invalid hierarchy profile identity')
    result['_sha256'] = manifest['sha256']
    return result


async def recognize(text, suite, choose, trace, steps, *, counted=False):
    profile = suite['counted' if counted else 'hierarchy']
    commands = {c['id']: c for c in suite['catalog']}
    reason = 'unknown'
    count = None

    async def ask(stage, criteria, category=None, command=None):
        context = {'operation_number': len(steps) + 1, 'recognized_operations': [
            {**s, 'name': commands[s['command_id']]['name'],
             'option_name': suite['options'].get(s['command_id'], {}).get(s['option'])} for s in steps],
            'current_category': category, 'current_command': command}
        if counted:
            context['operation_count'] = count
        state = prompt_section('user_message', text) + '\n' + prompt_context(
            context, 'decision_progress', description=profile['progress_description'])
        question = {'type': 'choice', 'instructions': profile[f'{stage}_instructions'], 'criteria': criteria}
        item = {'stage': stage, 'slot': len(steps), 'category': category, 'command_id': command,
                'choice': None, 'probability': None, 'elapsed_ms': None}
        trace.append(item)
        start = time.monotonic()
        try:
            answer = await choose(state, question)
            if answer['choice'] not in criteria:
                raise ValueError('Invalid hierarchy choice')
            item.update(answer)
            return answer['choice'] if answer['probability'] >= profile['stage_threshold'] else '__low__'
        except Exception as exc:
            item['error'] = type(exc).__name__
            raise
        finally:
            item['elapsed_ms'] = round((time.monotonic() - start) * 1000, 2)

    if counted:
        value = await ask('count', profile['count_choices'])
        if value in ('__unknown__', '__low__'):
            return steps, 'low_probability' if value == '__low__' else 'unknown'
        count = int(value)
    for position in range(count if counted else profile['max_steps'] + 1):
        categories = dict(profile['categories'])
        if not counted:
            categories['__end__'] = '没有下一条操作；原句明确要求的全部操作都已逐条记录。'
        categories['__unknown__'] = ('无法判断当前操作的大类或不在支持范围。' if counted else
                                    '仍有未处理的操作，但无法判断所属大类或不在支持范围。')
        category = await ask('category', categories)
        if category == '__end__':
            return steps, 'end' if steps else 'empty'
        if category in ('__unknown__', '__low__'):
            reason = 'low_probability' if category == '__low__' else 'unknown'
            break
        if not counted and position == profile['max_steps']:
            reason = 'limit'
            break
        command = await ask('command', {**{c['id']: c['name'] for c in commands.values() if c['category'] == category},
                                       '__unknown__': '无法匹配当前操作的具体命令。'}, category)
        if command in ('__unknown__', '__low__'):
            reason = 'low_probability' if command == '__low__' else 'unknown'
            break
        option = None
        if command in suite['options']:
            option = await ask('option', suite['options'][command], category, command)
            if option == '__low__':
                reason = 'low_probability'
                break
        steps.append({'command_id': command, 'option': option})
    else:
        if counted:
            return steps, 'count_complete'
    return steps, reason


def score_stages(suite, rows, *, counted=False):
    cases = {c['id']: c for c in suite['cases']}
    commands = {c['id']: c for c in suite['catalog']}
    ui_cases = [c for c in cases.values() if c['kind'] == 'ui_command']
    totals = {'category': sum(len(c['steps']) + (not counted) for c in ui_cases),
              'command': sum(len(c['steps']) for c in ui_cases),
              'option': sum(s['command_id'] in suite['options'] for c in ui_cases for s in c['steps']),
              'end': len(ui_cases), 'count': len(ui_cases)}
    if counted:
        del totals['end']
    scores = {k: {'correct': 0, 'total': v, 'attempted': 0} for k, v in totals.items()}
    for row in rows:
        case = cases[row['case']]
        if case['kind'] != 'ui_command':
            continue
        golden = case['steps']
        if not counted and row.get('gate_passed'):
            scores['count']['attempted'] += 1
            scores['count']['correct'] += row.get('stop_reason') == 'end' and len(row['output_steps']) == len(golden)
        for item in row.get('hierarchy_trace', []):
            stage, slot = item['stage'], item['slot']
            scores[stage]['attempted'] += 1
            expected = golden[slot] if slot < len(golden) else None
            valid = not item.get('error') and item['probability'] >= suite['counted' if counted else 'hierarchy']['stage_threshold']
            if stage == 'count':
                scores[stage]['correct'] += valid and item['choice'] == str(len(golden))
            elif stage == 'category':
                expected_category = commands[expected['command_id']]['category'] if expected else '__end__'
                scores[stage]['correct'] += valid and item['choice'] == expected_category and slot <= len(golden)
                if not counted and item['choice'] == '__end__':
                    scores['end']['attempted'] += 1
                    scores['end']['correct'] += valid and slot == len(golden)
            elif stage == 'command':
                scores[stage]['correct'] += bool(valid and expected and item['choice'] == expected['command_id'])
            else:
                scores[stage]['correct'] += bool(valid and expected and item['command_id'] == expected['command_id']
                                                and item['choice'] == expected['option'])
    return scores
