import asyncio
from datetime import datetime,timezone
import pytest
from tests.test_digital_calendar import calendar_store
from tests.test_digital_person_runtime import runtime
from tests.test_chat_session import chat_module


def register(app):
    return app.register({'device_id':'phone','key':'k'*40,'name':'Phone','platform':'android','permission':'granted',
                         'calendars':[{'id':'cal','name':'Personal'}]})['targets'][0]


def test_native_batch_deletion_waits_for_verified_system_receipt(calendar_store):
    from services.native_calendar import CalendarApplication
    app=CalendarApplication('owner')
    target=register(app)
    draft={'action':'create','target_id':target['id'],'request_id':'create-30','content':'**运动**',
           'schedule':{'start_date':'2030-01-01','end_date':'2030-01-30','time':'08:00','timezone_name':'Asia/Shanghai'}}
    op=app.submit(draft)
    assert len(op['items'])==30
    assert app.submit(draft)['id']==op['id']
    claimed=app.claim(op['id'],'phone','k'*40)
    for item in claimed['items']:
        app.receipt(op['id'],'phone','k'*40,claimed['token'],{'item_id':item['id'],'status':'succeeded','verification':'present','system_id':item['id'],'event':item['draft']})
    rows=calendar_store.list_events(since=datetime(2030,1,1,tzinfo=timezone.utc),before=datetime(2030,2,1,tzinfo=timezone.utc))['items']
    assert len(rows)==30
    with pytest.raises(ValueError):
        app.submit({'action':'delete','target_id':'internal','event_id':rows[0]['id'],'revision':rows[0]['revision'],'request_id':'wrong-destination'})
    delete=app.submit({'action':'delete','target_id':target['id'],'request_id':'delete-days','plan_id':op['plan_id'],'dates':['2030-01-05','2030-01-12']})
    assert len(delete['items'])==2
    failed=app.claim(delete['id'],'phone','k'*40)
    app.receipt(delete['id'],'phone','k'*40,failed['token'],{'item_id':failed['items'][0]['id'],'status':'failed','error_code':'provider_error'})
    assert len(calendar_store.list_events(since=datetime(2030,1,1,tzinfo=timezone.utc),before=datetime(2030,2,1,tzinfo=timezone.utc))['items'])==30
    item=failed['items'][1]
    app.receipt(delete['id'],'phone','k'*40,failed['token'],{'item_id':item['id'],'status':'succeeded','verification':'absent','system_id':item['system_id']})
    assert len(calendar_store.list_events(since=datetime(2030,1,1,tzinfo=timezone.utc),before=datetime(2030,2,1,tzinfo=timezone.utc))['items'])==29
    assert app.operation(delete['id'])['status']=='partial'


def test_native_credentials_ownership_and_unverified_results_are_rejected(calendar_store):
    from services.native_calendar import CalendarApplication
    app=CalendarApplication('owner');target=register(app)
    op=app.submit({'action':'create','target_id':target['id'],'request_id':'x','content':'运动','starts_at':'2030-01-01T08:00:00+08:00'})
    with pytest.raises(PermissionError):app.claim(op['id'],'phone','wrong')
    with pytest.raises(KeyError):CalendarApplication('other').operation(op['id'])
    claim=app.claim(op['id'],'phone','k'*40)
    with pytest.raises(ValueError):app.receipt(op['id'],'phone','k'*40,claim['token'],{'item_id':claim['items'][0]['id'],'status':'succeeded'})
    assert calendar_store.list_events()['items']==[]


