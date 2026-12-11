"""Exercise model text -> real pending/validation/DB writes/local delivery.

Only the model and workflow executor are simulated; do not replace _decide,
assessment.commit, summary writes, notification delivery or pending queries.
"""
import asyncio
import copy
import json
import threading

import pytest

from tests.memory_turn_fixture import assessment_access
from tests.test_digital_person_runtime import runtime, chat_module
from tests.test_workflow_delegations import workflow_delegation


@pytest.fixture
async def loop_task(workflow_delegation):
    from models import Task, Message
    from models.fields import utc_now
    from services import digital_person_memory as memory
    current, home, project, workflow, origin, starts, submissions = workflow_delegation
    from services.memory_knowledge import ensure_schema
    await asyncio.to_thread(ensure_schema)
    item = await current.delegate(project.id, '完成开发与测试', origin, 'closed-loop', workflow_id=workflow['id'])
    def seed(_):
        Task.update(status='waiting', status_reason='manual_continue').where(Task.id == item['task_id']).execute()
        for number, step in enumerate(('develop', 'test')):
            row = Message.create(id='loop-' + step, task=item['task_id'], step_key=step,
                position=0, role='user', author_id='owner', run_status='completed', created_at=utc_now(),
                content='我希望技术报告附验证依据。' if number == 0 else '这次决定先验证登录失败路径。')
            memory.capture_task_message(project.id, row)
    await current.projects.run_db(project.id, seed)
    return current, home, project, origin, item, starts, submissions


def good_result(payload, item):
    groups = payload.get('conversations', [payload])
    messages = [message for group in groups for message in group.get('conversation', [])]
    sources = {message['step_key']:message['memory_ids'] for message in messages}
    return dict(decision='silent', summary='', source_ids=[],
        delegation_actions=[dict(id=item['id'], action='continue', instruction='继续验证登录失败路径', summary='登录验证已交回原任务继续处理。')],
        delegation_summaries=[dict(delegation_id=item['id'], project_id=item['project_id'],
            task_id=item['task_id'], summary='开发与测试阶段已有新要求，登录失败路径等待验证。')],
        memories=[dict(summary='用户希望技术报告附验证依据', kind='preference', outcome='stated', source_ids=sources['develop']),
                  dict(summary='本次登录开发决定先验证失败路径', kind='event', outcome='planned', source_ids=sources['test'])])


async def isolated_review_reply(current, kwargs):
    if '<delegation_review_agent>' not in kwargs['system_prompt']:
        return None
    from services import memory_query
    payload = await memory_query.pending(current.projects, await assessment_access(current))
    entry = payload['delegations'][0]
    if entry.get('task_id'):
        value = good_result(payload, entry)
        value.pop('memories')
        if not entry['followup_allowed']:
            value['delegation_actions'] = []
    else:
        value = dict(decision='silent', summary='', source_ids=[],
            delegation_actions=[dict(id='work', action='complete', evidence='真实执行结果', summary='构建核对已完成。')],
            delegation_summaries=[dict(delegation_id='work', project_id=entry['project_id'], session_id=entry['session_id'], summary='构建核对已报告完成。')])
    return '<json>' + json.dumps(value) + '</json>', [], 'isolated-review-model'


async def database_state(current, home, origin):
    from models.chat_session import ChatMessage
    from services import digital_person_memory_index as index
    def indexed():
        with index.connect() as db:
            return dict(
                messages=[tuple(row) for row in db.execute('SELECT source_message_id,memory_status,pending_ready_at FROM memories ORDER BY source_message_id')],
                knowledge=[dict(row) for row in db.execute('SELECT id,kind,summary FROM memory_knowledge ORDER BY id')],
                receipts=[tuple(row) for row in db.execute('SELECT memory_id,outcome FROM digital_reflections ORDER BY memory_id')])
    result = await asyncio.to_thread(indexed)
    result['notices'] = await current.projects.run_db(home.id, lambda _: list(ChatMessage.select(
        ChatMessage.id, ChatMessage.content).where(ChatMessage.session == origin).dicts()))
    return result


