import asyncio
import threading

import pytest

from tests.test_digital_person_runtime import runtime, chat_module


@pytest.mark.parametrize('explicit', [False, 'id', 'title'])
async def test_engine_cannot_route_new_work_to_history_session_without_user_reference(runtime, monkeypatch, tmp_path, explicit):
    from models.chat_session import ChatMessage
    from models.fields import utc_now
    from services.conversation_context import conversation_context
    current, home, _ = runtime
    project = await asyncio.to_thread(current.projects.init_project, tmp_path / 'routing')
    origin = (await current.main_session())['id']
    target = await current.projects.run_db(project.id, lambda _: current.chats.create_session(project.id, title='决策模型评测')['id'])
    await current.projects.run_db(home.id, lambda _: ChatMessage.create(id='routing-user', session=origin,
        role='user', content=(f'到会话 {target} 核查通知失败' if explicit == 'id' else
                              '到“决策模型评测”会话核查通知失败' if explicit == 'title' else '核查微信通知失败原因展示'), created_at=utc_now()))
    async def invoke(*args, **kwargs):
        return '已核查', [], 'worker'
    monkeypatch.setattr(current.chats, '_invoke', invoke)
    with conversation_context(home.id, origin, message_id='routing-user', sender_id='owner'):
        if explicit:
            result = await current.delegate(project.id, '核查通知失败', origin, 'explicit-target', target_session_id=target)
            await current.chats.await_turn(result['turn_id'], timeout=2)
            assert result['session_id'] == target
        else:
            with pytest.raises(ValueError, match='explicitly'):
                await current.delegate(project.id, '核查通知失败', origin, 'wrong-target', target_session_id=target)
            assert not await current.projects.run_db(project.id, lambda _: ChatMessage.select().where(ChatMessage.session == target).exists())
            assert (await current.state())['delegations'] == []
            result = await current.delegate(project.id, '核查通知失败', origin, 'new-work')
            await current.chats.await_turn(result['turn_id'], timeout=2)
            assert result['session_id'] != target


async def test_slow_target_validation_keeps_health_endpoint_responsive(runtime, monkeypatch, tmp_path):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from models.chat_session import ChatMessage, ChatSession
    from models.fields import utc_now
    from services.conversation_context import conversation_context
    current, home, _ = runtime
    project = await asyncio.to_thread(current.projects.init_project, tmp_path / 'routing-slow')
    origin = (await current.main_session())['id']
    target = await current.projects.run_db(project.id, lambda _: current.chats.create_session(project.id, title='无关会话')['id'])
    await current.projects.run_db(home.id, lambda _: ChatMessage.create(id='source', session=origin, role='user',
        content='核查通知失败', created_at=utc_now()))
    entered, release = threading.Event(), threading.Event()
    original = ChatSession.get_or_none
    def slow(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return original(*args, **kwargs)
    monkeypatch.setattr(ChatSession, 'get_or_none', slow)
    app = FastAPI()
    @app.get('/health')
    async def health():
        return {'ok':True}
    with conversation_context(home.id, origin, message_id='source', sender_id='owner'):
        pending = asyncio.create_task(current.delegate(project.id, '核查通知失败', origin, 'slow', target_session_id=target))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            async with AsyncClient(transport=ASGITransport(app), base_url='http://test') as client:
                assert (await asyncio.wait_for(client.get('/health'), .3)).status_code == 200
        finally:
            release.set()
            with pytest.raises(ValueError, match='explicitly'):
                await pending

