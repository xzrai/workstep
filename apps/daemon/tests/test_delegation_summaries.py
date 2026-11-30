import copy
import pytest
from services.digital_person_delegations import validate_summaries
from services.digital_person_runtime import parse_check_result
from tests.test_digital_person_followup import seed
from tests.test_digital_person_runtime import runtime, chat_module
from tests.test_workflow_delegations import workflow_delegation


def update(**changes):
    return dict(dict(delegation_id='work', project_id='project', session_id='execution', summary='最新进展；仍待确认身份来源'), **changes)


@pytest.mark.parametrize('value', [None, {}, [None], [{}], [dict(delegation_id='work')],
    [update(status='completed')], [update(summary=' ')],
    [update(delegation_id='message')], [update(delegation_id='task')],
    [update(delegation_id='execution')], [update(project_id='wrong')],
    [update(session_id='wrong')], [update(), update()]])
def test_summary_contract_rejects_invalid_or_unscoped_updates(value):
    with pytest.raises(ValueError):
        validate_summaries(value, {'work': {'project_id': 'project', 'session_id': 'execution'}})


def test_summary_json_validation():
    import json
    decision = parse_check_result(json.dumps(dict(decision='silent', summary='', source_ids=[], delegation_summaries=[update()])))
    validate_summaries(decision['delegation_summaries'], {'work': {'project_id': 'project', 'session_id': 'execution'}})
    with pytest.raises(ValueError):
        parse_check_result('{"decision":"silent",broken}')


async def test_summary_batch_scope_and_atomic_stale_guard(runtime):
    service, home, _, sid, origin = await seed(runtime)
    manager = service.delegation_management
    def context(session=sid, project=home.id):
        return {'reflection_batch': [{'source_kind': 'chat', 'project_id': project, 'session_id': session}],
                'conversation': [{'id': 'new', 'project_id': project, 'session_id': session, 'created_at': '2026-11-29T14:00:00Z'}]}
    for wrong in (context(origin), context(project='wrong')):
        assert await manager.summary_sources(wrong) == {}
        assert wrong['delegation_summary_sources'] == []
    batch = context()
    sources = await manager.summary_sources(batch)
    assert batch['delegation_summary_sources'][0]['delegation_id'] == 'work'
    action = dict(delegation_id='work', project_id=home.id, session_id=sid, summary='后续会话新结论；身份来源未解决')
    before = copy.deepcopy((await service.state())['delegations'][0])
    assert await manager.write_summaries([action], sources) == ['work']
    saved = (await service.state())['delegations'][0]
    assert saved['summary'] == action['summary']
    assert saved['summary_updated_at'] == saved['updated_at']
    assert saved['status'] == before['status']
    assert saved.get('followup_state') == before.get('followup_state')
    assert (await service.list_delegations(delegation_id='work'))['items'][0]['summary'] == action['summary']
    assert await manager.write_summaries([dict(action, summary='旧摘要')], sources) == []
    fresh = await manager.summary_sources(context())
    await service.mutate(lambda state: state['delegations'][0].update(message_id='new-execution', updated_at='new'))
    assert await manager.write_summaries([action], fresh) == []


async def test_summary_written_by_real_check_without_model_state_changes(runtime, monkeypatch):
    service, home, _, sid, _ = await seed(runtime)
    await service.mutate(lambda state: state['delegations'][0].update(followup_state='pending'))
    async def decide(context):
        await context['_load']()
        assert context['delegation_summary_sources'][0]['delegation_id'] == 'work'
        return dict(decision='silent', summary='', source_ids=[], delegation_summaries=[
            dict(delegation_id='work', project_id=home.id, session_id=sid, summary='最新会话核查，尚有未决事项')])
    monkeypatch.setattr(service, '_decide', decide)
    monkeypatch.setattr('services.digital_person_channels.get_bindings', lambda: [])
    result = await service.check()
    assert result['status'] != 'failed', result.get('error')
    saved = (await service.state())['delegations'][0]
    assert saved['summary'] == '最新会话核查，尚有未决事项'
    assert saved['status'] == 'completed'
    assert saved['followup_state'] == 'pending'


