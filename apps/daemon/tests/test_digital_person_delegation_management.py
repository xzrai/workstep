import asyncio
import threading

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from models.chat_session import ChatMessage
from models.fields import utc_now
from tests.test_digital_person_followup import seed
from tests.test_digital_person_runtime import chat_module, runtime


@pytest.mark.asyncio
@pytest.mark.parametrize('source_ids', [[], ['result'], ['work']])
async def test_assessment_can_process_delegation_with_empty_memory_queue(runtime, monkeypatch, source_ids):
    service, home, _, _, origin = await seed(runtime)
    delegation_created = utc_now()
    await service.mutate(lambda state: state['delegations'][0].update(
        followup_state='pending', created_at=delegation_created))
    calls = []

    async def decide(context):
        await context['_load']()
        assert context['reflection_batch'] == []
        delegation, = context['delegations']
        assert delegation['message_id'] == 'result'
        assert delegation['goal'] == '核对构建'
        assert 'instruction' not in delegation
        assert delegation['created_at'] == delegation_created.isoformat()
        message, = context['delegation_messages']
        assert message['id'] == 'result'
        assert 'content' not in message  # Outside the message batch: read on demand.
        calls.append('assessment')
        return {'decision': 'silent', 'summary': '', 'source_ids': source_ids,
                'delegation_actions': [{'id': 'work', 'action': 'complete', 'summary': '核对通过',
                                        'evidence': '真实执行结果'}]}

    monkeypatch.setattr(service, '_decide', decide)
    monkeypatch.setattr('services.digital_person_channels.get_bindings', lambda: [])
    entered, release = threading.Event(), threading.Event()
    original_select = ChatMessage.select

    def slow_result_select(*fields):
        if any(field is ChatMessage.id for field in fields) and any(
            field is ChatMessage.status for field in fields
        ):
            entered.set()
            assert release.wait(3)
        return original_select(*fields)

    monkeypatch.setattr(ChatMessage, 'select', slow_result_select)
    app = FastAPI()

    @app.get('/health')
    async def health():
        return {'ok': True}

    checking = asyncio.create_task(service.check())
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        async with AsyncClient(transport=ASGITransport(app), base_url='http://test') as client:
            assert (await asyncio.wait_for(client.get('/health'), .3)).status_code == 200
    finally:
        release.set()
        result = await checking
    assert result['status'] != 'failed', result
    await service.check()
    assert calls == ['assessment']
    state = await service.state()
    assert state['delegations'][0]['followup_state'] == 'completed'
    assert state['runs'][0]['deliveries'][0]['session_id'] == origin


@pytest.mark.asyncio
async def test_foreground_context_reads_latest_execution_status_before_assessment(runtime):
    service, _, _, _, origin = await seed(runtime)
    await service.mutate(lambda state: state['delegations'][0].update(followup_state='pending'))
    snapshot = await service.delegation_management.for_conversation(origin)
    assert [(item['status'], item['content']) for item in snapshot] == [('completed', '')]
    assert await service.delegation_management.for_conversation('different-session') == []


async def wait_for_status(service, project_id, message_id):
    async with asyncio.timeout(5):
        while True:
            message = await service.projects.run_db(project_id, lambda _: ChatMessage.get_by_id(message_id))
            if message.status not in ('running', 'queued'):
                return message
            await asyncio.sleep(.01)


async def test_chat_reads_delegation_background_without_performing_followup(runtime, monkeypatch):
    service, home, _, _, origin = await seed(runtime)
    await service.mutate(lambda state: state['delegations'][0].update(followup_state='pending'))
    prompts = []

    async def invoke(_engine, _model, _cwd, prompt, *args, **kwargs):
        prompts.append((prompt, kwargs.get('system_prompt', '')))
        return ('已经核对通过。<delegation_actions>'
                '[{"id":"work","action":"complete","summary":"核对通过","evidence":"真实执行结果"}]'
                '</delegation_actions>', [], 'foreground-thread')

    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    accepted = await service.projects.run_db(home.id, lambda _: service.chats.submit_message(
        home.id, origin, '之前的委派完成了吗？', 'foreground-query', schedule=False))
    service.chats.start_queued_turn(accepted.turn_id)
    result = await wait_for_status(service, home.id, accepted.assistant_message_id)
    assert result.status == 'succeeded', result.content
    assert '<delegation_actions>' in result.content
    assert len(prompts) == 1
    prompt, system = prompts[0]
    assert '之前的委派完成了吗？' in prompt
    assert '<delegations>' not in prompt
    assert '- `work` · 核对构建 · **Follow-up pending**' in system
    assert '真实执行结果' not in system
    assert 'delegation_actions' not in system
    assert (await service.state())['delegations'][0]['followup_state'] == 'pending'
    import json
    assert 'delegation_followup' not in json.loads(result.context_json or '{}')
    assert not (await service.state())['runs']


