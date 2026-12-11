import asyncio
import json
from datetime import timedelta

import pytest

from models.chat_session import ChatMessage
from models.fields import utc_now
from services import digital_person_memory as memory, digital_person_memory_index as index
from services.digital_person_reflection import model_context
from tests.memory_turn_fixture import assessment_access
from tests.test_digital_person_runtime import runtime, chat_module
from tests.test_digital_person_followup import seed
from tests.test_workflow_delegations import workflow_delegation


async def test_pending_links_completed_chat_to_one_delegation_without_duplicate_goal(runtime, monkeypatch):
    from services import memory_query
    current, home, _, sid, _ = await seed(runtime)
    await current.mutate(lambda state: state['delegations'][0].update(
        followup_state='completed', summary='OLD_SUMMARY_SENTINEL', instruction='GOAL_SENTINEL'))
    await current.projects.run_db(home.id, lambda _: memory.capture_message(ChatMessage.get_by_id('result'), 'local'))

    async def invoke(*args, **kwargs):
        token = await assessment_access(current)
        payload = await memory_query.pending(current.projects, token)
        assert payload == await memory_query.pending(current.projects, token)
        group = payload.get('conversations', [payload])[0]
        assert group['source_kind'] == 'chat' and group['session_id'] == sid
        assert group['delegation_id'] == 'work'
        delegation, = payload['delegations']
        assert delegation['summary'] == 'OLD_SUMMARY_SENTINEL'
        assert delegation['followup_allowed'] is False
        assert delegation['summary_allowed'] is True
        encoded = json.dumps(payload, ensure_ascii=False)
        assert encoded.count('GOAL_SENTINEL') == 1
        assert encoded.count('真实执行结果') == 1
        assert 'delegation_summary_sources' not in payload
        assert 'project_id' not in group['conversation'][0]
        return '{"decision":"silent","summary":"","source_ids":[]}', [], 'native'

    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    result = await current.check()
    assert result['status'] == 'silent', result
    assert (await current.check())['sources']['no_work']


async def test_pending_task_group_links_all_stages_and_projects_real_state(workflow_delegation, monkeypatch):
    from models import Message, TaskStep
    from services import memory_query
    current, home, project, workflow, origin, _, _ = workflow_delegation
    delegation = await current.delegate(project.id, '实现并测试', origin, 'pending-task', workflow_id=workflow['id'])

    def messages(_):
        for step in ('develop', 'test'):
            row = Message.create(id='message-' + step, task=delegation['task_id'], step_key=step,
                                 role='assistant', channel='execution', position=0, content='STAGE_' + step,
                                 run_status='succeeded', created_at=utc_now(), ended_at=utc_now())
            memory.capture_task_message(project.id, row)
        TaskStep.update(status='awaiting_review').where(
            TaskStep.task == delegation['task_id'], TaskStep.step_key == 'test').execute()
    await current.projects.run_db(project.id, messages)

    async def invoke(*args, **kwargs):
        payload = await memory_query.pending(current.projects, await assessment_access(current))
        group = payload.get('conversations', [payload])[0]
        assert group['source_kind'] == 'task' and group['task_id'] == delegation['task_id']
        assert group['delegation_id'] == delegation['id']
        assert {m['step_key'] for m in group['conversation']} == {'develop', 'test'}
        assert {s['step_key'] for s in group['state']['steps']} == {'develop', 'test'}
        assert group['state']['pending_confirmations'][0]['reason'] == 'manual_review'
        assert json.dumps(payload).count('STAGE_develop') == 1
        return '{"decision":"silent","summary":"","source_ids":[]}', [], 'native'
    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    result = await current.check(manual=False)
    assert result['status'] == 'silent', result


@pytest.mark.parametrize('legacy_size', [1, 1000])
async def test_pending_caps_configured_batch_at_100_and_does_not_append_old_reply(runtime, monkeypatch, legacy_size):
    from services import memory_query
    current, home, store, sid, _ = await seed(runtime)
    store.set('digital_person', {'enabled': True, 'memory_batch_size': legacy_size})
    await current.mutate(lambda state: state['delegations'][0].update(followup_state='pending'))
    def messages(_):
        base = utc_now() - timedelta(minutes=2)
        for n in range(101):
            row = ChatMessage.create(id=f'bounded-{n}', session=sid, role='assistant', status='completed',
                                     content=f'BODY_{n}_END', created_at=base + timedelta(milliseconds=n))
            memory.capture_message(row, 'local')
    await current.projects.run_db(home.id, messages)
    async def invoke(*args, **kwargs):
        payload = await memory_query.pending(current.projects, await assessment_access(current))
        groups = payload.get('conversations', [payload])
        assert sum(len(g['conversation']) for g in groups) == 100
        assert payload['has_more'] is True
        assert '真实执行结果' not in json.dumps(payload, ensure_ascii=False)
        assert payload['delegations'][0]['message_id'] == 'result'
        return '{"decision":"silent","summary":"","source_ids":[]}', [], 'native'
    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    result = await current.check(manual=False)
    assert result['status'] == 'silent', result


