import copy
import json

import pytest

from services.digital_person_delegations import validate_summaries
from tests.test_workflow_delegations import workflow_delegation
from tests.test_digital_person_runtime import runtime, chat_module


def test_task_summary_requires_exact_registered_task_and_cannot_set_state():
    source = {'work': {'project_id':'p', 'task_id':'task', 'session_id':''}}
    good = dict(delegation_id='work', project_id='p', task_id='task', summary='开发完成，测试待执行')
    validate_summaries([good], source)
    for bad in (dict(good, task_id='other'), dict(good, status='completed'),
                dict(delegation_id='work', project_id='p', session_id='task', summary='误当会话')):
        with pytest.raises(ValueError):
            validate_summaries([bad], source)


async def test_task_batch_can_write_summary_without_touching_steps(workflow_delegation):
    from services.workflow_delegations import read_task
    current, _, project, workflow, origin, _, _ = workflow_delegation
    item = await current.delegate(project.id, '开发', origin, 'summary-contract', workflow_id=workflow['id'])
    before = await current.projects.run_db(project.id, lambda _: read_task(item))
    context = {'reflection_batch':[{'source_kind':'task', 'project_id':project.id, 'session_id':item['task_id']}]}
    sources = await current.delegation_management.summary_sources(context)
    assert list(sources) == [item['id']]
    update = dict(delegation_id=item['id'], project_id=project.id, task_id=item['task_id'], summary='任务最新进展')
    assert await current.delegation_management.write_summaries([update], sources) == [item['id']]
    after = await current.projects.run_db(project.id, lambda _: read_task(item))
    assert after['status'] == before['status'] and after['steps'] == before['steps']
    assert (await current.list_delegations(delegation_id=item['id']))['items'][0]['summary'] == update['summary']
    fresh = await current.delegation_management.summary_sources(context)
    from models import TaskStep
    await current.projects.run_db(project.id, lambda _: TaskStep.update(status='failed').where(
        TaskStep.task == item['task_id']).execute())
    assert await current.delegation_management.write_summaries([dict(update, summary='过时摘要')], fresh) == []


async def test_waiting_task_followup_uses_original_coordinator_once(workflow_delegation, monkeypatch):
    from models import Task
    current, _, project, workflow, origin, starts, messages = workflow_delegation
    item = await current.delegate(project.id, '开发并测试', origin, 'task-followup', workflow_id=workflow['id'])
    await current.projects.run_db(project.id, lambda _: Task.update(
        status='waiting', status_reason='manual_continue').where(Task.id == item['task_id']).execute())
    manager = current.delegation_management
    eligible = await manager.eligible(await current.state())
    assert [row['id'] for row in eligible] == [item['id']]
    original = copy.deepcopy(eligible[0])
    action = dict(id=item['id'], action='continue', instruction='继续核查未完成的测试', summary='已安排继续测试')
    await manager.apply([action], eligible, None)
    assert len(starts) == 1 and messages[0][:2] == (item['task_id'], action['instruction'])
    assert (await current.state())['delegations'][0]['automatic_takeovers'] == 1
    await manager.apply([action], [original], None)
    assert len(messages) == 1
    assert await manager.eligible(await current.state()) == []


async def test_task_automatic_takeover_limit_requests_user_without_resubmitting(workflow_delegation):
    from models import Task
    current, _, project, workflow, origin, starts, messages = workflow_delegation
    item = await current.delegate(project.id, '完成测试', origin, 'takeover-limit', workflow_id=workflow['id'])
    await current.projects.run_db(project.id, lambda _: Task.update(
        status='waiting', status_reason='manual_continue').where(Task.id == item['task_id']).execute())
    await current.mutate(lambda state: state['delegations'][0].update(automatic_takeovers=4))
    manager = current.delegation_management
    eligible = await manager.eligible(await current.state())
    await manager.apply([dict(id=item['id'], action='continue', instruction='继续测试')], eligible, None)
    assert len(starts) == 1 and messages == []
    assert (await current.state())['delegations'][0]['followup_state'] == 'needs_user'


def test_prompt_orders_followup_summary_knowledge_notification_and_preserves_redline():
    from services.digital_person_assessment import instruction
    from services.digital_person import DigitalPersonProfile
    prompt = instruction(DigitalPersonProfile())
    positions = [prompt.index(value) for value in (
        'Step 2: Follow up', 'Step 3: Update delegation summaries',
        'Step 4: Extract', 'Step 5: Decide notifications', 'Step 6: Return')]
    assert positions == sorted(positions)
    assert 'Do not use computer/browser UI' in prompt
    assert 'request user input or access approval' in prompt
    assert 'sub-agent' in prompt and 'same unattended boundaries' in prompt
    assert 'task_id' in prompt and 'Never change task/step status' in prompt


