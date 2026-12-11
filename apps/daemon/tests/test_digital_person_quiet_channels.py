from types import SimpleNamespace
import pytest
from models.fields import utc_now
from models.chat_session import ChatMessage
from tests.test_chat_session import chat_module
from tests.test_digital_person_runtime import runtime, seed_pending
from tests.test_digital_person import setup


@pytest.mark.parametrize('enabled,inside', [(False,False),(False,True),(True,False),(True,True)])
async def test_quiet_switch_only_suppresses_channel_targets(runtime,monkeypatch,enabled,inside):
    current,project,store=runtime
    hour=utc_now().astimezone().hour
    start=hour if inside else (hour+1)%24
    store.set('digital_person',{'enabled':True,'quiet_enabled':enabled,'quiet_start':start,'quiet_end':(start+1)%24})
    main=(await current.main_session())['id']
    source=await current.projects.run_db(project.id,lambda _:current.chats.create_session(project.id)['id'])
    async def routes():return {'sessions':{'b:single:source':source},'session_sources':{source:{'bot_id':'b'}}}
    current.bots=SimpleNamespace(_load=routes)
    bindings=[{'id':'origin','bot_id':'b','conversation_type':'single','conversation_id':'source','notify':True},
              {'id':'main-alias','bot_id':'b','conversation_type':'single','conversation_id':'main','notify':True,'use_main_session':True}]
    monkeypatch.setattr('services.digital_person_channels.get_bindings',lambda:bindings)
    sent=[]
    async def send(bots,binding,text):sent.append(binding['id']);return {}
    monkeypatch.setattr('services.digital_person_channels.send_binding',send)
    await current.mutate(lambda state:state['runs'].append({'id':'quiet','trigger':'interval','origin_session_id':source,'sources':{}}))
    receipts=await current._notify('真实思考结果',[],'quiet')
    assert not any(r.get('session_id')==main for r in receipts)
    suppressed=enabled and inside
    assert sorted(sent)==([] if suppressed else ['origin'])
    assert not any(r['status']=='failed' or r.get('error') for r in receipts)
    assert any(r['status']=='suppressed' for r in receipts) is suppressed
    def messages(_):return {sid:ChatMessage.select().where(ChatMessage.session==sid).count() for sid in (main,source)}
    counts=await current.projects.run_db(project.id,messages)
    assert counts[main]==0
    assert counts[source]==(0 if suppressed else 1)


@pytest.mark.parametrize('decision', ['silent','notify','failed'])
async def test_silent_reflection_keeps_processing_counts_out_of_main(runtime,monkeypatch,decision):
    current,project,store=runtime
    hour=utc_now().astimezone().hour
    store.set('digital_person',{'enabled':True,'quiet_enabled':True,'quiet_start':hour,'quiet_end':(hour+1)%24})
    await seed_pending(current)
    main=(await current.main_session())['id']
    monkeypatch.setattr('services.digital_person_channels.get_bindings',lambda:[])
    async def decide(context):
        await context['_load']()
        if decision=='failed':raise ValueError('timeout')
        return {'decision':decision,'summary':'真实通知正文' if decision=='notify' else '', 'source_ids':['pending-reflection'] if decision=='notify' else []}
    monkeypatch.setattr(current,'_decide',decide)
    run=await current.check(manual=False)
    def read(_):return [m.content for m in ChatMessage.select().where(ChatMessage.session==main,ChatMessage.role=='assistant',ChatMessage.context_json.is_null(False))]
    messages=await current.projects.run_db(project.id,read)
    assert len(messages)==(1 if decision=='notify' else 0)
    if messages:
        assert ('真实通知正文' if decision=='notify' else '超时') in messages[0]
    if decision=='silent':
        assert run['processing']['messages'] > 0
        assert 'main_notification' not in run
    assert run['status']!= 'deferred'
    assert (await current.activity_records())['runs'][0]['has_details'] is (decision!='silent')
    assert 'main_notification' not in run
    assert not any(r['status']=='failed' for r in run['deliveries'])


