"""One host-owned, cancellable settings evaluation using the current draft."""
import asyncio
import json
import time
import uuid
from urllib.parse import urlsplit

import httpx

from services.decision_evaluation import load_suite, normalize_choice, run_suite, summarize


class DecisionEvaluationJob:
    def __init__(self, owner):
        self.owner = owner
        self.task = None
        self.current = None
        self.lease = None

    def _release(self, identifier):
        if self.lease == identifier:
            self.lease = None
            self.owner.lock.release()

    @property
    def active(self):
        return self.task is not None and not self.task.done()

    def snapshot(self):
        return dict(self.current) if self.current is not None else None

    async def start(self, draft):
        if self.active or self.owner.lock.locked():
            raise ValueError('A decision model operation is already running')
        await self.owner.lock.acquire()
        try:
            resolved = await asyncio.to_thread(self.owner._resolve, draft)
            suite = await asyncio.to_thread(load_suite)
            if resolved['mode'] == 'managed':
                await self.owner._require_environment(resolved['managed_model'])
            summary = await asyncio.to_thread(summarize, suite, [], 'counted')
            self.current = {'id': uuid.uuid4().hex, 'state': 'running', 'completed': 0,
                'total': len(suite['cases']), 'suite': suite['id'], 'mode': resolved['mode'],
                'model': resolved['managed_model'] if resolved['mode'] == 'managed' else resolved['model'],
                'elapsed_ms': 0, 'summary': summary, 'failures': [], 'error': None}
            self.lease = self.current['id']
            self.task = asyncio.create_task(self._run(resolved, suite, self.lease))
        except BaseException:
            self.owner.lock.release()
            raise
        return self.snapshot()

    async def _run(self, resolved, suite, identifier):
        rows = []
        cases = {c['id']: c for c in suite['cases']}
        started = time.monotonic()
        headers = {'Authorization': f"Bearer {resolved['api_key']}"} if resolved['api_key'] else {}
        client = None
        state, error = 'completed', None

        async def decide(text):
            gate = suite['gate']
            return await choose(gate['input_prefix'] + text + gate['input_suffix'], gate['question'])

        async def choose(input_state, question):
            payload = {'state': input_state, 'questions': {'kind': question}}
            if resolved['mode'] == 'managed':
                result = await self.owner._managed(resolved['managed_model'], payload)
            else:
                base = resolved['base_url']
                endpoint = 'systemone'
                if urlsplit(base).hostname == 'api.openai.com':
                    endpoint = 'decisions'
                    q = question
                    payload = {'input': payload['state'], 'questions': [{'type': 'choice', 'name': 'kind',
                        'instructions': q['instructions'],
                        'choices': [{'value': key, 'description': value} for key, value in q['criteria'].items()]}]}
                payload['model'] = resolved['model']
                url = base + (f'/{endpoint}' if base.endswith('/v1') else f'/v1/{endpoint}')
                async with client.stream('POST', url, json=payload) as response:
                    response.raise_for_status()
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > 1024 * 1024:
                            raise ValueError('Decision response exceeded the limit')
                result = await asyncio.to_thread(json.loads, data)
            return normalize_choice(result, question)

        async def progress(row):
            rows.append(row)
            summary = await asyncio.to_thread(summarize, suite, rows, 'counted')
            failures = []
            for item in rows:
                expected = cases[item['case']]['kind'] == 'ui_command'
                matches = item['output_steps'] == cases[item['case']]['steps']
                if item.get('error') or not item['gate_raw_correct'] or item['gate_passed'] != expected or not matches:
                    failures.append({'id': item['case'], 'text': cases[item['case']]['text'],
                        'expected_ui': expected, 'passed': item['gate_passed'],
                        'probability': item['gate_probability'], 'error': bool(item.get('error')),
                        'stage': item.get('error_stage') or (item['hierarchy_trace'][-1]['stage'] if item.get('hierarchy_trace') else 'gate'),
                        'stop_reason': item.get('stop_reason'),
                        'expected_steps': cases[item['case']]['steps'],
                        'recognized_steps': item.get('recognized_steps', item['output_steps']),
                        'trace': item.get('hierarchy_trace', [])})
            self.current = {**self.current, 'completed': len(rows), 'summary': summary,
                            'failures': failures, 'elapsed_ms': round((time.monotonic()-started)*1000)}

        try:
            client = httpx.AsyncClient(headers=headers, timeout=45, transport=self.owner.transport, follow_redirects=False)
            await run_suite(suite, decide, mode='counted', on_row=progress, choose=choose)
            if len(rows) != len(suite['cases']):
                state, error = 'failed', 'Decision evaluation stopped after repeated errors'
        except asyncio.CancelledError:
            state = 'cancelled'
        except Exception:
            state, error = 'failed', 'Decision evaluation failed'
        finally:
            summary = self.current['summary']
            try:
                if client is not None:
                    await client.aclose()
                summary = await asyncio.to_thread(summarize, suite, rows, 'counted')
            except Exception:
                state, error = 'failed', 'Decision evaluation failed'
            finally:
                self.current = {**self.current, 'state': state, 'completed': len(rows), 'summary': summary,
                                'error': error, 'elapsed_ms': round((time.monotonic()-started)*1000)}
                self._release(identifier)

    async def cancel(self, identifier):
        if self.current is None or self.current['id'] != identifier:
            raise LookupError('Decision evaluation was not found')
        if self.active:
            previous = self.snapshot()
            if self.current['state'] != 'cancelling':
                self.current = {**self.current, 'state': 'cancelling'}
                self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            # A task cancelled before its first turn never enters its finally block.
            self._release(identifier)
            if self.current['id'] != identifier:
                return {**previous, 'state': 'cancelled'}
            if self.current['state'] == 'cancelling':
                self.current = {**self.current, 'state': 'cancelled'}
        return self.snapshot()

    async def close(self):
        if self.active:
            await self.cancel(self.current['id'])