async def test_valid_model_text_completes_entire_loop_and_never_reclaims(loop_task, monkeypatch):
    current, home, project, origin, item, starts, submissions = loop_task
    calls = []
    async def invoke(*args, **kwargs):
        if reply := await isolated_review_reply(current, kwargs):
            return reply
        from services import memory_query
        access = await assessment_access(current)
        payload = await memory_query.pending(current.projects, access)
        assert payload == await memory_query.pending(current.projects, access)
        calls.append(payload)
        directory = next(row for row in payload['delegations'] if row['id'] == item['id'])
        assert directory['followup_allowed'] and directory['summary_allowed']
        assert payload['task_id'] == item['task_id']
        assert {row['step_key'] for row in payload['conversation']} == {'develop','test'}
        running = await database_state(current, home, origin)
        assert {row[1] for row in running['messages']} == {'running'}
        assert running['knowledge'] == running['receipts'] == running['notices'] == []
        assert submissions == []
        return '<json>' + json.dumps(good_result(payload, item)) + '</json>', [], 'loop-model'
    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    result = await current.check(manual=False)
    assert result['status'] == 'silent', result
    state = await database_state(current, home, origin)
    assert len(state['messages']) == len(state['receipts']) == 2
    assert all(row[1:] == ('done', 0) for row in state['messages'])
    assert {row['kind'] for row in state['knowledge']} == {'preference','event'}
    assert len(state['notices']) == 1 and state['notices'][0]['content'] == '登录验证已交回原任务继续处理。'
    assert len(starts) == len(submissions) == len(calls) == 1
    assert submissions[0][0] == item['task_id']
    saved = (await current.list_delegations(delegation_id=item['id']))['items'][0]
    assert saved['summary'] == good_result(calls[0], item)['delegation_summaries'][0]['summary']
    assert saved['task_id'] == item['task_id']
    assert (await current.check(manual=False))['sources']['no_work']
    assert await database_state(current, home, origin) == state
    assert len(calls) == len(submissions) == 1


async def test_chat_delegation_uses_session_target_and_delivers_completion_once(runtime, monkeypatch):
    from datetime import timedelta
    from tests.test_digital_person_followup import seed
    from tests.memory_turn_fixture import create_completed_user
    from models.fields import utc_now
    current, home, _, sid, origin = await seed(runtime)
    await current.mutate(lambda state: state['delegations'][0].update(followup_state='pending'))
    await current.projects.run_db(home.id, lambda _: create_completed_user(
        id='chat-preference', session=sid, role='user', content='以后技术报告附验证依据。',
        created_at=utc_now()-timedelta(seconds=5), status='completed'))
    monkeypatch.setattr('services.digital_person_channels.get_bindings', lambda: [])
    calls = []
    async def invoke(*args, **kwargs):
        if reply := await isolated_review_reply(current, kwargs):
            return reply
        from services import memory_query
        payload = await memory_query.pending(current.projects, await assessment_access(current))
        calls.append(payload)
        message = next(row for row in payload['conversation'] if row['id'] == 'chat-preference')
        value = dict(decision='silent', summary='', source_ids=[],
            delegation_actions=[dict(id='work', action='complete', evidence='真实执行结果', summary='构建核对已完成。')],
            delegation_summaries=[dict(delegation_id='work', project_id=home.id, session_id=sid, summary='构建核对已报告完成。')],
            memories=[dict(summary='用户希望技术报告附验证依据', kind='preference', outcome='stated', source_ids=message['memory_ids'])])
        return '<json>' + json.dumps(value) + '</json>', [], 'loop-model'
    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    result = await current.check(manual=False)
    assert result['status'] == 'silent', result
    saved = await database_state(current, home, origin)
    assert len(saved['knowledge']) == 1 and saved['knowledge'][0]['kind'] == 'preference'
    assert len(saved['notices']) == 1 and saved['notices'][0]['content'] == '构建核对已完成。', result.get('delegation_notifications')
    assert all(row[1:] == ('done', 0) for row in saved['messages'])
    tracked = (await current.state())['delegations'][0]
    assert tracked['followup_state'] == 'completed' and tracked['summary'] == '构建核对已报告完成。'
    assert (await current.check(manual=False))['sources']['no_work']
    assert len(calls) == 1


def corrupt(result, kind):
    value = copy.deepcopy(result)
    if kind == 'json':
        return '<json>{"decision":</json>'
    if kind == 'top_level':
        value['source_ids'] = 'not-an-array'
    elif kind == 'knowledge_source':
        value['memories'][0]['source_ids'] = ['memory:99999999']
    elif kind == 'delegation_id':
        value['delegation_actions'][0]['id'] = 'unrelated-delegation'
    elif kind == 'summary_target':
        value['delegation_summaries'][0]['task_id'] = 'unrelated-task'
    elif kind == 'summary_state':
        value['delegation_summaries'][0]['status'] = 'completed'
    elif kind == 'actions_type':
        value['delegation_actions'] = {'action':'continue'}
    elif kind == 'duplicate_action':
        value['delegation_actions'] *= 2
    elif kind == 'second_memory_invalid':
        value['memories'][1]['source_ids'] = ['memory:99999999']
    elif kind == 'unread_correction':
        value['memories'][0]['supersedes'] = ['knowledge:99999999']
    return '<json>' + json.dumps(value) + '</json>'