@pytest.mark.parametrize('invalid', [False, True])
async def test_completed_delegation_later_session_messages_update_summary(runtime, monkeypatch, invalid):
    from datetime import timedelta
    from models.chat_session import ChatMessage
    from models.fields import utc_now
    from tests.memory_turn_fixture import create_completed_user, create_completed_reply
    service, home, _, sid, _ = await seed(runtime)
    await service.mutate(lambda state: state['delegations'][0].update(
        status='completed', followup_state='completed', notified=True))
    def messages(_):
        create_completed_user(id='later-user', session=sid, role='user', status='completed',
                              content='后续发现身份来源仍有问题，需要限定旧结论。', created_at=utc_now()-timedelta(minutes=2))
        create_completed_reply(id='later-assistant', session=sid, role='assistant', status='succeeded',
                           content='最新核查：旧结论需限定，身份分裂原因未定位。', created_at=utc_now()-timedelta(minutes=1), ended_at=utc_now()-timedelta(minutes=1))
    await service.projects.run_db(home.id, messages)
    async def decide(context):
        await context['_load']()
        assert {'later-user', 'later-assistant'}.issubset({m['id'] for m in context['conversation']})
        assert context['delegations'] == []  # no follow-up action is eligible anymore
        source, = context['delegation_summary_sources']
        assert source['delegation_id'] == 'work'
        item = dict(delegation_id='work', project_id=home.id, session_id=sid,
                    summary='最新核查：旧结论需限定，身份分裂原因未定位。')
        if invalid:
            item['status'] = 'failed'
        return dict(decision='silent', summary='', source_ids=[], delegation_summaries=[item])
    monkeypatch.setattr(service, '_decide', decide)
    monkeypatch.setattr('services.digital_person_channels.get_bindings', lambda: [])
    result = await service.check()
    saved = (await service.state())['delegations'][0]
    assert saved['status'] == 'completed' and saved['followup_state'] == 'completed'
    if invalid:
        assert result['status'] == 'failed'
        assert 'summary' not in saved
    else:
        assert result['status'] != 'failed', result.get('error')
        assert saved['summary'].startswith('最新核查')
        assert result['delegation_summary_updates'] == ['work']


async def test_slow_summary_persistence_keeps_event_loop_responsive(runtime, monkeypatch):
    import asyncio
    import threading
    from services import digital_person_memory_index as index
    service, home, _, sid, _ = await seed(runtime)
    context = {'delegation_messages': [{'project_id': home.id, 'session_id': sid}]}
    manager = service.delegation_management
    sources = await manager.summary_sources(context)
    entered, release = threading.Event(), threading.Event()
    original = index.mutate_state
    def slow(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return original(*args, **kwargs)
    monkeypatch.setattr(index, 'mutate_state', slow)
    task = asyncio.create_task(manager.write_summaries([
        dict(delegation_id='work', project_id=home.id, session_id=sid, summary='最新进展')], sources))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        await asyncio.wait_for(asyncio.sleep(.01), .3)
    finally:
        release.set()
    assert await task == ['work']


@pytest.mark.parametrize('status', ['running', 'completed', 'failed', 'stopped'])
async def test_summary_claim_cannot_change_execution_status(runtime, status):
    service, home, _, sid, _ = await seed(runtime)
    await service.mutate(lambda state: state['delegations'][0].update(status=status))
    manager = service.delegation_management
    sources = await manager.summary_sources({'delegation_messages': [{'project_id': home.id, 'session_id': sid}]})
    await manager.write_summaries([dict(delegation_id='work', project_id=home.id, session_id=sid,
                                      summary='模型声称任务已完成或失败')], sources)
    assert (await service.state())['delegations'][0]['status'] == status


async def test_workflow_stage_remains_executor_owned(workflow_delegation):
    from services.workflow_delegations import read_task
    current, _, project, workflow, origin, _, _ = workflow_delegation
    item = await current.delegate(project.id, '开发', origin, 'summary-state', workflow_id=workflow['id'])
    before = await current.projects.run_db(project.id, lambda _: read_task(item))
    sources = await current.delegation_management.summary_sources({
        'reflection_batch': [{'source_kind': 'task', 'project_id': project.id, 'session_id': item['task_id']}]})
    assert list(sources) == [item['id']]
    await current.delegation_management.write_summaries([
        dict(delegation_id=item['id'], project_id=project.id, task_id=item['task_id'], summary='最新任务进展')], sources)
    for key in (item['id'], item['task_id']):
        with pytest.raises(ValueError):
            await current.delegation_management.write_summaries([
                dict(delegation_id=key, project_id=project.id, session_id=item['task_id'], summary='已完成')], sources)
    after = await current.projects.run_db(project.id, lambda _: read_task(item))
    assert after['status'] == before['status'] == 'running'
    assert after['steps'] == before['steps']


async def test_legacy_delegation_without_instruction_keeps_assessment_readable(runtime):
    service, home, _, sid, _ = await seed(runtime)
    def legacy(state):
        item = state['delegations'][0]
        item.pop('instruction')
        item.pop('root_instruction', None)
    await service.mutate(legacy)
    context = {'delegation_messages': [{'project_id': home.id, 'session_id': sid}]}
    sources = await service.delegation_management.summary_sources(context)
    assert set(sources) == {'work'}
    assert context['delegation_summary_sources'][0]['goal'] == ''
    assert 'instruction' not in (await service.state())['delegations'][0]