async def test_retired_chat_action_receipts_do_not_execute_on_next_reflection(runtime, monkeypatch):
    import json
    service, home, _, _, origin = await seed(runtime)
    await service.mutate(lambda state: state['delegations'][0].update(followup_state='pending'))
    await service.projects.run_db(home.id, lambda _: ChatMessage.create(
        id='old-chat-action', session=origin, role='assistant', status='completed', content='旧回复',
        created_at=utc_now(), context_json=json.dumps({'delegation_followup': [{
            'action': {'id': 'work', 'action': 'complete', 'summary': '旧动作', 'evidence': '真实执行结果'},
            'result_id': 'result', 'question_id': None}]})))
    calls = []
    async def decide(context):
        calls.append('reflection')
        return {'decision': 'silent', 'summary': '重新评估', 'source_ids': [], 'delegation_actions': []}
    monkeypatch.setattr(service, '_decide', decide)
    await service.check()
    assert calls == ['reflection']
    task, = (await service.state())['delegations']
    assert task['followup_state'] == 'pending'
    assert not task['notified']


@pytest.mark.parametrize('bound', [True, False])
async def test_channel_reply_reads_only_its_own_delegation_regardless_of_binding(runtime, monkeypatch, bound):
    from agent_assistants.channel_chat import ChannelChatModule
    from services.digital_person_runtime import DigitalPersonRuntime

    service, home, store, _, origin = await seed(runtime)
    module = ChannelChatModule(service.bus, service.projects, register=False)
    service = DigitalPersonRuntime(service.projects, service.chats, None, service.bus, channel_chats=module)
    sid = await service.projects.run_db(home.id, lambda _: module.create_session(home.id, title='渠道')['id'])
    store.set('channel_bots', {'sessions': {'bot:group:room': sid}, 'session_sources': {}, 'bots': []})
    store.set('digital_person_channels', [
        {'bot_id': 'bot', 'conversation_type': 'group', 'conversation_id': 'room', 'notify': True}
    ] if bound else [])
    monkeypatch.setattr('services.digital_person_channels.config_store', store)
    monkeypatch.setattr('agent_assistants.channel_chat.config_store', store)
    await service.mutate(lambda state: state['delegations'][0].update(followup_state='pending'))
    await service.mutate(lambda state: state['delegations'].append(
        {**state['delegations'][0], 'id': 'private', 'execution_id': 'private',
         'session_id': 'private-session', 'origin_session_id': 'unrelated'}))
    await service.mutate(lambda state: state['delegations'].append(
        {**state['delegations'][0], 'id': 'own', 'execution_id': 'own',
         'session_id': 'own-session', 'origin_session_id': sid}))
    prompts = []

    async def invoke(_engine, _model, _cwd, prompt, *args, **kwargs):
        system = kwargs.get('system_prompt', '')
        prompts.append((prompt, system))
        assert '- `own` · 核对构建' in system
        assert '- `work`' not in system and '- `private`' not in system
        return ('已经核对通过。<delegation_actions>'
                '[{"id":"work","action":"complete","summary":"核对通过","evidence":"真实执行结果"}]'
                '</delegation_actions>', [], 'channel-thread')

    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    accepted = await service.projects.run_db(home.id, lambda _: module.submit_message(
        home.id, sid, '刚才通知的任务完成了吗？', 'channel-followup', schedule=False))
    module.start_queued_turn(accepted.turn_id)
    result = await wait_for_status(service, home.id, accepted.assistant_message_id)
    assert result.status == 'succeeded', result.content
    assert len(prompts) == 1
    assert '<delegations>' not in prompts[0][0]
    if bound:
        assert '<delegation_actions>' in result.content
        assert 'delegation_actions' not in prompts[0][1]
    assert (await service.state())['delegations'][0]['followup_state'] == 'pending'
    assert (await service.state())['delegations'][0]['origin_session_id'] == origin


async def test_bound_channel_context_config_read_does_not_block_health(runtime, monkeypatch):
    service, _, _, _, _ = await seed(runtime)
    entered, release = threading.Event(), threading.Event()

    def slow_binding(_, main):
        entered.set()
        assert release.wait(3)
        return {main}

    monkeypatch.setattr('services.digital_person_channels.shared_origins', slow_binding)
    app = FastAPI()

    @app.get('/health')
    async def health():
        return {'ok': True}

    loading = asyncio.create_task(service.delegation_management.for_conversation('channel'))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        async with AsyncClient(transport=ASGITransport(app), base_url='http://test') as client:
            assert (await asyncio.wait_for(client.get('/health'), .3)).status_code == 200
    finally:
        release.set()
        items = await loading
    assert [item['id'] for item in items] == ['work']