@pytest.mark.parametrize('reason', ['manual_review','manual_start','tool_approval','user_input','user_stop'])
async def test_task_followup_never_bypasses_user_confirmation(workflow_delegation, reason):
    from models import Task, TaskStep
    current, _, project, workflow, origin, starts, messages = workflow_delegation
    item = await current.delegate(project.id, '完成任务', origin, 'blocked-' + reason, workflow_id=workflow['id'])
    def block(_):
        Task.update(status='stopped' if reason == 'user_stop' else 'waiting', status_reason=reason).where(
            Task.id == item['task_id']).execute()
        if reason == 'manual_review':
            TaskStep.update(status='awaiting_review').where(TaskStep.task == item['task_id']).execute()
        elif reason == 'manual_start':
            TaskStep.update(status='awaiting_start').where(TaskStep.task == item['task_id']).execute()
        elif reason in {'tool_approval', 'user_input'}:
            TaskStep.update(status='running', waiting_interactions_json=json.dumps({'pending':reason})).where(
                TaskStep.task == item['task_id']).execute()
    await current.projects.run_db(project.id, block)
    manager = current.delegation_management
    eligible = await manager.eligible(await current.state())
    before = await current.list_delegations(delegation_id=item['id'])
    await manager.apply([dict(id=item['id'], action='continue', instruction='强行继续')], eligible, None)
    after = await current.list_delegations(delegation_id=item['id'])
    assert messages == [] and len(starts) == 1
    assert after['items'][0]['status'] == before['items'][0]['status']
    assert after['items'][0]['steps'] == before['items'][0]['steps']


@pytest.mark.parametrize('retry_commit', [False, True])
async def test_program_applies_followup_summary_knowledge_then_notice(workflow_delegation, monkeypatch, retry_commit):
    import main
    from models import Task, Message
    from services import digital_person_assessment as assessment, digital_person_memory as memory
    current, _, project, workflow, origin, _, messages = workflow_delegation
    item = await current.delegate(project.id, '开发并测试', origin, 'ordered-task', workflow_id=workflow['id'])
    def seed(_):
        Task.update(status='waiting', status_reason='manual_continue').where(Task.id == item['task_id']).execute()
        from models.fields import utc_now
        row = Message.create(id='task-user', task=item['task_id'], step_key='develop', position=0, role='user', created_at=utc_now(),
                             author_id='owner', content='技术报告保留验证依据。', run_status='completed')
        memory.capture_task_message(project.id, row)
    await current.projects.run_db(project.id, seed)
    events = []
    original_submit = main.coordinator_module.submit_message
    async def submit(*args, **kwargs):
        events.append('followup')
        return await original_submit(*args, **kwargs)
    monkeypatch.setattr(main.coordinator_module, 'submit_message', submit)
    manager = current.delegation_management
    original_write, original_commit, original_notify = manager.write_summaries, assessment.commit, current._notify
    async def write(*args):
        value = await original_write(*args)
        events.append('summary')
        return value
    def commit(*args):
        events.append('knowledge')
        if retry_commit and events.count('knowledge') == 1:
            raise RuntimeError('knowledge store temporarily unavailable')
        return original_commit(*args)
    async def notify(*args, **kwargs):
        events.append('notice')
        return await original_notify(*args, **kwargs)
    monkeypatch.setattr(manager, 'write_summaries', write)
    monkeypatch.setattr(assessment, 'commit', commit)
    monkeypatch.setattr(current, '_notify', notify)
    async def decide(context):
        await context['_load']()
        message = next(row for row in context['conversation'] if row['role'] == 'user')
        return dict(decision='silent', summary='', source_ids=[],
            delegation_actions=[] if messages else [dict(id=item['id'], action='continue', instruction='继续测试', summary='已安排继续测试')],
            delegation_summaries=[dict(delegation_id=item['id'], project_id=project.id,
                task_id=item['task_id'], summary='已提交测试跟进，结果待返回')],
            memories=[dict(summary='技术报告保留验证依据', kind='preference', outcome='stated', source_ids=message['memory_ids'])])
    monkeypatch.setattr(current, '_decide', decide)
    result = await current.check(manual=False)
    if retry_commit:
        assert result['status'] == 'failed', result
        assert len(messages) == 1 and events == ['followup','summary','knowledge']
        result = await current.check(manual=False)
    assert result['status'] == 'silent', result
    if retry_commit:
        assert events.count('followup') == events.count('notice') == 1
        assert events.count('knowledge') == 2
    else:
        assert events == ['followup','summary','knowledge','notice']
    assert result['delegation_summary_updates'] == [item['id']]
    assert result['memory_processing']['knowledge']['created'] == 1
    assert (await current.list_delegations(delegation_id=item['id']))['items'][0]['summary'] == '已提交测试跟进，结果待返回'
    assert len(messages) == 1
    assert (await current.check(manual=False))['sources']['no_work']


async def test_task_completion_uses_executor_state_and_not_model_claim(workflow_delegation, monkeypatch):
    from models import Task, TaskStep
    current, home, project, workflow, origin, _, _ = workflow_delegation
    item = await current.delegate(project.id, '实现任务', origin, 'completed-task', workflow_id=workflow['id'])
    def finish(_):
        Task.update(status='completed').where(Task.id == item['task_id']).execute()
        TaskStep.update(status='passed').where(TaskStep.task == item['task_id']).execute()
    await current.projects.run_db(project.id, finish)
    async def decide(context):
        await context['_load']()
        return dict(decision='silent', summary='', source_ids=[], delegation_actions=[
            dict(id=item['id'], action='complete', summary='任务各阶段已通过')])
    monkeypatch.setattr(current, '_decide', decide)
    result = await current.check(manual=False)
    assert result['status'] == 'silent', result
    assert (await current.state())['delegations'][0]['followup_state'] == 'completed'
    assert (await current.check(manual=False))['sources']['no_work']
