import asyncio
import json
import time

import httpx
import pytest
from fastapi import FastAPI

from api import decision_models
from services.decision_models import DecisionModelService


@pytest.fixture
def owner(tmp_path, monkeypatch):
    value = DecisionModelService(tmp_path / 'decision-models')
    monkeypatch.setattr(decision_models, 'service', value)
    return value


def app():
    value = FastAPI()
    value.include_router(decision_models.router)

    @value.get('/health')
    async def health():
        return {'ok': True}

    return value


async def completed(client):
    for _ in range(100):
        result = (await client.get('/api/decision-models/evaluation')).json()
        if result and result['state'] not in ('running', 'cancelling'):
            return result
        await asyncio.sleep(.01)
    pytest.fail('evaluation did not finish')


@pytest.mark.asyncio
@pytest.mark.parametrize('base_url,endpoint', [
    ('https://models.example', '/v1/systemone'),
    ('https://api.openai.com/v1', '/v1/decisions'),
])
async def test_settings_test_runs_all_166_without_saving_or_leaking(owner, base_url, endpoint):
    requests = []

    async def reply(request):
        payload = json.loads(request.content)
        requests.append(request)
        assert request.url.path == endpoint
        assert payload['model'] == 'draft-model'
        if endpoint == '/v1/decisions':
            question, = payload['questions']
            assert question['name'] == 'kind'
            labels = [item['value'] for item in question['choices']]
            choice = '__end__' if '__end__' in labels else labels[0]
            return httpx.Response(200, json={'answers': [{'name': 'kind', 'type': 'choice', 'choice': choice,
                'probabilities': [{'value': label, 'probability': .95 if label == choice else .05/(len(labels)-1)} for label in labels]}]})
        labels = list(payload['questions']['kind']['criteria'])
        choice = '__end__' if '__end__' in labels else labels[0]
        return httpx.Response(200, json={'answers': {'kind': {'type': 'choice', 'choice': choice,
            'probabilities': {label: .95 if label == choice else .05/(len(labels)-1) for label in labels}}}})

    owner.transport = httpx.MockTransport(reply)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app()), base_url='http://test') as client:
        assert (await client.get('/api/decision-models/evaluation')).json() is None
        start = await client.post('/api/decision-models/evaluation', json={
            'mode': 'remote', 'base_url': base_url, 'model': 'draft-model', 'api_key': 'private-secret'})
        assert start.status_code == 202
        result = await completed(client)
        assert result['state'] == 'completed'
        assert result['completed'] == result['total'] == 166
        assert result['model'] == 'draft-model'
        assert result['summary']['standard_complete']
        assert result['summary']['gate_non_ui_passed'] == 40
        assert result['summary']['track'] == 'counted'
        assert result['summary']['hierarchy_stages']['count']['attempted'] == 126
        assert 'end' not in result['summary']['hierarchy_stages']
        assert result['summary']['multi_full_plan'] == {'correct': 0, 'total': 21}
        assert len(requests) == 664
        assert result['failures'][0]['trace'][0]['stage'] == 'count'
        assert result['failures'][0]['trace'][0]['choice'] == '1'
        assert requests[0].headers['authorization'] == 'Bearer private-secret'
        assert 'private-secret' not in json.dumps(result)
        assert not owner.root.exists()  # No draft or report written into user configuration.
    await owner.close()