async def test_native_api_cli_and_directed_websocket_complete_real_receipts(runtime,monkeypatch):
    import main
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api import digital_person,native_calendar
    from services.native_calendar import CalendarApplication
    from services.tool_registry import WorkstepClient
    from cli import build_parser,dispatch
    import httpx
    rt,project,_=runtime
    monkeypatch.setattr(main,'digital_person_runtime',rt)
    monkeypatch.setattr(main,'project_manager',rt.projects)
    source=(await rt.main_session())['id']
    app=FastAPI();app.include_router(digital_person.router);app.websocket('/ws')(native_calendar.device_socket)
    app.dependency_overrides[digital_person.authorize]=lambda:None
    application=CalendarApplication('test-owner')
    monkeypatch.setattr(native_calendar,'application',lambda:application)
    monkeypatch.setattr('api.desktop_security.desktop_websocket_allowed',lambda _:asyncio.sleep(0,result=True))
    monkeypatch.setattr('api.remote_access_guard.websocket_access_allowed',lambda *_:True)
    transport=WorkstepClient(transport=httpx.ASGITransport(app=app))
    async def cli(*args):return await dispatch(build_parser().parse_args(['digital-hub','calendar',*args,'--json']),transport)
    with TestClient(app) as client:
        device=client.post('/api/digital-person/calendar/devices',json={'device_id':'phone','key':'k'*40,'name':'Phone','platform':'android','permission':'granted','calendars':[{'id':'cal','name':'Calendar'}]}).json()
        target=device['targets'][0]['id']
        with client.websocket_connect('/ws?calendar_device=1') as ws:
            ws.send_json({'device_id':'phone','key':'k'*40,'owner':'test-owner'})
            assert ws.receive_json()['type']=='ready'
            operation=await cli('create-batch','--target',target,'--start-date','2030-01-01','--end-date','2030-01-30','--time','08:00','--timezone','Asia/Shanghai','--content','运动','--request-id','api-batch','--project',project.id,'--session',source)
            assert operation['status']=='queued'
            assert ws.receive_json()=={'type':'operation_available','operation_id':operation['id']}
            endpoint='/api/digital-person/calendar/devices/phone/operations/'+operation['id']
            assert client.post(endpoint+'/claim',headers={'X-Calendar-Key':'wrong'}).status_code==403
            claimed=client.post(endpoint+'/claim',headers={'X-Calendar-Key':'k'*40}).json()
            for item in claimed['items']:
                response=client.post(endpoint+'/receipts',headers={'X-Calendar-Key':'k'*40},json={'token':claimed['token'],'receipt':{'item_id':item['id'],'status':'succeeded','verification':'present','system_id':item['id'],'system_revision':'native-version'}})
                assert response.status_code==200,response.text
            assert (await cli('operation','get','--id',operation['id']))['status']=='succeeded'
            from models.chat_session import ChatMessage
            assert await rt.projects.run_db(project.id,lambda _:ChatMessage.select().where(ChatMessage.content.contains('日程操作结果')).count())==1
            from services import digital_calendar
            assert digital_calendar.due(datetime(2030,2,1,tzinfo=timezone.utc))==[]
            deleted=await cli('delete-occurrences','--target',target,'--plan',operation['plan_id'],'--dates','2030-01-05,2030-01-12','--request-id','delete-api')
            assert len(deleted['items'])==2
        # Offline operations wait for explicit continuation instead of silently executing later.
        offline=await cli('create','--target',target,'--content','离线测试','--at','2030-01-01T08:00:00+08:00')
        assert offline['status']=='needs_device'


async def test_native_slow_storage_does_not_block_api(runtime,monkeypatch):
    import time
    import threading
    import httpx
    from fastapi import FastAPI
    from api import digital_person,native_calendar
    from services.native_calendar import CalendarApplication
    current,_,_=runtime
    monkeypatch.setattr(digital_person,'runtime',lambda:current)
    original=CalendarApplication.targets
    active=0;maximum=0;lock=threading.Lock()
    def slow(self):
        nonlocal active,maximum
        with lock:active+=1;maximum=max(maximum,active)
        try:time.sleep(.2);return original(self)
        finally:
            with lock:active-=1
    monkeypatch.setattr(CalendarApplication,'targets',slow)
    app=FastAPI();app.include_router(digital_person.router);app.dependency_overrides[digital_person.authorize]=lambda:None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
        tasks=[asyncio.create_task(client.get('/api/digital-person/calendar/targets')) for _ in range(8)]
        await asyncio.sleep(.02)
        assert (await asyncio.wait_for(client.get('/api/digital-person/identity'),.1)).status_code==200
        assert not all(task.done() for task in tasks)
        assert all(response.status_code==200 for response in await asyncio.gather(*tasks))
        assert maximum==2


