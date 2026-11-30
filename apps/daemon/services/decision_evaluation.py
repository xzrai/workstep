"""Frozen decision evaluation data, normalization, routing and scoring."""
import hashlib
import json
import math
from pathlib import Path
import statistics
import time

DATA = Path(__file__).resolve().parents[1] / 'data/decision-evaluation/decision_ui_v1.json'
MANIFEST = DATA.with_suffix('.manifest.json')


def load_suite(path=DATA):
    manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
    content = Path(path).read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    if digest != manifest['sha256']:
        raise ValueError('Standard suite hash mismatch; create a new version instead of editing v1')
    suite = json.loads(content)
    cases, commands = suite['cases'], {c['id']: c for c in suite['catalog']}
    if suite['id'] != manifest['suite'] or len({c['id'] for c in cases}) != len(cases):
        raise ValueError('Invalid suite identity or duplicate cases')
    for case in cases:
        if (case['kind'] == 'ui_command') != bool(case['steps']):
            raise ValueError('Invalid golden route')
        plan = {'kind': case['kind'], 'steps': [dict(s, category=commands[s['command_id']]['category']) for s in case['steps']]}
        if not validate_plan(plan, suite):
            raise ValueError('Invalid golden command or target')
    suite['_sha256'] = digest
    from services.decision_hierarchy import load_profile
    suite['hierarchy'] = load_profile()
    suite['counted'] = load_profile(DATA.with_name('decision_ui_count_first_v1.json'))
    if suite['hierarchy']['suite_sha256'] != digest:
        raise ValueError('Hierarchy profile does not match the frozen suite')
    if suite['counted']['suite_sha256'] != digest:
        raise ValueError('Count-first profile does not match the frozen suite')
    return suite


def normalize_gate(result, suite):
    return normalize_choice(result, suite['gate']['question'])


def normalize_choice(result, question):
    answers = result['answers']
    if isinstance(answers, list):
        if len(answers) != 1 or answers[0].get('name') != 'kind':
            raise ValueError('Invalid decision answer names')
        answer = dict(answers[0])
        items = answer.get('probabilities', [])
        if not isinstance(items, list) or len({x['value'] for x in items}) != len(items):
            raise ValueError('Invalid probability distribution')
        answer['probabilities'] = {x['value']: x['probability'] for x in items}
    else:
        answer = answers['kind']
    options = question['criteria']
    probabilities = answer['probabilities']
    if answer.get('type') != 'choice' or answer['choice'] not in options or set(probabilities) != set(options):
        raise ValueError('Invalid decision choice')
    if any(isinstance(p, bool) or not isinstance(p, (float, int)) or not math.isfinite(p) or not 0 <= p <= 1
           for p in probabilities.values()):
        raise ValueError('Invalid decision probability')
    if not math.isclose(sum(probabilities.values()), 1, abs_tol=.02):
        raise ValueError('Invalid probability distribution total')
    return {'choice': answer['choice'], 'probability': probabilities[answer['choice']]}


def validate_plan(plan, suite):
    if not isinstance(plan, dict) or set(plan) != {'kind', 'steps'}:
        return False
    if plan['kind'] not in ('ui_command', 'chat', 'other_command', 'mixed') or not isinstance(plan['steps'], list):
        return False
    if len(plan['steps']) > 6 or (plan['kind'] != 'ui_command' and plan['steps']):
        return False
    commands = {c['id']: c for c in suite['catalog']}
    for step in plan['steps']:
        if not isinstance(step, dict) or set(step) != {'category', 'command_id', 'option'}:
            return False
        command = commands.get(step['command_id'])
        if command is None or step['category'] != command['category']:
            return False
        options = suite['options'].get(command['id'])
        if options is not None:
            if not isinstance(step['option'], str) or step['option'] not in options:
                return False
        elif step['option'] is not None:
            return False
    return True