@pytest.mark.asyncio
async def test_one_job_cancellable_nonblocking_and_duplicate_start_rejected(owner):
    entered = asyncio.Event()

    async def slow(request):
        entered.set()
        await asyncio.Event().wait()

    owner.transport = httpx.MockTransport(slow)
    body = {'mode': 'remote', 'base_url': 'https://models.example', 'model': 'test'}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app()), base_url='http://test') as client:
        job = (await client.post('/api/decision-models/evaluation', json=body)).json()
        await asyncio.wait_for(entered.wait(), 1)
        assert (await asyncio.wait_for(client.get('/health'), .1)).status_code == 200
        assert (await client.post('/api/decision-models/evaluation', json=body)).status_code == 409
        assert (await client.post('/api/decision-models/evaluation/stale/cancel')).status_code == 404
        cancelled = await client.post(f"/api/decision-models/evaluation/{job['id']}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()['state'] == 'cancelled'
        assert cancelled.json()['summary']['standard_complete'] is False
        assert not owner.lock.locked()
    await owner.close()


@pytest.mark.asyncio
async def test_slow_fixture_io_does_not_block_health(owner, monkeypatch):
    import services.decision_evaluation_job as jobs
    original = jobs.load_suite

    def slow():
        time.sleep(.15)
        return original()

    monkeypatch.setattr(jobs, 'load_suite', slow)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app()), base_url='http://test') as client:
        start = asyncio.create_task(client.post('/api/decision-models/evaluation', json={
            'mode': 'remote', 'base_url': 'https://models.example', 'model': 'test'}))
        await asyncio.sleep(.02)
        assert not start.done()
        assert (await asyncio.wait_for(client.get('/health'), .08)).status_code == 200
        result = await start
        await client.post(f"/api/decision-models/evaluation/{result.json()['id']}/cancel")
    await owner.close()


@pytest.mark.asyncio
async def test_evaluation_retains_host_scope(owner):
    from services.remote_access import ActorSnapshot, _current_actor
    token = _current_actor.set(ActorSnapshot(actor_id='project', user_name='u', device_id='d', device_name='d',
        source='managed', project_id='p', access_level='edit'))
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app()), base_url='http://test') as client:
            assert (await client.get('/api/decision-models/evaluation')).status_code == 403
            assert (await client.post('/api/decision-models/evaluation', json={'mode': 'managed'})).status_code == 403
            assert (await client.post('/api/decision-models/evaluation/a/cancel')).status_code == 403
    finally:
        _current_actor.reset(token)
    await owner.close()


@pytest.mark.asyncio
async def test_managed_draft_uses_selected_model_without_changing_saved_selection(owner, monkeypatch):
    models = []

    async def environment(_):
        return None

    async def infer(model, payload):
        models.append(model)
        labels = list(payload['questions']['kind']['criteria'])
        return {'answers': {'kind': {'type': 'choice', 'choice': labels[1],
                                    'probabilities': {labels[0]: .01, labels[1]: .99}}}}

    monkeypatch.setattr(owner, '_require_environment', environment)
    monkeypatch.setattr(owner, '_managed', infer)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app()), base_url='http://test') as client:
        result = await client.post('/api/decision-models/evaluation', json={'mode': 'managed', 'managed_model': 'd1-2b-q4'})
        assert result.status_code == 202
        final = await completed(client)
        assert final['completed'] == 166
        assert models == ['d1-2b-q4'] * 166
        assert owner._settings().get('managed_model', 'laya-multilingual') == 'laya-multilingual'
    await owner.close()


@pytest.mark.asyncio
async def test_cancel_before_task_first_turn_releases_lease(owner):
    current = await owner.evaluation.start({'mode': 'remote', 'base_url': 'https://models.example', 'model': 'test'})
    result = await owner.evaluation.cancel(current['id'])
    assert result['state'] == 'cancelled'
    assert not owner.lock.locked()
    await owner.close()


@pytest.mark.asyncio
async def test_bad_remote_results_stop_incomplete_without_exposing_upstream_text(owner):
    owner.transport = httpx.MockTransport(lambda _: httpx.Response(401, text='private upstream body'))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app()), base_url='http://test') as client:
        await client.post('/api/decision-models/evaluation', json={'mode': 'remote', 'base_url': 'https://models.example', 'model': 'test'})
        result = await completed(client)
        assert result['state'] == 'failed'
        assert result['completed'] == 3
        assert result['summary']['gate_raw_total'] == 166
        assert not result['summary']['standard_complete']
        assert 'private upstream body' not in json.dumps(result)
        assert not owner.lock.locked()
    await owner.close()