async def test_gate_and_pending_both_exclude_thinking_sessions(runtime, monkeypatch):
    from services import digital_person_assessment as assessment
    from services.memory_pending_queue import has_pending
    current, home, _ = runtime
    await current.mutate(lambda state: state.update(check_sessions=['thinking']))
    await asyncio.to_thread(index.capture, home.id, 'thinking', 'm', 'local', 'user', 'ignored', utc_now())
    assert not await asyncio.to_thread(has_pending, [home.id])
    assert await asyncio.to_thread(assessment.pending, [home.id], baseline=utc_now().isoformat()) == []
    async def forbidden(*args):
        pytest.fail('no eligible messages or delegations must not start an LLM')
    monkeypatch.setattr(current, '_decide', forbidden)
    assert (await current.check(manual=False))['sources']['no_work']


async def test_delegation_only_gate_and_pending_return_same_work_without_extra_bodies(runtime, monkeypatch):
    from services import memory_query
    current, home, _, sid, _ = await seed(runtime)
    await current.mutate(lambda state: state['delegations'][0].update(followup_state='pending'))
    eligible, messages = await current._pending_work()
    assert [item['id'] for item in eligible] == ['work'] and not messages

    async def invoke(*args, **kwargs):
        payload = await memory_query.pending(current.projects, await assessment_access(current))
        if '<delegation_review_agent>' not in kwargs['system_prompt']:
            return '{"decision":"silent","summary":"","source_ids":[]}', [], 'native'
        group, = payload['conversations']
        assert group['session_id'] == sid and group['delegation_id'] == 'work'
        assert group['conversation'] == []
        assert payload['delegations'][0]['followup_allowed'] is True
        assert '真实执行结果' not in json.dumps(payload, ensure_ascii=False)
        return json.dumps(dict(decision='silent', summary='', source_ids=[], delegation_actions=[
            dict(id='work', action='complete', summary='已核对', evidence='真实执行结果')])), [], 'native'
    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    assert (await current.check(manual=False))['status'] == 'silent'
    assert (await current._pending_work()) == ([], False)


async def test_claim_and_release_match_read_only_gate(runtime):
    from services import digital_person_assessment as assessment
    from services.memory_pending_queue import has_pending
    _, home, _ = runtime
    await asyncio.to_thread(index.capture, home.id, 'source', 'leased', 'local', 'user', '证据', utc_now())
    rows = await asyncio.to_thread(assessment.pending, [home.id], baseline=utc_now().isoformat())
    assert len(rows) == 1 and await asyncio.to_thread(has_pending, [home.id])
    assert await asyncio.to_thread(assessment.claim, rows)
    assert not await asyncio.to_thread(has_pending, [home.id])
    assert await asyncio.to_thread(assessment.pending, [home.id], baseline=utc_now().isoformat()) == []
    await asyncio.to_thread(assessment.release, rows)
    assert await asyncio.to_thread(has_pending, [home.id])
    await asyncio.to_thread(assessment.commit, rows, [], 'empty-knowledge')
    assert not await asyncio.to_thread(has_pending, [home.id])


async def test_slow_task_state_read_keeps_pending_responsive(workflow_delegation, monkeypatch):
    import threading
    from models import Message
    from services import workflow_delegations
    current, _, project, workflow, origin, _, _ = workflow_delegation
    item = await current.delegate(project.id, '测试任务状态', origin, 'slow-pending', workflow_id=workflow['id'])
    def create(_):
        row = Message.create(id='slow-task', task=item['task_id'], step_key='develop', position=0,
                             role='assistant', channel='execution', content='阶段结果',
                             run_status='succeeded', created_at=utc_now(), ended_at=utc_now())
        memory.capture_task_message(project.id, row)
    await current.projects.run_db(project.id, create)
    entered, release = threading.Event(), threading.Event()
    original = workflow_delegations.read_task
    def slow(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return original(*args, **kwargs)
    monkeypatch.setattr(workflow_delegations, 'read_task', slow)
    collecting = asyncio.create_task(current._collect())
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        await asyncio.wait_for(asyncio.sleep(.01), .2)
        assert not collecting.done()
    finally:
        release.set()
    assert (await collecting)['state']['status'] == 'running'