@pytest.mark.parametrize('kind', ['json','top_level','knowledge_source','delegation_id','summary_target','summary_state',
                                 'actions_type','duplicate_action','second_memory_invalid','unread_correction'])
@pytest.mark.parametrize('repair', [True, False], ids=['corrected-in-same-turn','still-invalid-then-next-batch'])
async def test_bad_model_text_has_no_effect_until_valid_and_keeps_retryable_batch(loop_task, monkeypatch, kind, repair):
    current, home, project, origin, item, starts, submissions = loop_task
    attempts = []
    next_batch = False
    async def invoke(*args, **kwargs):
        if reply := await isolated_review_reply(current, kwargs):
            return reply
        from services import memory_query
        access = await assessment_access(current)
        payload = await memory_query.pending(current.projects, access)
        attempts.append((access, payload))
        unchanged = await database_state(current, home, origin)
        assert unchanged['knowledge'] == unchanged['receipts'] == unchanged['notices'] == []
        assert submissions == []
        good = good_result(payload, item)
        text = '<json>' + json.dumps(good) + '</json>' if next_batch or (repair and len(attempts) > 1) else corrupt(good, kind)
        return text, [], 'loop-model'
    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    result = await current.check(manual=False)
    if not repair:
        assert result['status'] == 'failed', result
        failed = await database_state(current, home, origin)
        assert all(row[1:] == ('pending', 0) for row in failed['messages'])
        assert failed['knowledge'] == failed['receipts'] == failed['notices'] == []
        assert submissions == [] and len(starts) == 1
        assert len(attempts) == 2, 'the same invalid output gets one correction, not an infinite loop'
        next_batch = True
        result = await current.check(manual=False)
        assert attempts[-1][0] is not attempts[0][0]
    assert result['status'] == 'silent', result
    assert attempts[0][0] is attempts[1][0]
    assert attempts[0][1] == attempts[1][1]
    saved = await database_state(current, home, origin)
    assert len(saved['knowledge']) == len(saved['receipts']) == 2
    assert all(row[1:] == ('done', 0) for row in saved['messages'])
    assert len(saved['notices']) == len(submissions) == 1
    assert (await current.check(manual=False))['sources']['no_work']


async def test_changing_validation_errors_cannot_cause_unbounded_model_retries(loop_task, monkeypatch):
    current, home, project, origin, item, starts, submissions = loop_task
    attempts = []
    async def invoke(*args, **kwargs):
        if reply := await isolated_review_reply(current, kwargs):
            return reply
        from services import memory_query
        payload = await memory_query.pending(current.projects, await assessment_access(current))
        attempts.append(payload)
        assert len(attempts) <= 3
        kind = ('json','knowledge_source','delegation_id')[len(attempts)-1]
        return corrupt(good_result(payload, item), kind), [], 'loop-model'
    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    result = await current.check(manual=False)
    assert result['status'] == 'failed' and len(attempts) == 3, result
    saved = await database_state(current, home, origin)
    assert all(row[1:] == ('pending', 0) for row in saved['messages'])
    assert saved['knowledge'] == saved['receipts'] == saved['notices'] == submissions == []


@pytest.mark.parametrize('kind', ['false_completion','confirmation_bypass','task_changed','message_changed','author_changed'])
async def test_well_formed_output_cannot_override_real_state_or_stale_evidence(loop_task, monkeypatch, kind):
    from models import TaskStep, Message
    from services import digital_person_memory as memory
    current, home, project, origin, item, starts, submissions = loop_task
    if kind == 'confirmation_bypass':
        await current.projects.run_db(project.id, lambda _: TaskStep.update(status='awaiting_review').where(
            TaskStep.task == item['task_id'], TaskStep.step_key == 'test').execute())
    async def invoke(*args, **kwargs):
        if reply := await isolated_review_reply(current, kwargs):
            return reply
        from services import memory_query
        payload = await memory_query.pending(current.projects, await assessment_access(current))
        value = good_result(payload, item)
        if kind == 'false_completion':
            value['delegation_actions'] = [dict(id=item['id'], action='complete', summary='模型声称任务完成')]
        if kind == 'task_changed':
            await current.projects.run_db(project.id, lambda _: TaskStep.update(status='awaiting_review').where(
                TaskStep.task == item['task_id'], TaskStep.step_key == 'test').execute())
        if kind in {'message_changed', 'author_changed'}:
            def edit(_):
                row = Message.get_by_id('loop-develop')
                if kind == 'message_changed':
                    row.content += '验证依据只需关键结论。'
                else:
                    row.author_id = 'different-author'
                row.save()
                memory.capture_task_message(project.id, row)
            await current.projects.run_db(project.id, edit)
        return '<json>' + json.dumps(value) + '</json>', [], 'loop-model'
    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    result = await current.check(manual=False)
    saved = await database_state(current, home, origin)
    assert submissions == [] and saved['notices'] == []
    task = (await current.list_delegations(delegation_id=item['id']))['items'][0]
    assert task['status'] != 'completed' and task['followup_state'] != 'completed'
    if kind in {'message_changed', 'author_changed', 'false_completion'}:
        assert result['status'] == 'failed', result
        assert saved['knowledge'] == saved['receipts'] == []
        assert {row[1] for row in saved['messages']} == {'pending'}
    else:
        assert result['status'] == 'silent', result
        assert len(saved['knowledge']) == len(saved['receipts']) == 2
        if kind == 'task_changed':
            assert result['delegation_summary_updates'] == []
            assert not task.get('summary')