async def test_system_delegation_list_is_recent_bounded_and_shows_confirmation(runtime):
    from services.digital_person_delegations import render_delegation_list

    service, home, _, sid, origin = await seed(runtime, status='running')
    first = (await service.state())['delegations'][0]
    await service.mutate(lambda state: state['delegations'][0].update(created_at='2026-11-23T23:00:00'))
    sessions = await service.projects.run_db(home.id, lambda _: [
        service.chats.create_session(home.id, title=f'复核{i}')['id'] for i in range(7)])
    await service.mutate(lambda state: state['delegations'].extend(
        {**first, 'id': f'item-{i}', 'execution_id': f'item-{i}', 'session_id': sessions[i],
         'created_at': f'2026-11-23T01:{i:02}:00',
         'message_id': f'result-{i}', 'instruction': '复核' * 80}
        for i in range(7)))
    await service.projects.run_db(home.id, lambda _: ChatMessage.insert_many([
        {'id': f'result-{i}', 'session': sessions[i], 'role': 'assistant', 'status': 'running',
         'content': '不在状态列表展示的正文', 'created_at': utc_now()}
        for i in range(7)
    ]).execute())
    service.delegation_management.track(first)
    service.delegation_management.interaction(home.id, 'result', 'interaction_request', {
        'interaction_id': 'approval', 'method': 'session/request_permission', 'title': '确认写入',
    })
    items = await service.delegation_management.for_conversation(origin)
    assert len(items) == 5
    assert items[0]['id'] == 'work'
    listing = render_delegation_list(items)
    assert '- `work` · 核对构建 · **Needs approval**\n  确认写入' in listing
    assert '复核' * 41 not in listing
    assert '不在状态列表展示的正文' not in listing


@pytest.mark.parametrize('updated,created,expected', [
    ('2026-11-28T12:34:56+00:00', '2026-11-27T01:00:00+00:00', '2026-11-28T20:34:56+08:00'),
    (None, '2026-11-27T01:00:00', '2026-11-27T09:00:00+08:00'),
    ('invalid', '2026-11-27T01:00:00+00:00', '2026-11-27T09:00:00+08:00'),
    (None, None, None),
])
def test_delegation_prompt_shows_latest_update_in_local_timezone(monkeypatch, updated, created, expected):
    import os
    import time
    from services.digital_person_delegations import render_delegation_list
    if not hasattr(time, 'tzset'):
        pytest.skip('Requires local timezone switching')
    previous = os.environ.get('TZ')
    monkeypatch.setenv('TZ', 'Asia/Shanghai')
    time.tzset()
    try:
        item = {'id': 'task', 'title': 'Review build', 'status': 'completed', 'question': None,
                'project_id': 'project', 'session_id': 'execution', 'origin_session_id': 'main',
                'updated_at': updated, 'created_at': created}
        rendered = render_delegation_list([item])
        if expected:
            assert f'updated_at={expected}' in rendered
        else:
            assert 'updated_at=' not in rendered
        assert rendered.startswith('<delegations>\n') and rendered.endswith('</delegations>\n')
    finally:
        if previous is None:
            os.environ.pop('TZ', None)
        else:
            os.environ['TZ'] = previous
        time.tzset()


async def test_resumed_codex_delegation_status_update_sends_only_list(runtime, monkeypatch):
    from types import SimpleNamespace

    service, home, _ = runtime
    chat = service.chats
    monkeypatch.setattr(chat, '_role_system_prompt', lambda _: '')
    context = {'delegation_list': '<delegations>\n- `work` · 核对构建 · **Queued**\n</delegations>\n',
               'delegation_candidates': [{'id': 'work'}], 'pending': [], 'previous': None}
    session = SimpleNamespace(extra={'digital_person_context': context}, project_id=home.id,
                              session_id='origin', engine='codex_sdk')
    first = chat._chat_system_prompt(session)
    assert 'background' in first.lower()
    assert '<delegation_actions>' not in first
    context['previous'] = context['fingerprints']
    context['delegation_list'] = '<delegations>\n- `work` · 核对构建 · **Running**\n</delegations>\n'
    updated = chat._chat_system_prompt(session)
    assert chat._turn_system_prompt_kwargs(session, updated) == {
        'system_prompt': context['delegation_list'], 'system_prompt_each_turn': True}


