import copy
import json
import asyncio
import pytest

from tests.test_digital_person_runtime import runtime, chat_module
from tests.test_digital_person_followup import seed
from tests.memory_turn_fixture import assessment_access


async def test_one_isolated_review_handles_all_delegations_and_returns_decisions_to_parent(runtime, monkeypatch):
    from services import memory_query
    from models.chat_session import ChatMessage
    from models.fields import utc_now
    current, home, _, sid, origin = await seed(runtime)
    other = await current.projects.run_db(home.id, lambda _: current.chats.create_session(home.id)['id'])
    await current.projects.run_db(home.id, lambda _: ChatMessage.create(id='result-2', session=other,
        role='assistant', status='completed', content='第二项结果', created_at=utc_now()))
    first = (await current.state())['delegations'][0]
    await current.mutate(lambda state: state.update(delegations=[dict(first, followup_state='pending'),
        dict(first, id='work-2', session_id=other, message_id='result-2', followup_state='pending')]))
    from tests.memory_turn_fixture import create_completed_user
    unrelated = await current.projects.run_db(home.id, lambda _: current.chats.create_session(home.id)['id'])
    await current.projects.run_db(home.id, lambda _: create_completed_user(id='unrelated', session=unrelated,
        role='user', status='completed', content='UNRELATED_PRIVATE_CONTEXT', created_at=utc_now()))
    calls = []
    async def invoke(*args, **kwargs):
        access = await assessment_access(current)
        payload = await memory_query.pending(current.projects, access)
        phase = 'review' if '<delegation_review_agent>' in kwargs['system_prompt'] else 'parent'
        calls.append((phase, access.session_id, copy.deepcopy(payload)))
        if phase == 'review':
            assert len(payload['delegations']) == 2
            assert 'user_preferences' not in payload
            assert 'session_knowledge' not in payload
            assert 'UNRELATED_PRIVATE_CONTEXT' not in json.dumps(payload)
            assert not (await current.state())['delegations'][0].get('notified')
            return json.dumps(dict(decision='silent', summary='', source_ids=[], delegation_actions=[
                dict(id='work', action='complete', evidence='真实执行结果', summary='第一项已核查完成。'),
                dict(id='work-2', action='complete', evidence='第二项结果', summary='第二项已核查完成。')])), [], 'review-thread'
        assert 'delegation_review' not in payload  # pending never waits for a model.
        return json.dumps(dict(decision='silent', summary='', source_ids=[])), [], 'parent-thread'
    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    monkeypatch.setattr('services.digital_person_channels.get_bindings', lambda: [])
    result = await current.check(manual=False)
    assert result['status'] == 'silent', result.get('error', result)
    assert [row[0] for row in calls] == ['parent','review']
    assert calls[0][1] != calls[1][1]
    from models.chat_session import ChatSession
    assert not await current.projects.run_db(home.id, lambda _: ChatSession.get_by_id(calls[0][1]).archived)
    assert all(row['followup_state'] == 'completed' for row in (await current.state())['delegations'])
    assert (await current.check(manual=False))['sources']['no_work']


@pytest.mark.parametrize('failure', ['invalid_review', 'cancel'])
async def test_review_failure_or_stop_keeps_messages_retryable_without_execution(runtime, monkeypatch, failure):
    from services import memory_query
    from services import digital_person_memory_index as index
    from models.fields import utc_now
    from tests.memory_turn_fixture import create_completed_user
    current, home, _, sid, origin = await seed(runtime)
    await current.mutate(lambda state: state['delegations'][0].update(followup_state='pending'))
    await current.projects.run_db(home.id, lambda _: create_completed_user(id='pending-review', session=sid,
        role='user', status='completed', content='请核查结果', created_at=utc_now()))
    entered, blocked = asyncio.Event(), asyncio.Event()
    async def invoke(*args, **kwargs):
        await memory_query.pending(current.projects, await assessment_access(current))
        if '<delegation_review_agent>' in kwargs['system_prompt']:
            entered.set()
            if failure == 'cancel':
                await blocked.wait()
            return json.dumps(dict(decision='silent', summary='', source_ids=[], memories=[])), [], 'review-thread'
        return '{"decision":"silent","summary":"","source_ids":[]}', [], 'parent-thread'
    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    task = asyncio.create_task(current.check(manual=False))
    if failure == 'cancel':
        await asyncio.wait_for(entered.wait(), 2)
        await current.stop_check()
    result = await asyncio.wait_for(task, 4)
    assert result['status'] == ('cancelled' if failure == 'cancel' else 'failed'), result
    assert (await current.state())['delegations'][0]['followup_state'] == 'pending'
    assert current._active_check is None
    from models.chat_session import ChatMessage
    assert not await current.projects.run_db(home.id, lambda _: ChatMessage.select().where(
        ChatMessage.role == 'assistant', ChatMessage.status.in_(['queued','running','stopping'])).exists())
    def statuses():
        with index.connect() as db:
            return {row[0] for row in db.execute('SELECT memory_status FROM memories')}
    assert await asyncio.to_thread(statuses) == {'pending'}