async def test_native_host_endpoints_reject_project_identity(runtime,monkeypatch):
    from fastapi import FastAPI
    from api.digital_person import router
    from services.remote_access import ActorSnapshot,actor_context
    import httpx
    app=FastAPI();app.include_router(router)
    with actor_context(ActorSnapshot('user','User','device','Phone','remote',project_id='project',access_level='edit')):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            assert (await client.get('/api/digital-person/calendar/targets')).status_code==403
            assert (await client.post('/api/digital-person/calendar/devices',json={})).status_code==403
            assert (await client.post('/api/digital-person/calendar/operations',json={})).status_code==403
            assert (await client.post('/api/digital-person/calendar/operations/x/remove-mirrors',json={'confirm_mirror_only':True})).status_code==403


async def test_native_cancelled_request_keeps_io_slot_until_worker_stops():
    import threading
    from api.native_calendar import run
    active=0;maximum=0;lock=threading.Lock();release=threading.Event()
    def blocked():
        nonlocal active,maximum
        with lock:active+=1;maximum=max(maximum,active)
        try:release.wait(1)
        finally:
            with lock:active-=1
    tasks=[asyncio.create_task(run(blocked)) for _ in range(2)]
    try:
        async def entered():
            while active<2:await asyncio.sleep(.005)
        await asyncio.wait_for(entered(),.5)
        tasks[0].cancel()
        tasks.append(asyncio.create_task(run(blocked)))
        await asyncio.sleep(.03)
        assert maximum==2
    finally:
        release.set();await asyncio.gather(*tasks,return_exceptions=True)


def test_native_duration_reaches_device_and_verified_mirror(calendar_store):
    from services.native_calendar import CalendarApplication
    app=CalendarApplication('owner');target=register(app)
    op=app.submit({'action':'create','target_id':target['id'],'request_id':'duration-create','content':'跨日',
                   'starts_at':'2030-01-01T23:45:00+08:00','duration_minutes':95})
    def complete(op):
        claimed=app.claim(op['id'],'phone','k'*40);item=claimed['items'][0]
        app.receipt(op['id'],'phone','k'*40,claimed['token'],{'item_id':item['id'],'status':'succeeded',
                    'verification':'present','system_id':item.get('system_id','native-id')})
        return calendar_store.get(item['event_id'])
    assert op['items'][0]['duration_minutes']==95
    event=complete(op)
    assert event['duration_minutes']==95
    changed=app.submit({'action':'update','target_id':target['id'],'request_id':'duration-update',
                       'event_id':event['id'],'revision':event['revision'],
                       'draft':{'content':'修改结束','starts_at':event['starts_at'],'duration_minutes':125},'duration_minutes':125})
    assert changed['items'][0]['duration_minutes']==125
    event=complete(changed)
    assert event['duration_minutes']==125
    # Old clients omit the nested duration; the explicit operation duration still wins.
    changed=app.submit({'action':'update','target_id':target['id'],'request_id':'duration-legacy',
                       'event_id':event['id'],'revision':event['revision'],
                       'draft':{'content':'旧客户端','starts_at':event['starts_at']},'duration_minutes':180})
    assert complete(changed)['duration_minutes']==180