async def test_read_delegation_detail_by_id_uses_origin_scope_and_yields_during_sql(runtime, monkeypatch):
    import main
    from api.digital_person import router

    service, _, _, _, origin = await seed(runtime)
    monkeypatch.setattr(main, 'digital_person_runtime', service)
    entered, release = threading.Event(), threading.Event()
    original = ChatMessage.select

    def slow_select(*fields):
        if any(field is ChatMessage.content for field in fields):
            entered.set()
            assert release.wait(3)
        return original(*fields)

    monkeypatch.setattr(ChatMessage, 'select', slow_select)
    app = FastAPI()
    app.include_router(router)

    @app.get('/health')
    async def health():
        return {'ok': True}

    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        url = '/api/digital-person/delegations'
        wrong = await client.get(url, params={'delegation_id': 'work', 'origin_session_id': 'different'})
        assert wrong.json() == {'items': []}
        assert not entered.is_set()
        query = asyncio.create_task(client.get(url, params={'delegation_id': 'work', 'origin_session_id': origin}))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            assert (await asyncio.wait_for(client.get('/health'), .3)).status_code == 200
        finally:
            release.set()
            response = await query
        assert response.status_code == 200
        item, = response.json()['items']
        assert (item['id'], item['status'], item['result']) == ('work', 'completed', '真实执行结果')


async def test_background_skips_busy_origin_before_reading_body(runtime, monkeypatch):
    service, home, _, _, origin = await seed(runtime)
    await service.mutate(lambda state: state['delegations'][0].update(followup_state='pending'))
    await service.projects.run_db(home.id, lambda _: ChatMessage.create(
        id='busy-origin', session=origin, role='assistant', status='running', created_at=utc_now()))

    async def forbidden(_):
        pytest.fail('A busy origin must not trigger a model call')

    monkeypatch.setattr(service, '_decide', forbidden)
    result = await service.check()
    assert result['sources']['no_work'] is True
    assert (await service.state())['delegations'][0]['followup_state'] == 'pending'


async def test_memory_pending_returns_delegation_and_body_only_once(runtime, monkeypatch):
    from services import digital_person_memory, memory_query
    from tests.memory_turn_fixture import assessment_access

    service, home, _, _, _ = await seed(runtime)
    await service.mutate(lambda state: state['delegations'][0].update(followup_state='pending'))
    await service.projects.run_db(home.id, lambda _: digital_person_memory.capture_message(
        ChatMessage.get_by_id('result'), 'local'))
    seen = []

    async def invoke(*args, **kwargs):
        batch = await memory_query.pending(service.projects, await assessment_access(service))
        if '<delegation_review_agent>' not in kwargs['system_prompt']:
            return '{"decision":"silent","summary":"","source_ids":[]}', [], 'assessment-thread'
        assert batch['delegations'][0]['message_id'] == 'result'
        assert 'created_at' not in batch['delegations'][0]  # Legacy record without a timestamp.
        messages = [message for group in batch.get('conversations', [batch])
                    for message in group['conversation']]
        messages.extend(batch.get('delegation_messages', []))
        assert [m['content'] for m in messages if m['id'] == 'result'] == ['真实执行结果']
        seen.append(True)
        return ('{"decision":"silent","summary":"","source_ids":[],"delegation_actions":'
                '[{"id":"work","action":"complete","summary":"核对通过","evidence":"真实执行结果"}]}', [], 'assessment-thread')

    monkeypatch.setattr('services.digital_person_channels.get_bindings', lambda: [])
    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    result = await service.check()
    assert result['status'] != 'failed', result
    assert seen == [True]
    assert (await service.state())['delegations'][0]['followup_state'] == 'completed'


@pytest.mark.parametrize('actions', [[], [{'id': 'work', 'action': 'continue', 'instruction': '继续核对'}]])
async def test_stopped_delegation_is_not_returned_after_review(runtime, monkeypatch, actions):
    import json

    from services import memory_query
    from tests.memory_turn_fixture import assessment_access

    service, home, _, _, _ = await seed(runtime, status='stopped')
    interrupted = '后台服务已重启，本次生成已中断。'
    await service.projects.run_db(home.id, lambda _: ChatMessage.update(content=interrupted).where(
        ChatMessage.id == 'result').execute())
    await service.mutate(lambda state: state['delegations'][0].update(followup_state='pending'))
    seen = []

    async def invoke(*args, **kwargs):
        batch = await memory_query.pending(service.projects, await assessment_access(service))
        if '<delegation_review_agent>' not in kwargs['system_prompt']:
            return '{"decision":"silent","summary":"","source_ids":[]}', [], 'assessment-thread'
        delegation, = batch['delegations']
        assert delegation['followup_allowed'] is True
        assert 'delegation_messages' not in batch
        from services.chat_message_read import read_message
        message = await read_message(service.projects, delegation['session_id'], delegation['message_id'], delegation['project_id'])
        assert (delegation['status'], message['content']) == ('stopped', interrupted)
        seen.append(delegation['id'])
        return json.dumps({'decision': 'silent', 'summary': '', 'source_ids': [],
                           'delegation_actions': actions}), [], 'assessment-thread'

    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    monkeypatch.setattr('services.digital_person_channels.get_bindings', lambda: [])
    reviewed = await service.check()
    assert reviewed['status'] == 'silent', reviewed
    assert (await service.check())['sources']['no_work'] is True
    assert seen == ['work']
    delegation, = (await service.state())['delegations']
    assert delegation['followup_state'] == 'stopped'


