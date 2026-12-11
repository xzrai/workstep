"""Versioned UI decision benchmark. Run with the daemon's existing uv environment."""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'apps/daemon'))


from services.decision_evaluation import DATA, MANIFEST, load_suite, normalize_gate, normalize_choice, validate_plan, run_suite, summarize


def prepare_output(path):
    output = Path(path).resolve()
    temporary = (ROOT / 'tmp').resolve()
    if output == temporary or not output.is_relative_to(temporary):
        raise ValueError('Evaluation output must be a new directory under repository tmp/')
    output.mkdir(parents=True, exist_ok=False)
    return output


class HttpModel:
    def __init__(self, selector, model, api, suite):
        import httpx
        from services.config import config_store
        from services.provider_catalog import auth_headers, provider_endpoint_url
        from services.providers import require_managed_model
        providers = [p for p in config_store.get_providers() if p.get('enabled')
                     and (p.get('id') == selector or p.get('name') == selector)]
        if len(providers) != 1:
            raise ValueError('Select exactly one enabled supplier by ID or name')
        provider = providers[0]
        require_managed_model(provider, model)
        self.api, self.suite, self.model = api, suite, model
        self.url = provider_endpoint_url(provider, 'openai_responses', {'openai': 'decisions', 'systemone': 'systemone', 'planner': 'responses'}[api])
        self.client = httpx.AsyncClient(headers=auth_headers(provider, 'openai_responses'), timeout=45, follow_redirects=False)

    async def __call__(self, text):
        if self.api != 'planner':
            g = self.suite['gate']
            return await self.choose(g['input_prefix'] + text + g['input_suffix'], g['question'])
        if self.api == 'planner':
            p = self.suite['planner']
            payload = dict(model=self.model, store=False, reasoning=p['reasoning'], max_output_tokens=p['max_output_tokens'],
                input=[{'role': 'developer', 'content': p['prompt']}, {'role': 'user', 'content': text}],
                text={'format': {'type': 'json_schema', 'name': 'ui_command_plan', 'strict': True, 'schema': p['schema']}})
        response = await self.client.post(self.url, json=payload)
        response.raise_for_status()
        result = response.json()
        if result.get('status') != 'completed':
            raise ValueError('Planner did not complete')
        from services.providers import _responses_text
        return json.loads(_responses_text(result))

    async def choose(self, state, question):
        payload = {'model': self.model, 'state': state, 'questions': {'kind': question}}
        if self.api == 'openai':
            payload = {'model': self.model, 'input': state, 'questions': [{'name': 'kind', 'type': 'choice',
                'instructions': question['instructions'],
                'choices': [{'value': k, 'description': v} for k, v in question['criteria'].items()]}]}
        response = await self.client.post(self.url, json=payload)
        response.raise_for_status()
        return normalize_choice(response.json(), question)

    async def close(self):
        await self.client.aclose()


class ManagedModel:
    def __init__(self, model, suite):
        from services.decision_models import DecisionModelService
        from services.decision_catalog import model_entry
        entry = model_entry(model)
        self.model, self.suite = model, suite
        self.revision = entry['revision']
        self.service = DecisionModelService()  # Isolated worker; does not alter settings or download.

    async def __call__(self, text):
        g = self.suite['gate']
        return await self.choose(g['input_prefix'] + text + g['input_suffix'], g['question'])

    async def choose(self, state, question):
        result = await self.service._managed(self.model, {'state': state, 'questions': {'kind': question}})
        return normalize_choice(result, question)

    async def close(self):
        await self.service.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='Validate frozen fixtures without network/config access')
    target = parser.add_mutually_exclusive_group()
    target.add_argument('--decision-model')
    target.add_argument('--managed-model')
    parser.add_argument('--decision-provider', default='OpenAI')
    parser.add_argument('--decision-api', choices=('openai', 'systemone'), default='openai')
    parser.add_argument('--planner-provider', default='OpenAI')
    parser.add_argument('--mode', choices=('pipeline', 'gate', 'hierarchy', 'counted'), default='counted')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    suite = load_suite()
    if args.check:
        print(json.dumps({'suite': suite['id'], 'sha256': suite['_sha256'], 'cases': len(suite['cases']),
                          'commands': len(suite['catalog']), 'threshold': suite['threshold'],
                          'hierarchy_profile': suite['counted']['id'], 'hierarchy_sha256': suite['counted']['_sha256'],
                          'loop_profile': suite['hierarchy']['id']}, ensure_ascii=False))
        return 0
    if not (args.decision_model or args.managed_model):
        parser.error('Choose --decision-model or --managed-model')
    # Configuration/filesystem reads occur before entering the asynchronous runner.
    decision = ManagedModel(args.managed_model, suite) if args.managed_model else HttpModel(args.decision_provider, args.decision_model, args.decision_api, suite)
    planning = HttpModel(args.planner_provider, suite['planner']['model'], 'planner', suite) if args.mode == 'pipeline' else None
    output = prepare_output(args.output or ROOT / 'tmp/decision-evaluation' / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8]))
    metadata = dict(suite=suite['id'], suite_sha256=suite['_sha256'], track=args.mode,
                    decision_model=args.managed_model or args.decision_model,
                    decision_backend='managed' if args.managed_model else args.decision_api,
                    decision_revision=getattr(decision, 'revision', None),
                    hierarchy_profile=suite[args.mode]['id'] if args.mode in ('hierarchy', 'counted') else None,
                    hierarchy_sha256=suite[args.mode]['_sha256'] if args.mode in ('hierarchy', 'counted') else None,
                    planner_model=suite['planner']['model'] if planning else None,
                    started_at=datetime.now(timezone.utc).isoformat())
    (output / 'metadata.json').write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    async def execute():
        async def save_row(row):
            def append():
                with (output / 'results.jsonl').open('a', encoding='utf-8') as file:
                    file.write(json.dumps(row, ensure_ascii=False) + '\n')
            await asyncio.to_thread(append)
        try:
            return await run_suite(suite, decision, planning, mode=args.mode, on_row=save_row,
                                   choose=decision.choose if args.mode in ('hierarchy', 'counted') else None)
        finally:
            await decision.close()
            if planning:
                await planning.close()

    rows = asyncio.run(execute())
    summary = {**metadata, **summarize(suite, rows, args.mode)}
    (output / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'output': str(output), **summary}, ensure_ascii=False))
    return 0 if summary['standard_complete'] and not summary['errors'] else 2


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as error:
        print('Evaluation failed: ' + type(error).__name__, file=sys.stderr)
        raise SystemExit(2)