@pytest.mark.parametrize("mode", ["offline", "failed", "partial", "executing", "cancelled"])
def test_force_remove_only_mirrors_never_claims_device_deletion(calendar_store, mode):
    from services.native_calendar import CalendarApplication
    app=CalendarApplication("owner");target=register(app)
    create=app.submit({"action":"create","target_id":target["id"],"request_id":"force-create","content":"运动",
        "schedule":{"start_date":"2030-01-01","end_date":"2030-01-02","time":"08:00","timezone_name":"Asia/Shanghai"}})
    claim=app.claim(create["id"],"phone","k"*40)
    for item in claim["items"]:
        app.receipt(create["id"],"phone","k"*40,claim["token"],{"item_id":item["id"],"status":"succeeded","verification":"present","system_id":item["id"]})
    delete=app.submit({"action":"delete","target_id":target["id"],"request_id":"force-delete","plan_id":create["plan_id"]})
    duplicate=app.submit({"action":"delete","target_id":target["id"],"request_id":"duplicate-delete","plan_id":create["plan_id"]})
    if mode=="offline":app.wait_device(delete["id"])
    claimed=app.claim(delete["id"],"phone","k"*40)
    if mode in ("failed","partial"):
        for index,item in enumerate(claimed["items"]):
            ok=mode=="partial" and index==0
            app.receipt(delete["id"],"phone","k"*40,claimed["token"],{"item_id":item["id"],"status":"succeeded" if ok else "failed","verification":"absent","system_id":item["system_id"]})
    if mode=="cancelled":app.cancel(delete["id"])
    with pytest.raises(KeyError):CalendarApplication("other").remove_mirrors(delete["id"])
    with pytest.raises(ValueError):app.remove_mirrors(create["id"])
    result=app.remove_mirrors(delete["id"])
    assert result["status"]=="mirror_removed"
    assert sum(item["status"]=="succeeded" for item in result["items"])==(1 if mode=="partial" else 0)
    assert calendar_store.list_events(since=datetime(2030,1,1,tzinfo=timezone.utc),before=datetime(2030,2,1,tzinfo=timezone.utc))["items"]==[]
    assert app.pending("phone","k"*40)==[]
    assert all(item["status"]=="cancelled" for item in app.operation(duplicate["id"])["items"] if item["event_id"]==claimed["items"][-1]["event_id"])
    assert app.remove_mirrors(delete["id"])["status"]=="mirror_removed"
    with pytest.raises(ValueError):app.resume(delete["id"])
    late=claimed["items"][-1]
    if mode!="offline":
        result=app.receipt(delete["id"],"phone","k"*40,claimed["token"],{"item_id":late["id"],"status":"succeeded","verification":"absent","system_id":late["system_id"]})
        assert result["status"]=="mirror_removed"


async def test_remove_mirrors_api_confirmation_and_slow_io(runtime,monkeypatch):
    import httpx
    import threading
    from fastapi import FastAPI
    from api import digital_person,native_calendar
    from services.native_calendar import CalendarApplication
    current,_,_=runtime
    application=CalendarApplication('owner');target=register(application)
    create=application.submit({'action':'create','target_id':target['id'],'request_id':'api-create','content':'运动','starts_at':'2030-01-01T08:00:00+08:00'})
    claim=application.claim(create['id'],'phone','k'*40);item=claim['items'][0]
    application.receipt(create['id'],'phone','k'*40,claim['token'],{'item_id':item['id'],'status':'succeeded','verification':'present','system_id':item['id']})
    delete=application.submit({'action':'delete','target_id':target['id'],'request_id':'api-delete','plan_id':create['plan_id']})
    application.wait_device(delete['id'])
    monkeypatch.setattr(native_calendar,'application',lambda:application)
    monkeypatch.setattr(digital_person,'runtime',lambda:current)
    entered=threading.Event();release=threading.Event()
    original=application.remove_mirrors
    def slow(operation_id):
        entered.set();release.wait(2)
        return original(operation_id)
    monkeypatch.setattr(application,'remove_mirrors',slow)
    app=FastAPI();app.include_router(digital_person.router)
    app.dependency_overrides[digital_person.authorize]=lambda:None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
        endpoint='/api/digital-person/calendar/operations/'+delete['id']+'/remove-mirrors'
        assert (await client.post(endpoint,json={})).status_code==422
        assert application.operation(delete['id'])['status']=='needs_device'
        assert (await client.post(endpoint.removesuffix('/remove-mirrors')+'/resume',json={})).json()['status']=='needs_device'
        task=asyncio.create_task(client.post(endpoint,json={'confirm_mirror_only':True}))
        try:
            while not entered.is_set():await asyncio.sleep(.005)
            assert (await asyncio.wait_for(client.get('/api/digital-person/identity'),.1)).status_code==200
            assert not task.done()
        finally:release.set()
        result=await task
        assert result.status_code==200,result.text
        assert result.json()['status']=='mirror_removed'