@pytest.mark.parametrize('status', ['completed','failed','stopped'])
async def test_silent_model_without_notification_action_does_not_post_round_status(runtime,monkeypatch,status):
    service,home,_,_,origin=await seed(runtime,status=status)
    await service.mutate(lambda state:state['delegations'][0].update(followup_state='pending'))
    async def decide(context):
        await context['_load']()
        return {'decision':'silent','summary':'已评估','source_ids':['result'],'delegation_actions':[]}
    monkeypatch.setattr(service,'_decide',decide)
    monkeypatch.setattr('services.digital_person_channels.get_bindings',lambda:[])
    await service.check()
    messages=await service.projects.run_db(home.id,lambda _:[row.content for row in ChatMessage.select().where(ChatMessage.session==origin)])
    assert messages == []


@pytest.mark.parametrize('status,expected',[('completed','pending'),('failed','needs_user'),('stopped','stopped')])
async def test_model_notification_action_delivers_its_exact_text_once(runtime,monkeypatch,status,expected):
    service,home,_,_,origin=await seed(runtime,status=status)
    await service.mutate(lambda state:state['delegations'][0].update(followup_state='pending'))
    text='核对构建：本轮返回了具体结果，仍有验收边界。'
    async def decide(context):
        await context['_load']()
        return {'decision':'silent','summary':'已评估','source_ids':['result'],
                'delegation_actions':[{'id':'work','action':'notify','summary':text}]}
    monkeypatch.setattr(service,'_decide',decide)
    monkeypatch.setattr('services.digital_person_channels.get_bindings',lambda:[])
    await service.check();await service.check()
    messages=await service.projects.run_db(home.id,lambda _:list(ChatMessage.select().where(ChatMessage.session==origin)))
    assert [row.content for row in messages]==[text]
    assert (await service.state())['delegations'][0]['followup_state']==expected


async def test_model_continuation_notice_reaches_main_during_quiet_hours_once(runtime,monkeypatch):
    from services.digital_person import get_profile
    service,home,store,_,origin=await seed(runtime)
    await service.mutate(lambda state:state['delegations'][0].update(followup_state='continued'))
    hour=utc_now().astimezone().hour
    store.set('digital_person',{'enabled':True,'quiet_enabled':True,'quiet_start':hour,'quiet_end':(hour+1)%24})
    item,=await service.delegation_management.read((await service.state())['delegations'])
    text='核对构建：基础验证已通过，正在补验真实模型。'
    decision={'action':'continue','instruction':'补验真实模型','summary':text}
    monkeypatch.setattr('services.digital_person_channels.get_bindings',lambda:[])
    await service.delegation_management._report(item,decision,progress=True,profile=get_profile())
    assert any(row['status']=='notified' and row.get('model_delegation_notice') for row in (await service.state())['runs'])
    assert await service.projects.run_db(home.id,lambda _:ChatMessage.select().where(ChatMessage.session==origin).count())==1
    store.set('digital_person',{'enabled':True,'quiet_start':0,'quiet_end':0})
    await service.follow_delegations();await service.follow_delegations()
    messages=await service.projects.run_db(home.id,lambda _:list(ChatMessage.select().where(ChatMessage.session==origin)))
    assert [row.content for row in messages]==[text]