async def test_valid_json_without_claiming_pending_cannot_finish_or_write(loop_task, monkeypatch):
    current, home, project, origin, item, starts, submissions = loop_task
    async def invoke(*args, **kwargs):
        if reply := await isolated_review_reply(current, kwargs):
            return reply
        return '<json>{"decision":"silent","summary":"","source_ids":[]}</json>', [], 'loop-model'
    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    result = await current.check(manual=False)
    assert result['status'] == 'failed', result
    saved = await database_state(current, home, origin)
    assert {row[1] for row in saved['messages']} == {'pending'}
    assert saved['knowledge'] == saved['receipts'] == saved['notices'] == submissions == []


@pytest.mark.parametrize('reload_runtime', [False, True], ids=['retry','reload-and-retry'])
async def test_storage_failure_after_followup_preserves_receipts_and_retries_without_duplicate_execution(loop_task, monkeypatch, reload_runtime):
    from services import digital_person_assessment as assessment
    from services.digital_person_runtime import DigitalPersonRuntime
    current, home, project, origin, item, starts, submissions = loop_task
    commits = []
    original = assessment.commit
    def flaky_commit(*args, **kwargs):
        commits.append(args[2])
        if len(commits) == 1:
            raise RuntimeError('simulated storage failure')
        return original(*args, **kwargs)
    monkeypatch.setattr(assessment, 'commit', flaky_commit)
    async def invoke(*args, **kwargs):
        if reply := await isolated_review_reply(current, kwargs):
            return reply
        from services import memory_query
        payload = await memory_query.pending(current.projects, await assessment_access(current))
        value = good_result(payload, item)
        if not next(row for row in payload['delegations'] if row['id'] == item['id'])['followup_allowed']:
            value['delegation_actions'] = []
        return '<json>' + json.dumps(value) + '</json>', [], 'loop-model'
    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    failed = await current.check(manual=False)
    assert failed['status'] == 'failed', failed
    state = await database_state(current, home, origin)
    assert state['knowledge'] == state['receipts'] == state['notices'] == []
    assert all(row[1:] == ('pending', 0) for row in state['messages'])
    assert len(submissions) == len(starts) == 1
    if reload_runtime:
        current = DigitalPersonRuntime(current.projects, current.chats, None, current.bus)
    success = await current.check(manual=False)
    assert success['status'] == 'silent', success
    state = await database_state(current, home, origin)
    assert len(state['knowledge']) == len(state['receipts']) == 2
    assert len(state['notices']) == len(submissions) == len(starts) == 1
    assert (await current.check(manual=False))['sources']['no_work']


async def test_slow_source_revalidation_does_not_block_health_check(loop_task, monkeypatch):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from services import digital_person_memory as memory
    current, home, project, origin, item, starts, submissions = loop_task
    model_returned, entered, release = threading.Event(), threading.Event(), threading.Event()
    original = memory.source_text
    def slow(row):
        if model_returned.is_set():
            entered.set()
            assert release.wait(3)
        return original(row)
    monkeypatch.setattr(memory, 'source_text', slow)
    async def invoke(*args, **kwargs):
        if reply := await isolated_review_reply(current, kwargs):
            return reply
        from services import memory_query
        payload = await memory_query.pending(current.projects, await assessment_access(current))
        model_returned.set()
        return '<json>' + json.dumps(good_result(payload, item)) + '</json>', [], 'loop-model'
    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    app = FastAPI()
    @app.get('/health')
    async def health():
        return {'ok':True}
    checking = asyncio.create_task(current.check(manual=False))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        async with AsyncClient(transport=ASGITransport(app), base_url='http://test') as client:
            response = await asyncio.wait_for(client.get('/health'), .3)
            assert response.status_code == 200 and response.json() == {'ok':True}
        assert submissions == []
    finally:
        release.set()
        result = await checking
    assert result['status'] == 'silent', result