@pytest.fixture
def concurrent_calendar(calendar_store,monkeypatch):
    """Independent SQLite connections model separate processes' unrelated RLocks."""
    import sqlite3
    from contextlib import contextmanager
    from services.native_calendar import CalendarApplication
    from services.digital_person_memory_index import database_path
    app=CalendarApplication('owner');target=register(app)
    create=app.submit({'action':'create','target_id':target['id'],'request_id':'race-create','content':'运动',
        'schedule':{'start_date':'2030-01-01','end_date':'2030-01-02','time':'08:00','timezone_name':'Asia/Shanghai'}})
    claimed=app.claim(create['id'],'phone','k'*40)
    for item in claimed['items']:
        app.receipt(create['id'],'phone','k'*40,claimed['token'],{'item_id':item['id'],'status':'succeeded','verification':'present','system_id':item['id']})
    delete=app.submit({'action':'delete','target_id':target['id'],'request_id':'race-delete','plan_id':create['plan_id']})
    claimed=app.claim(delete['id'],'phone','k'*40)
    path=database_path()
    @contextmanager
    def connect():
        db=sqlite3.connect(path,timeout=3)
        db.row_factory=sqlite3.Row
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:db.close()
    cleaner=CalendarApplication('owner')
    monkeypatch.setattr(app,'connect',connect)
    monkeypatch.setattr(cleaner,'connect',connect)
    return app,cleaner,claimed


@pytest.mark.parametrize('action',['failed_receipt','successful_receipt','claim'])
def test_calendar_read_before_cleanup_cannot_write_stale_state(concurrent_calendar,monkeypatch,action):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    app,cleaner,claimed=concurrent_calendar
    read=threading.Event();release=threading.Event();cleanup_started=threading.Event()
    original=app._operation
    def paused(db,operation_id):
        result=original(db,operation_id)
        read.set()
        assert release.wait(2)
        return result
    monkeypatch.setattr(app,'_operation',paused)
    item=claimed['items'][0]
    def update():
        if action=='claim':return app.claim(claimed['id'],'phone','k'*40)
        return app.receipt(claimed['id'],'phone','k'*40,claimed['token'],{
            'item_id':item['id'],'status':'succeeded' if action=='successful_receipt' else 'failed',
            'verification':'absent','system_id':item['system_id']})
    def cleanup():
        cleanup_started.set()
        return cleaner.remove_mirrors(claimed['id'])
    with ThreadPoolExecutor(max_workers=2) as workers:
        updating=workers.submit(update)
        try:
            assert read.wait(2)
            removing=workers.submit(cleanup)
            assert cleanup_started.wait(2)
            # Cleanup must wait for the transaction that read the old operation.
            assert not removing.done()
            with pytest.raises(TimeoutError):removing.result(timeout=.1)
        finally:release.set()
        updating.result(timeout=3)
        result=removing.result(timeout=3)
    assert result['status']=='mirror_removed'
    assert result['cancel_requested'] is True
    assert sum(row['status']=='succeeded' for row in result['items'])==(1 if action=='successful_receipt' else 0)
    assert cleaner.operation(claimed['id'])==result
    with cleaner.connect() as db:
        from services.digital_calendar import _read
        remaining=_read(db,claimed['items'][1]['event_id'],deleted=True)
    assert remaining['deleted_at'] and remaining['system_deletion_unconfirmed'] is True