async def test_assessment_continues_unverified_work_and_closes_with_evidence(runtime, monkeypatch, tmp_path):
    import json
    from services import memory_query
    from tests.memory_turn_fixture import assessment_access

    service, _, store = runtime
    store.set('digital_person', {'enabled': True, 'quiet_start': 0, 'quiet_end': 0})
    target = await asyncio.to_thread(service.projects.init_project, tmp_path / 'execution')
    unverified = '导出功能已完成。\n尚未验证空表场景，结果不确定。'
    verified = '空表导出回归通过，3 个测试全部通过。'
    followup = '补跑空表导出回归，修复发现的问题并报告测试结果。'
    assessments = []

    async def invoke(_engine, _model, _cwd, prompt, *args, **kwargs):
        if 'Start this background assessment' in prompt:
            await memory_query.pending(service.projects, await assessment_access(service))
            return '{"decision":"silent","summary":"","source_ids":[]}', [], 'assessment-thread'
        if '<delegation_review_agent>' not in kwargs.get('system_prompt', ''):
            return (verified if followup in prompt else unverified), [], 'execution-thread'
        assert 'material gaps' in kwargs['system_prompt']
        batch = await memory_query.pending(service.projects, await assessment_access(service))
        delegation, = batch['delegations']
        messages = [message for group in batch.get('conversations', [batch])
                    for message in group['conversation']] + batch.get('delegation_messages', [])
        replies = [message['content'] for message in messages if message['id'] == delegation['message_id']]
        if replies:
            evidence, = replies
        else:
            from services.chat_message_read import read_message
            reply = await read_message(service.projects, delegation['session_id'], delegation['message_id'], delegation['project_id'])
            evidence = reply['content']
        assert delegation['goal'] == '实现导出并验证空表场景'
        if evidence == verified:
            assert delegation['instruction'] == followup
        else:
            assert 'instruction' not in delegation
        assessments.append(evidence)
        if len(assessments) == 1:
            action = {'action': 'complete', 'summary': '全部通过', 'evidence': '3 个测试全部通过'}
        elif evidence == unverified:
            action = {'action': 'continue', 'instruction': followup, 'summary':'导出已实现，空表未验，已继续安排补验。'}
        else:
            action = {'action': 'complete', 'summary': '空表导出回归通过', 'evidence': '3 个测试全部通过'}
        return json.dumps({'decision': 'silent', 'summary': '', 'source_ids': [],
                           'delegation_actions': [{'id': delegation['id'], **action}]}), [], 'assessment-thread'

    monkeypatch.setattr('services.digital_person_channels.get_bindings', lambda: [])
    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    first = await service.delegate(target.id, '实现导出并验证空表场景', request_id='first')
    await wait_for_status(service, target.id, first['message_id'])
    entered, release = threading.Event(), threading.Event()
    original_select = ChatMessage.select

    def slow_evidence_select(*fields):
        if len(fields) == 2 and fields[0] is ChatMessage.id and fields[1] is ChatMessage.content:
            entered.set()
            assert release.wait(3)
        return original_select(*fields)

    monkeypatch.setattr(ChatMessage, 'select', slow_evidence_select)
    app = FastAPI()

    @app.get('/health')
    async def health():
        return {'ok': True}

    checking = asyncio.create_task(service.check())
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        async with AsyncClient(transport=ASGITransport(app), base_url='http://test') as client:
            assert (await asyncio.wait_for(client.get('/health'), .3)).status_code == 200
    finally:
        release.set()
        await checking
    items = (await service.state())['delegations']
    assert items[0]['followup_state'] == 'pending'
    assert not items[0].get('notified')

    await service.check()
    state = await service.state()
    original, = state['delegation_executions']
    continued, = state['delegations']
    assert original['id'] == continued['id'] == first['id']
    assert original['followup_state'] == 'continued'
    assert continued['session_id'] == first['session_id']
    assert continued['instruction'] == followup
    assert (await wait_for_status(service, target.id, continued['message_id'])).content == verified
    origin=first['origin_session_id']
    messages=await service.projects.run_db((await service.home()).id,lambda _:list(ChatMessage.select().where(ChatMessage.session==origin)))
    assert [row.content for row in messages]==['导出已实现，空表未验，已继续安排补验。']

    await service.check()
    assert (await service.state())['delegations'][-1]['followup_state'] == 'completed'
    assert assessments == [unverified, unverified, verified]



async def test_recovery_deduplicates_continuation_saved_before_delegation_record(runtime, monkeypatch, tmp_path):
    service, _, _ = runtime
    target = await asyncio.to_thread(service.projects.init_project, tmp_path / 'execution')

    async def invoke(*args, **kwargs):
        return '已执行，等待核对', [], 'execution-thread'

    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    first = await service.delegate(target.id, '核对结果', request_id='first')
    assert (await wait_for_status(service, target.id, first['message_id'])).status == 'succeeded'
    await service.delegation_management.refresh()
    real_mutate = service.mutate
    blocked = True

    async def interrupt(change):
        nonlocal blocked
        if blocked and change.__name__ == 'record':
            blocked = False
            raise RuntimeError('interrupted after project commit')
        return await real_mutate(change)

    monkeypatch.setattr(service, 'mutate', interrupt)
    args = (target.id, '运行回归测试', first['origin_session_id'], 'stable-followup', first['id'])
    with pytest.raises(RuntimeError, match='interrupted'):
        await service.delegate(*args, automatic_result_id=first['message_id'])
    service.chats._turn_keys.clear()
    recovered = await service.delegate(*args, automatic_result_id=first['message_id'])
    assert recovered['session_id'] == first['session_id']
    assert (await wait_for_status(service, target.id, recovered['message_id'])).status == 'succeeded'
    count = await service.projects.run_db(target.id, lambda _: ChatMessage.select().where(
        ChatMessage.session == first['session_id'], ChatMessage.author_type == 'internal').count())
    assert count == 1