def test_missing_quiet_switch_defaults_off_and_save_reload_preserves_explicit_choice(setup):
    _,service=setup
    service.config_store.set('digital_person',{'quiet_start':22,'quiet_end':8})
    assert service.get_profile().quiet_enabled is False
    saved=service.save_profile(service.get_profile().model_copy(update={'quiet_enabled':True}))
    assert saved.quiet_enabled is True
    service.config_store._cache=None
    assert service.get_profile().quiet_enabled is True
    old_client=service.DigitalPersonProfile(quiet_start=21,quiet_end=7)
    assert service.save_profile(old_client).quiet_enabled is True
    saved=service.save_profile(service.DigitalPersonProfile(quiet_enabled=False,quiet_start=21,quiet_end=7))
    service.config_store._cache=None
    assert service.get_profile().quiet_enabled is False
    assert (saved.quiet_start,saved.quiet_end)==(21,7)


async def test_quiet_switch_roundtrips_through_api_and_old_client_preserves_enabled_state(setup):
    from httpx import ASGITransport, AsyncClient
    app,service=setup
    async with AsyncClient(transport=ASGITransport(app),base_url='http://test') as client:
        original=(await client.get('/api/digital-person')).json()
        assert original['quiet_enabled'] is False
        for enabled in (True,False):
            payload={**original,'quiet_enabled':enabled,'quiet_start':23,'quiet_end':6}
            assert (await client.put('/api/digital-person',json=payload)).status_code==200
            service.config_store._cache=None
            saved=(await client.get('/api/digital-person')).json()
            assert (saved['quiet_enabled'],saved['quiet_start'],saved['quiet_end'])==(enabled,23,6)
            if enabled:
                payload.pop('quiet_enabled')
                assert (await client.put('/api/digital-person',json=payload)).json()['quiet_enabled'] is True


def test_receipt_status_never_treats_suppression_or_missing_targets_as_failure():
    from services.digital_person_notifications import delivery_status, notification_projection
    suppressed={'kind':'channel','status':'suppressed','reason':'quiet_hours'}
    assert delivery_status([suppressed])=='silent'
    assert delivery_status([])=='silent'
    assert delivery_status([{'status':'delivered'},suppressed])=='notified'
    assert delivery_status([{'status':'failed','error':'timeout'},suppressed])=='delivery_failed'
    assert notification_projection({'deliveries':[suppressed]})=={'state':'suppressed','reason':'quiet_hours'}


async def test_real_channel_failure_keeps_successful_main_receipt_and_is_not_suppression(runtime,monkeypatch):
    current,_,store=runtime
    store.set('digital_person',{'enabled':True,'quiet_enabled':False,'quiet_start':0,'quiet_end':23})
    main=(await current.main_session())['id']
    await current.mutate(lambda state:state['runs'].append({'id':'actual-failure','trigger':'interval','origin_session_id':main,'sources':{}}))
    monkeypatch.setattr('services.digital_person_channels.get_bindings',lambda:[{'id':'channel','bot_id':'b','conversation_type':'single','conversation_id':'owner','notify':True,'use_main_session':True}])
    async def fail(*args):raise RuntimeError('transport timeout')
    monkeypatch.setattr('services.digital_person_channels.send_binding',fail)
    receipts=await current._notify('实际结果',[],'actual-failure')
    assert len(receipts)==2
    assert next(r for r in receipts if r['kind']=='local')['status']=='delivered'
    error=next(r for r in receipts if r['kind']=='channel')
    assert error['status']=='failed' and error['error']=='transport timeout'


@pytest.mark.parametrize('decision', ['silent', 'failed'])
async def test_round_status_never_creates_a_main_delivery_or_transport_error(runtime,monkeypatch,decision):
    current,_,_=runtime
    await seed_pending(current)
    async def decide(context):
        await context['_load']()
        if decision == 'failed':
            raise ValueError('assessment failed')
        return {'decision':'silent','summary':'','source_ids':[]}
    async def fail(*args,**kwargs):raise RuntimeError('transport timeout')
    monkeypatch.setattr(current,'_decide',decide)
    monkeypatch.setattr(current,'_deliver_local',fail)
    run=await current.check()
    assert 'main_notification' not in run
    records=await current.activity_records()
    assert records['runs'][0]['outcome']['failed']==0
    assert records['runs'][0]['has_details'] is (decision == 'failed')
