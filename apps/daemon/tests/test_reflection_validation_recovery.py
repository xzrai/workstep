"""Real pending and assistant turns for reflection admission and repair."""
import asyncio
import json

import pytest

from models.chat_session import ChatMessage, ChatSession
from models.fields import utc_now
from services import digital_person_assessment as assessment, digital_person_memory_index as index, memory_query
from services.memory_pending_queue import has_pending
from tests.memory_turn_fixture import assessment_access, create_completed_user
from tests.test_digital_person_runtime import runtime, chat_module
from tests.test_digital_person_followup import seed


async def test_main_session_is_excluded_from_gate_pending_and_model_without_deleting_history(runtime, monkeypatch):
    current, home, _ = runtime
    main = (await current.main_session())['id']
    await current.projects.run_db(home.id, lambda _: create_completed_user(
        id='main-private', session=main, role='user', status='completed', content='MAIN_PRIVATE', created_at=utc_now()))
    assert not await asyncio.to_thread(has_pending, [home.id])
    assert await asyncio.to_thread(assessment.pending, [home.id], baseline=utc_now().isoformat()) == []
    async def forbidden(*args):
        pytest.fail('main-session messages must not start reflection')
    monkeypatch.setattr(current, '_decide', forbidden)
    assert (await current.check(manual=False))['sources']['no_work']
    other = await current.projects.run_db(home.id, lambda _: current.chats.create_session(
        home.id, title=ChatSession.get_by_id(main).title)['id'])
    await current.projects.run_db(home.id, lambda _: create_completed_user(
        id='ordinary', session=other, role='user', status='completed', content='ORDINARY', created_at=utc_now()))
    assert await asyncio.to_thread(has_pending, [home.id])
    rows = await asyncio.to_thread(assessment.pending, [home.id], baseline=utc_now().isoformat())
    assert {row['session_id'] for row in rows} == {other}
    context = await current._collect()
    assert context['origin_session_id'] == other
    assert 'MAIN_PRIVATE' not in json.dumps(context)
    assert await current.projects.run_db(home.id, lambda _: ChatMessage.get_by_id('main-private').content) == 'MAIN_PRIVATE'
    def retained():
        with index.connect() as db:
            return db.execute('SELECT count(*) FROM memories WHERE session_id=?', (main,)).fetchone()[0]
    assert await asyncio.to_thread(retained) == 2


async def test_isolated_review_repair_preserves_role_and_separates_summary_only_targets(runtime, monkeypatch):
    current, home, _, sid, _ = await seed(runtime)
    await current.mutate(lambda state: state['delegations'][0].update(followup_state='pending'))
    other = await current.projects.run_db(home.id, lambda _: current.chats.create_session(home.id)['id'])
    await current.projects.run_db(home.id, lambda _: create_completed_user(
        id='summary-only', session=other, role='user', status='completed', content='执行仍在进行', created_at=utc_now()))
    first = (await current.state())['delegations'][0]
    await current.mutate(lambda state: state['delegations'].append(dict(first, id='summary-only-work',
        session_id=other, message_id='fixture-reply-summary-only', followup_state='completed')))
    reviews = []
    async def invoke(*args, **kwargs):
        payload = await memory_query.pending(current.projects, await assessment_access(current))
        if '<delegation_review_agent>' not in kwargs['system_prompt']:
            return '<json>{"decision":"silent","summary":"","source_ids":[]}</json>', [], 'parent'
        reviews.append(args[3])
        if len(reviews) == 1:
            assert any(d['id'] == 'summary-only-work' and not d['followup_allowed'] for d in payload['delegations'])
            actions = [dict(id='summary-only-work', action='notify', summary='不允许的通知')]
        else:
            feedback = str(args[3])
            assert 'decision must be silent' in feedback
            assert 'Allowed delegation action IDs: ["work"]' in feedback
            assert 'summary-only-work' in feedback
            actions = [dict(id='work', action='complete', summary='核对构建已完成', evidence='真实执行结果')]
        return '<json>' + json.dumps(dict(decision='silent', summary='', source_ids=[], delegation_actions=actions)) + '</json>', [], 'review'
    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    monkeypatch.setattr('services.digital_person_channels.get_bindings', lambda: [])
    result = await current.check(manual=False)
    assert result['status'] == 'silent', result.get('error')
    assert len(reviews) == 2
    assert next(d for d in (await current.state())['delegations'] if d['id'] == 'work')['followup_state'] == 'completed'


@pytest.mark.parametrize('repair', [True, False])
async def test_cross_session_notification_is_repaired_before_any_effect(runtime, monkeypatch, repair):
    current, home, _ = runtime
    main = (await current.main_session())['id']
    def sources(_):
        for i in range(2):
            sid = current.chats.create_session(home.id)['id']
            create_completed_user(id=f'notification-{i}', session=sid, role='user', status='completed',
                content=f'第{i}项部署已完成', created_at=utc_now())
    await current.projects.run_db(home.id, sources)
    calls = []
    async def invoke(*args, **kwargs):
        payload = await memory_query.pending(current.projects, await assessment_access(current))
        calls.append(args[3])
        groups = payload['conversations']
        if len(calls) > 1:
            assert 'exactly one source conversation' in str(args[3])
            assert not await current.projects.run_db(home.id, lambda _: ChatMessage.select().where(ChatMessage.session == main).exists())
        selected = groups[:1] if repair and len(calls) > 1 else groups
        ids = [g['conversation'][0]['id'] for g in selected]
        return '<json>' + json.dumps(dict(decision='notify', summary='部署已完成', source_ids=ids)) + '</json>', [], 'model'
    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    monkeypatch.setattr('services.digital_person_channels.get_bindings', lambda: [])
    result = await current.check(manual=False)
    assert len(calls) == 2
    assert result['status'] == ('notified' if repair else 'failed'), result.get('error')
    assert await asyncio.to_thread(has_pending, [home.id]) is (not repair)
    if not repair:
        assert result['deliveries'] == []
        detail = await current.run_detail(result['id'])
        assert detail['failure_reason'] == '通知引用了多个或未匹配的来源会话，本轮结果未采用：Active notification must correspond to a specific source session'