async def test_duplicate_background_actions_only_submit_one_continuation(runtime, monkeypatch, tmp_path):
    from services.digital_person import get_profile

    service, _, store = runtime
    store.set('digital_person', {'enabled': True, 'quiet_start': 0, 'quiet_end': 0})
    target = await asyncio.to_thread(service.projects.init_project, tmp_path / 'execution')
    release = asyncio.Event()

    async def invoke(*args, **kwargs):
        await release.wait()
        return '已执行，等待核对', [], 'execution-thread'

    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    initial = await service.delegate(target.id, '核对结果', request_id='first')
    release.set()
    await wait_for_status(service, target.id, initial['message_id'])
    await service.delegation_management.refresh()
    management = service.delegation_management
    candidates = await management.eligible(await service.state())
    assert len(candidates) == 1
    actions = [{'id': initial['id'], 'action': 'continue', 'instruction': '运行回归测试'}]
    profile = get_profile()
    await asyncio.gather(management.apply(actions, candidates, profile),
                         management.apply(actions, candidates, profile))
    state = await service.state()
    rows = state['delegations']
    assert len(rows) == len(state['delegation_executions']) == 1
    assert state['delegation_executions'][0]['followup_state'] == 'continued'
    assert rows[0]['id'] == initial['id']
    await wait_for_status(service, target.id, rows[0]['message_id'])
    await management.refresh()
    candidates = await management.eligible(await service.state())
    assert {item['id'] for item in candidates} == {rows[0]['id']}
    monkeypatch.setattr('services.digital_person_channels.get_bindings', lambda: [])
    await management.apply([{'id': rows[0]['id'], 'action': 'continue', 'instruction': '重新验证'}],
                           candidates, profile)
    rows = (await service.state())['delegations']
    assert len(rows) == 1
    assert rows[0]['followup_state'] == 'pending'
    assert rows[0]['automatic_takeovers'] == 2
    await wait_for_status(service, target.id, rows[0]['message_id'])


async def test_pending_approval_is_reported_once_without_ending_execution(runtime, monkeypatch):
    service, home, _, _, _ = await seed(runtime, status='running')
    await service.mutate(lambda state: state['delegations'][0].update(followup_state='pending'))
    item = (await service.state())['delegations'][0]
    management = service.delegation_management
    management.track(item)
    management.interaction(home.id, 'result', 'interaction_request', {
        'interaction_id': 'approval-1', 'method': 'session/request_permission', 'title': '写入清单',
    })
    calls = []

    async def decide(context):
        await context['_load']()
        assert context['delegations'][0]['question']['title'] == '写入清单'
        calls.append(True)
        return {'decision': 'silent', 'summary': '', 'source_ids': [], 'delegation_actions': [
            {'id': 'work', 'action': 'needs_user', 'summary': '请在执行会话审批写入清单'},
        ]}

    monkeypatch.setattr(service, '_decide', decide)
    monkeypatch.setattr('services.digital_person_channels.get_bindings', lambda: [])
    await service.check()
    await service.check()
    assert calls == [True]
    item = (await service.state())['delegations'][0]
    assert item['followup_state'] == 'pending'
    assert item['reported_question'] == 'approval-1'
    assert (await service.projects.run_db(home.id, lambda _: ChatMessage.get_by_id('result'))).status == 'running'


async def test_foreground_delegation_read_yields_during_slow_sql(runtime, monkeypatch):
    service, _, _, _, origin = await seed(runtime)
    await service.mutate(lambda state: state['delegations'][0].update(followup_state='pending'))
    entered, release = threading.Event(), threading.Event()
    original = ChatMessage.select

    def slow_select(*args):
        if ChatMessage.status in args:
            entered.set()
            assert release.wait(3)
        return original(*args)

    monkeypatch.setattr(ChatMessage, 'select', slow_select)
    app = FastAPI()

    @app.get('/health')
    async def health():
        return {'ok': True}

    task = asyncio.create_task(service.delegation_management.for_conversation(origin))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            assert (await asyncio.wait_for(client.get('/health'), .3)).status_code == 200
    finally:
        release.set()
        await task