@pytest.mark.parametrize('action',['failed_receipt','successful_receipt','claim','cancel','resume','wait_device','disconnected'])
def test_calendar_cleanup_commit_is_preserved_by_waiting_writers(concurrent_calendar,monkeypatch,action):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    app,cleaner,claimed=concurrent_calendar
    read=threading.Event();release=threading.Event();writer_started=threading.Event()
    original=cleaner._operation
    def paused(db,operation_id):
        result=original(db,operation_id)
        read.set()
        assert release.wait(2)
        return result
    monkeypatch.setattr(cleaner,'_operation',paused)
    def update():
        writer_started.set()
        if action=='claim':return app.claim(claimed['id'],'phone','k'*40)
        if action in ('cancel','resume','wait_device'):return getattr(app,action)(claimed['id'])
        if action=='disconnected':return app.disconnected('phone')
        item=claimed['items'][0]
        return app.receipt(claimed['id'],'phone','k'*40,claimed['token'],{
            'item_id':item['id'],'status':'succeeded' if action=='successful_receipt' else 'failed',
            'verification':'absent','system_id':item['system_id']})
    with ThreadPoolExecutor(max_workers=2) as workers:
        removing=workers.submit(cleaner.remove_mirrors,claimed['id'])
        try:
            assert read.wait(2)
            updating=workers.submit(update)
            assert writer_started.wait(2)
            with pytest.raises(TimeoutError):updating.result(timeout=.1)
        finally:release.set()
        result=removing.result(timeout=3)
        if action=='resume':
            with pytest.raises(ValueError,match='Cancelled operations'):updating.result(timeout=3)
        else:updating.result(timeout=3)
    persisted=app.operation(claimed['id'])
    assert persisted['status']=='mirror_removed'
    assert persisted['mirrors_removed_at']==result['mirrors_removed_at']
    assert persisted['cancel_requested'] is True
    assert all(row['status']=='mirror_removed' for row in persisted['items'])
    with app.connect() as db:
        from services.digital_calendar import _read
        for item in claimed['items']:
            event=_read(db,item['event_id'],deleted=True)
            assert event['deleted_at'] and event['system_deletion_unconfirmed'] is True


@pytest.mark.parametrize('endpoint',['claim','receipts','remove-mirrors'])
async def test_calendar_transaction_lock_wait_keeps_api_responsive(runtime,concurrent_calendar,monkeypatch,endpoint):
    import threading
    import httpx
    from fastapi import FastAPI
    from api import digital_person,native_calendar
    current,_,_=runtime
    application,cleaner,claimed=concurrent_calendar
    locked=threading.Event();release=threading.Event();attempted=threading.Event()
    def hold():
        with cleaner.write():
            locked.set()
            assert release.wait(3)
    schema=application.schema
    def traced_schema(db):
        schema(db)
        db.set_trace_callback(lambda sql:attempted.set() if sql=='BEGIN IMMEDIATE' else None)
    monkeypatch.setattr(application,'schema',traced_schema)
    monkeypatch.setattr(native_calendar,'application',lambda:application)
    monkeypatch.setattr(digital_person,'runtime',lambda:current)
    app=FastAPI();app.include_router(digital_person.router)
    app.dependency_overrides[digital_person.authorize]=lambda:None
    holding=asyncio.create_task(asyncio.to_thread(hold))
    request=None
    try:
        assert await asyncio.to_thread(locked.wait,2)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            base='/api/digital-person/calendar/'
            item=claimed['items'][0]
            path=(base+'operations/'+claimed['id']+'/remove-mirrors' if endpoint=='remove-mirrors'
                  else base+'devices/phone/operations/'+claimed['id']+'/'+endpoint)
            body={'confirm_mirror_only':True} if endpoint=='remove-mirrors' else {
                'token':claimed['token'],'receipt':{'item_id':item['id'],'status':'failed'}}
            request=asyncio.create_task(client.post(path,json=body,headers={'X-Calendar-Key':'k'*40}))
            assert await asyncio.to_thread(attempted.wait,2)
            assert not request.done()
            assert (await asyncio.wait_for(client.get('/api/digital-person/identity'),.1)).status_code==200
            release.set()
            result=await request
            assert result.status_code==200,result.text
    finally:
        release.set()
        await holding
        if request:await asyncio.gather(request,return_exceptions=True)