async def run_suite(suite, decision, planner=None, *, mode='pipeline', on_row=None, choose=None):
    if mode not in ('gate', 'pipeline', 'hierarchy', 'counted') or (mode == 'pipeline' and planner is None):
        raise ValueError('Pipeline mode requires the fixed planner')
    if mode in ('hierarchy', 'counted') and choose is None:
        raise ValueError('Hierarchy mode requires a Choice decision adapter')
    rows, consecutive_errors = [], 0
    for case in suite['cases']:
        start = time.monotonic()
        row = dict(case=case['id'], gate_raw_correct=False, gate_passed=False, gate_probability=None,
                   planner_called=False, planner_valid=False, gate_ms=None, planner_ms=None,
                   output_steps=[], dispatch='chat_or_llm')
        stage = 'gate'
        try:
            gate_start = time.monotonic()
            answer = await decision(case['text'])
            row['gate_ms'] = round((time.monotonic()-gate_start)*1000, 2)
            is_ui = answer['choice'] == suite['gate']['execute_choice']
            row.update(gate_raw_correct=is_ui == (case['kind'] == 'ui_command'),
                       gate_probability=answer['probability'],
                       gate_passed=is_ui and answer['probability'] >= suite['threshold'])
            if row['gate_passed'] and mode == 'pipeline':
                stage = 'planner'
                row['planner_called'] = True
                plan_start = time.monotonic()
                plan = await planner(case['text'])
                row['planner_ms'] = round((time.monotonic()-plan_start)*1000, 2)
                row['planner_valid'] = validate_plan(plan, suite)
                row['dispatch'] = 'planner_fallback'
                if row['planner_valid'] and plan['kind'] == 'ui_command' and plan['steps']:
                    row['output_steps'] = [{k: s[k] for k in ('command_id', 'option')} for s in plan['steps']]
                    row['dispatch'] = 'ui_plan'
            elif row['gate_passed'] and mode in ('hierarchy', 'counted'):
                from services.decision_hierarchy import recognize
                stage = 'hierarchy'
                row['hierarchy_trace'] = []
                row['recognized_steps'] = []
                proposed, reason = await recognize(case['text'], suite, choose, row['hierarchy_trace'], row['recognized_steps'], counted=mode == 'counted')
                row.update(recognized_steps=proposed, stop_reason=reason, dispatch='hierarchy_fallback')
                if mode == 'counted':
                    value = row['hierarchy_trace'][0]['choice']
                    row['predicted_count'] = int(value) if value and value.isdigit() else None
                plan = {'kind': 'ui_command', 'steps': [dict(s, category=next(
                    c['category'] for c in suite['catalog'] if c['id'] == s['command_id'])) for s in proposed]}
                if reason in ('end', 'count_complete') and proposed and validate_plan(plan, suite):
                    row.update(output_steps=proposed, dispatch='ui_plan')
            elif row['gate_passed']:
                row['dispatch'] = 'gate_only'
            consecutive_errors = 0
        except Exception as exc:
            # Never serialize upstream errors: they can contain URLs or credentials.
            if stage == 'hierarchy' and row.get('hierarchy_trace'):
                stage = row['hierarchy_trace'][-1]['stage']
            row.update(error=type(exc).__name__, error_stage=stage, dispatch='error_fallback')
            consecutive_errors += 1
        row['chain_ms'] = round((time.monotonic()-start)*1000, 2)
        rows.append(row)
        if on_row:
            await on_row(row)
        if consecutive_errors >= 3:
            break
    return rows


def summarize(suite, rows, mode):
    cases = {c['id']: c for c in suite['cases']}
    by_id = {r['case']: r for r in rows}
    if len(by_id) != len(rows) or not set(by_id) <= set(cases):
        raise ValueError('Duplicate or unknown result case IDs')
    def correct(key):
        row = by_id.get(key)
        return bool(row is not None and not row.get('error') and row['output_steps'] == cases[key]['steps'])
    def score(predicate):
        keys = [key for key, c in cases.items() if predicate(c)]
        return {'correct': sum(correct(key) for key in keys), 'total': len(keys)}
    def times(name, predicate=lambda _: True):
        values = sorted(r[name] for r in rows if r.get(name) is not None and predicate(r))
        return {'p50': statistics.median(values), 'p95': values[min(len(values)-1, int(len(values)*.95))]} if values else None
    ui = lambda c: c['kind'] == 'ui_command'
    complete = set(by_id) == set(cases)
    manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
    standard = complete and len(cases) == manifest['counts']['cases'] and suite.get('_sha256') == manifest['sha256']
    from services.decision_hierarchy import score_stages
    profile = suite[mode] if mode in ('hierarchy', 'counted') else None
    return dict(suite=suite['id'], suite_sha256=suite.get('_sha256'), track=mode,
        hierarchy_profile=profile['id'] if profile else None,
        hierarchy_sha256=profile['_sha256'] if profile else None,
        hierarchy_stages=score_stages(suite, rows, counted=mode == 'counted') if profile else None,
        complete=complete, standard_complete=standard, cases_completed=len(rows), cases_planned=len(cases),
        real_ui_executed=False, candidate_data='synthetic', gate_threshold=suite['threshold'],
        gate_raw_correct=sum(r.get('gate_raw_correct', False) and r.get('error_stage') != 'gate' for r in rows),
        gate_raw_total=len(cases),
        gate_passed=sum(r.get('gate_passed', False) for r in rows),
        gate_ui_fallback=sum(key not in by_id or not by_id[key]['gate_passed'] for key, c in cases.items() if ui(c)),
        gate_non_ui_passed=sum(r['gate_passed'] and not ui(cases[r['case']]) for r in rows),
        planner_calls=sum(r['planner_called'] for r in rows),
        ui_full_plan=score(ui) if mode != 'gate' else None,
        single_full_plan=score(lambda c: ui(c) and len(c['steps']) == 1) if mode != 'gate' else None,
        multi_full_plan=score(lambda c: len(c['steps']) > 1) if mode != 'gate' else None,
        non_ui_no_action_plan=score(lambda c: not ui(c)) if mode != 'gate' else None,
        ready_plans=sum(r['dispatch'] == 'ui_plan' for r in rows),
        wrong_ready_plans=sum(r['dispatch'] == 'ui_plan' and not correct(r['case']) for r in rows),
        errors=[r['case'] for r in rows if r.get('error')],
        gate_http_ms=times('gate_ms'), planner_http_ms=times('planner_ms'),
        ready_plan_chain_ms=times('chain_ms', lambda r: r['dispatch'] == 'ui_plan'),
        all_case_chain_ms=times('chain_ms'),
        failed_ui_cases=[key for key, c in cases.items() if ui(c) and not correct(key)] if mode != 'gate' else None)