async def test_automatic_takeovers_count_per_task_and_escalate_only_after_more_than_three(runtime, monkeypatch, tmp_path):
    from services.digital_person import get_profile
    service, home, store = runtime
    store.set('digital_person', {'enabled': True, 'quiet_start': 0, 'quiet_end': 0})
    target = await asyncio.to_thread(service.projects.init_project, tmp_path / 'takeover-worker')
    calls = []
    async def invoke(*args, **kwargs):
        calls.append('worker')
        return '仍未完成，请确认继续补验。', [], 'worker-thread'
    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    monkeypatch.setattr('services.digital_person_channels.get_bindings', lambda: [])
    first = await service.delegate(target.id, '核对构建', request_id='takeover-first')
    await wait_for_status(service, target.id, first['message_id'])
    for count in range(5):
        item, = await service.delegation_management.read((await service.state())['delegations'])
        context = {}
        await service.delegation_management.attach(context, [item])
        assert context['delegations'][0]['automatic_takeovers'] == count
        assert item.get('automatic_takeovers', 0) == count
        await service.delegation_management.apply([{'id':item['id'], 'action':'continue',
            'instruction':'按原目标继续补验，不扩大范围。', 'summary':'核对构建：已安排继续补验。'}], [item], get_profile())
        current, = (await service.state())['delegations']
        if count < 4:
            assert current.get('automatic_takeovers') == count + 1, current
            assert current['followup_state'] == 'pending'
            await wait_for_status(service, target.id, current['message_id'])
        else:
            assert current['automatic_takeovers'] == 4
            assert current['followup_state'] == 'needs_user'
    assert len(calls) == 5
    # User-directed continuation starts a fresh automatic takeover budget.
    manual = await service.delegate(target.id, '继续核对构建', item['origin_session_id'],
                                    'manual-after-takeovers', item['id'])
    assert manual['automatic_takeovers'] == 0
    await wait_for_status(service, target.id, manual['message_id'])


def test_takeover_prompt_prefers_authorized_simple_confirmations_before_escalation():
    from services.digital_person_assessment import delegation_instruction
    prompt = delegation_instruction()
    assert 'automatic_takeovers > 3' in prompt
    assert 'simple confirmations' in prompt
    assert 'existing user authorization' in prompt
    assert 'new authorization' in prompt
    assert 'dangerous deletion' in prompt and 'irreversible' in prompt
    assert 'inspect question.tool_call and its exact arguments' in prompt
    assert 'Never grant persistent permissions' in prompt


@pytest.mark.parametrize('through_check', [False, True])
@pytest.mark.parametrize('option,question_id,turn,approved', [
    ('once','permission','worker-turn',True),
    ('always','permission','worker-turn',False),
    ('once','stale','worker-turn',False),
    ('once','permission','another-turn',False),
])
async def test_reflection_approves_only_current_one_time_permission_for_its_worker(runtime, monkeypatch, option, question_id, turn, approved, through_check):
    from services.intervention import intervention_manager
    from services.digital_person import get_profile
    service, home, _, _, _ = await seed(runtime, status='running')
    await service.mutate(lambda state:state['delegations'][0].update(followup_state='pending',turn_id='worker-turn'))
    item, = (await service.state())['delegations']
    service.delegation_management.track(item)
    request = {'interaction_id':'permission','method':'session/request_permission',
               'tool_call':{'title':'Run tests','raw_input':{'command':'pytest tests/test_export.py'}},
               'options':[{'option_id':'once','kind':'allow_once'},{'option_id':'always','kind':'allow_always'}]}
    waiting = asyncio.create_task(intervention_manager.request_response('permission',turn,'assistant',request))
    await asyncio.sleep(0)
    try:
        service.delegation_management.interaction(home.id,'result','interaction_request',request)
        item, = await service.delegation_management.read([item])
        context = {}
        await service.delegation_management.attach(context,[item])
        assert context['delegations'][0]['question']['tool_call'] == request['tool_call']
        assert context['delegations'][0]['question']['options'] == request['options']
        actions = [{'id':'work','action':'approve','question_id':question_id,'option_id':option}]
        if through_check:
            async def decide(context):
                await context['_load']()
                return {'decision':'silent','summary':'','source_ids':[], 'delegation_actions':actions}
            monkeypatch.setattr(service, '_decide', decide)
            run = await service.check()
            assert run['status'] == 'silent', run
        else:
            await service.delegation_management.apply(actions,[item],get_profile())
        await asyncio.sleep(0)
        assert waiting.done() is approved
        if approved:
            assert await waiting == {'outcome':{'outcome':'selected','option_id':'once'}}
        state = await service.state()
        assert state['delegations'][0]['followup_state'] == 'pending'
        assert not any(run.get('trigger') == 'delegation' for run in state['runs'])
    finally:
        intervention_manager.cancel('permission')
        await waiting
