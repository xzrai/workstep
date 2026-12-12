"""Bot credentials, task group routing, and event-loop isolation."""

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

import main
from agent_assistants.channel_chat import ChannelChatModule
from models.chat_session import ChatMessage, ChatSession
from models.task import Task
from services.channels.bots import BotManager, IncomingMessage
from services.channels.responder import ChatSessionResponder
from services.project import ProjectManager
from services.remote_access import get_current_actor
from streaming.bus import EventBus


class MemoryStore:
    def __init__(self):
        self.values = {}

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value):
        self.values[key] = value


class FakeAdapter:
    def __init__(self, bot, on_message, on_state):
        self.bot = bot
        self.on_message = on_message
        self.on_state = on_state
        self.sent = []
        self.started = False

    async def start(self):
        self.started = True
        await self.on_state("connected", "")

    async def stop(self):
        self.started = False

    async def send_text(self, message, text):
        self.sent.append((message.conversation_id, text))


@pytest.mark.parametrize('target', ['project', 'task'])
@pytest.mark.parametrize('conversation_type', ['single', 'group'])
@pytest.mark.parametrize('file_link', [False, True])
async def test_wecom_streams_before_turn_completion_without_blocking_health(bots, target, conversation_type, file_link, monkeypatch):
    from unittest.mock import AsyncMock
    from engines.codex.sdk import CodexSDKEngine
    from engines.core.agui import to_agui_events
    from services.channels.wecom import WeComAdapter

    manager, project, _, _, _, _ = bots
    from services.channels.file_links import ChannelFileLinks
    import services.channels.file_links as file_links
    monkeypatch.setattr(file_links, 'base_addresses', lambda: [
        {'kind': 'gateway', 'task_base_url': 'https://gateway.test/workspace/device'},
    ])
    partial = f'部分正文 [报告]({project.path}/report' if file_link else '部分正文'
    final = f'完整正文 [报告]({project.path}/report.md)' if file_link else '完整正文'
    expected = ChannelFileLinks(project, base_url='https://gateway.test/workspace/device')
    bot = await manager.create_bot({
        'platform': 'wecom', 'name': '流式机器人', 'app_id': 'bot', 'secret': 'secret',
        'enabled': True, 'default_target_type': target, 'default_project_id': project.id,
        'default_task_id': 'task-1' if target == 'task' else '',
    })
    progress_sent, finish_turn = asyncio.Event(), asyncio.Event()
    calls = []

    async def reply_stream(frame, stream_id, text, finish):
        calls.append((stream_id, text, finish))
        if text and text != '正在处理…' and not finish:
            progress_sent.set()
            await finish_turn.wait()  # Simulate a slow platform acknowledgement.

    async def reply_stream_with_card(frame, stream_id, text, finish, **kwargs):
        if "template_card" not in kwargs:
            await reply_stream(frame, stream_id, text, finish)

    adapter = WeComAdapter(bot, AsyncMock(), AsyncMock())
    adapter._client = SimpleNamespace(reply_stream=reply_stream, reply_stream_with_card=reply_stream_with_card, send_message=AsyncMock(), disconnect=lambda: None)
    manager._adapters[bot['id']] = adapter

    async def produce():
        scope = {'project_id': project.id, 'messageId': 'answer'}
        scope.update({'task_id': 'task-1', 'channel': 'coordinator'} if target == 'task' else {'session_id': 'session', 'channel': 'session_chat'})
        engine = CodexSDKEngine()
        state = {'emitted_text': False, 'tool_emitted': set()}
        for notification in (
            SimpleNamespace(method='item/started', payload=SimpleNamespace(item=SimpleNamespace(
                root=SimpleNamespace(type='agentMessage', id='sdk-answer', phase='final_answer'),
            ))),
            SimpleNamespace(method='item/agentMessage/delta', payload=SimpleNamespace(
                item_id='sdk-answer', delta=partial,
            )),
        ):
            for event in engine._map_notification(notification, state):
                for translated in to_agui_events(event.to_dict()):
                    await manager._event_bus.publish({**translated, **scope})
        await finish_turn.wait()
        await manager._event_bus.publish({**scope, 'type': 'TEXT_MESSAGE_END', 'status': 'succeeded', 'content': final})

    if target == 'task':
        async def submit(*args, **kwargs):
            asyncio.create_task(produce())
            return SimpleNamespace(assistant_message_id='answer')
        manager._coordinator.submit_message = submit
    else:
        class Module:
            def create_session(self, *args, **kwargs):
                return {'id': 'session'}
            def submit_message(self, *args, **kwargs):
                return SimpleNamespace(turn_id='turn', assistant_message_id='answer')
            def start_queued_turn(self, _turn):
                asyncio.create_task(produce())
        manager._responder = ChatSessionResponder(manager._event_bus, manager._project_manager, Module())

    pending = asyncio.create_task(manager.handle_message(IncomingMessage(
        bot['id'], 'incoming', conversation_type, 'user', 'user', '问题',
        reply_context={'headers': {'req_id': 'req'}},
    )))
    try:
        await asyncio.wait_for(progress_sent.wait(), 1)
        assert not pending.done()
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url='http://test') as client:
            assert (await asyncio.wait_for(client.get('/api/health'), 0.5)).status_code == 200
    finally:
        finish_turn.set()
        await asyncio.wait_for(pending, 2)
    assert [(text, finish) for _, text, finish in calls] == [
        ('' if conversation_type == 'single' else '正在处理…', False),
        (expected.render(partial, streaming=True), False),
        (expected.render(final) + ('\n\n<@user>' if conversation_type == 'group' else ''), True),
    ]
    if file_link:
        assert all(str(project.path) not in text for _, text, _ in calls)
        assert 'gateway.test/workspace/device/file-preview?' in calls[-1][1]
    assert len({stream_id for stream_id, _, _ in calls}) == 1


@pytest.fixture
async def bots(tmp_path, monkeypatch):
    projects = ProjectManager()
    first = projects.init_project(tmp_path / "first")
    second = projects.init_project(tmp_path / "second")
    for project, task_id in ((first, "task-1"), (second, "task-2")):
        await projects.run_db(project.id, lambda _project: Task.create(
            id=task_id, title=task_id, cwd=str(project.path),
            created_at="2026-01-01T00:00:00Z", updated_at="2026-01-01T00:00:00Z",
        ))
    bus = EventBus()
    submissions = []
    project_chats = []

    class Coordinator:
        async def submit_message(self, project_id, task_id, content, key, **kwargs):
            submissions.append((project_id, task_id, content, key))
            message_id = f"reply-{len(submissions)}"
            async def finish():
                await bus.publish({
                    "type": "TEXT_MESSAGE_CONTENT", "project_id": project_id,
                    "task_id": task_id, "channel": "coordinator",
                    "messageId": message_id, "content": f"任务回复：{content}",
                })
                await bus.publish({
                    "type": "TEXT_MESSAGE_END", "project_id": project_id,
                    "task_id": task_id, "channel": "coordinator",
                    "messageId": message_id, "status": "succeeded",
                })
            asyncio.create_task(finish())
            return type("Accepted", (), {"assistant_message_id": message_id})()

    async def respond(project_id, session_id, content, assistant_id, model):
        project_chats.append((project_id, session_id, content))
        return session_id or "session-1", f"项目回复：{content}"

    adapters = {}
    def adapter_factory(bot, on_message, on_state):
        adapter = FakeAdapter(bot, on_message, on_state)
        adapters[bot["id"]] = adapter
        return adapter

    manager = BotManager(
        MemoryStore(), projects, bus, Coordinator(), respond,
        {"wecom": adapter_factory, "dingtalk": adapter_factory},
    )
    monkeypatch.setattr(main, "channel_bot_manager", manager)
    yield manager, first, second, submissions, project_chats, adapters
    await manager.shutdown()
    projects.close_all()


async def test_two_platforms_credentials_are_masked_and_groups_route_to_tasks(bots):
    manager, first, second, submissions, _project_chats, adapters = bots
    wecom = await manager.create_bot({
        "platform": "wecom", "name": "企业微信", "app_id": "wx-bot",
        "secret": "wx-secret", "enabled": True,
        "default_target_type": "project", "default_project_id": first.id,
    })
    dingtalk = await manager.create_bot({
        "platform": "dingtalk", "name": "钉钉", "app_id": "ding-app",
        "secret": "ding-secret", "enabled": True,
        "default_target_type": "project", "default_project_id": second.id,
    })
    assert all("secret" not in item for item in await manager.list_bots())
    assert all(item["has_secret"] for item in await manager.list_bots())
    await manager.bind_group(first.id, "task-1", wecom["id"], "group-a")
    await manager.bind_group(second.id, "task-2", dingtalk["id"], "group-b")

    await adapters[wecom["id"]].on_message(IncomingMessage(
        bot_id=wecom["id"], message_id="msg-1", conversation_type="group",
        conversation_id="group-a", sender_id="u1", text="进度？",
    ))
    await adapters[dingtalk["id"]].on_message(IncomingMessage(
        bot_id=dingtalk["id"], message_id="msg-2", conversation_type="group",
        conversation_id="group-b", sender_id="u2", text="状态？",
    ))
    assert [(item[1], item[2].rsplit("\n\n", 1)[-1]) for item in submissions] == [
        ("task-1", "进度？"), ("task-2", "状态？"),
    ]
    assert adapters[wecom["id"]].sent == [("group-a", f"任务回复：{submissions[0][2]}")]
    assert adapters[dingtalk["id"]].sent == [("group-b", f"任务回复：{submissions[1][2]}")]


async def test_unbound_chat_uses_default_project_and_duplicate_is_ignored(bots):
    manager, first, _second, _submissions, project_chats, adapters = bots
    bot = await manager.create_bot({
        "platform": "wecom", "name": "默认项目", "app_id": "wx-bot",
        "secret": "secret", "enabled": True,
        "default_target_type": "project", "default_project_id": first.id,
    })
    message = IncomingMessage(
        bot_id=bot["id"], message_id="same-id", conversation_type="single",
        conversation_id="user-1", sender_id="user-1", text="你好",
    )
    await adapters[bot["id"]].on_message(message)
    await adapters[bot["id"]].on_message(message)
    assert project_chats == [(first.id, None, "你好")]
    assert adapters[bot["id"]].sent == [("user-1", f"项目回复：{project_chats[0][2]}")]


async def test_channel_messages_snapshot_sender_in_task_and_project_chat(bots):
    manager, first, _second, _submissions, _project_chats, adapters = bots
    observed = []
    original_submit = manager._coordinator.submit_message
    original_respond = manager._responder

    async def submit(*args, **kwargs):
        observed.append(("task", get_current_actor(), kwargs.get("author_name")))
        return await original_submit(*args, **kwargs)

    async def respond(*args, **kwargs):
        observed.append(("chat", get_current_actor(), None))
        return await original_respond(*args, **kwargs)

    manager._coordinator.submit_message = submit
    manager._responder = respond
    task_bot = await manager.create_bot({
        "platform": "dingtalk", "name": "任务机器人", "app_id": "task-bot",
        "secret": "secret", "enabled": True,
        "default_target_type": "task", "default_project_id": first.id,
        "default_task_id": "task-1",
    })
    chat_bot = await manager.create_bot({
        "platform": "wecom", "name": "项目机器人", "app_id": "chat-bot",
        "secret": "secret", "enabled": True,
        "default_target_type": "project", "default_project_id": first.id,
    })
    await adapters[task_bot["id"]].on_message(IncomingMessage(
        bot_id=task_bot["id"], message_id="task-msg", conversation_type="single",
        conversation_id="staff-1", sender_id="staff-1", sender_name="小王",
        text="任务进度",
    ))
    await adapters[chat_bot["id"]].on_message(IncomingMessage(
        bot_id=chat_bot["id"], message_id="chat-msg", conversation_type="single",
        conversation_id="staff-2", sender_id="staff-2", sender_name="小李",
        text="项目进度",
    ))
    assert [(kind, actor.actor_id, actor.username, actor.user_name)
            for kind, actor, _ in observed] == [
        ("task", "channel:dingtalk:staff-1", "staff-1", "小王"),
        ("chat", "channel:wecom:staff-2", "staff-2", "小李"),
    ]
    assert observed[0][2] == observed[0][1].user_name


async def test_one_bot_routes_two_groups_across_projects_and_clears_deleted_task(bots):
    manager, first, second, submissions, _chats, adapters = bots
    bot = await manager.create_bot({
        "platform": "wecom", "name": "共享机器人", "app_id": "shared",
        "secret": "secret", "enabled": True,
        "default_target_type": "task", "default_project_id": first.id,
        "default_task_id": "task-1",
    })
    await manager.bind_group(first.id, "task-1", bot["id"], "group-1")
    await manager.bind_group(second.id, "task-2", bot["id"], "group-2")
    for message_id, group_id in (("m1", "group-1"), ("m2", "group-2")):
        await adapters[bot["id"]].on_message(IncomingMessage(
            bot_id=bot["id"], message_id=message_id, conversation_type="group",
            conversation_id=group_id, sender_id="u1", text=message_id,
        ))
    assert [(row[0], row[1]) for row in submissions] == [
        (first.id, "task-1"), (second.id, "task-2"),
    ]
    with pytest.raises(ValueError, match='already linked'):
        await manager.bind_group(first.id, "task-1", bot["id"], "group-2")
    await manager.remove_task_bindings(first.id, "task-1")
    assert await manager.list_task_groups(first.id, "task-1") == []
    remaining = await manager.list_bots()
    assert remaining[0]["default_target_type"] == "project"
    assert remaining[0]["default_project_id"] == first.id
    assert len(await manager.list_task_groups(second.id, "task-2")) == 1


async def test_slow_task_lookup_does_not_block_health(bots, monkeypatch):
    manager, first, _second, _submissions, _project_chats, _adapters = bots
    bot = await manager.create_bot({
        "platform": "wecom", "name": "慢盘测试", "app_id": "slow",
        "secret": "secret", "enabled": False,
    })
    original = manager._project_manager.run_db
    entered = threading.Event()

    async def slow_run_db(project_id, operation):
        def slow_operation(project):
            entered.set()
            time.sleep(0.6)
            return operation(project)
        return await original(project_id, slow_operation)

    monkeypatch.setattr(manager._project_manager, "run_db", slow_run_db)
    bind = asyncio.create_task(manager.bind_group(first.id, "task-1", bot["id"], "group"))
    assert await asyncio.to_thread(entered.wait, 2)
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        health = await asyncio.wait_for(client.get("/api/health"), timeout=0.3)
    assert health.status_code == 200
    assert (await bind)["task_id"] == "task-1"


async def test_bot_and_group_api_use_real_project_validation(bots):
    _manager, first, _second, _submissions, _project_chats, _adapters = bots
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        created = await client.post("/api/channel-bots", json={
            "platform": "dingtalk", "name": "企业机器人", "app_id": "app-key",
            "secret": "private", "default_target_type": "project",
            "default_project_id": first.id,
        })
        assert created.status_code == 200
        bot = created.json()
        assert bot["has_secret"] is True
        assert "secret" not in bot
        bound = await client.post("/api/task/task-1/discussion-groups", json={
            "project_id": first.id, "bot_id": bot["id"], "group_id": "group-1",
        })
        assert bound.status_code == 200
        listed = await client.get(
            "/api/task/task-1/discussion-groups", params={"project_id": first.id},
        )
        assert listed.json() == [bound.json()]
        missing = await client.post("/api/task/other/discussion-groups", json={
            "project_id": first.id, "bot_id": bot["id"], "group_id": "group-2",
        })
        assert missing.status_code == 400


@pytest.mark.parametrize("reset", ["delete", "archive"])
async def test_channel_session_reset_replaces_mapping_and_reuses_new_session(bots, monkeypatch, reset):
    manager, project, _second, _submissions, _chats, adapters = bots
    projects, bus = manager._project_manager, manager._event_bus
    module = ChannelChatModule(bus, projects)
    monkeypatch.setattr(module, "_validate_engine", lambda _engine: None)
    old = await projects.run_db(project.id, lambda _project: module.create_session(
        project.id, title="渠道对话", engine="codex_sdk", model="gpt-6.1-sol",
    ))

    def seed_channel_message(_project):
        from models.fields import utc_now

        ChatMessage.create(
            id="channel-before-reset", session=old["id"], role="user", content="你好",
            author_id="channel:wecom:user-1", author_device_id="channel:old-bot",
            created_at=utc_now(),
        )

    await projects.run_db(project.id, seed_channel_message)
    submitted = []

    def submit(project_id, session_id, content, key, **kwargs):
        assert ChatSession.get_by_id(session_id).archived is False
        submitted.append(session_id)
        return SimpleNamespace(turn_id="turn", assistant_message_id="answer")

    def start(_turn_id):
        async def finish():
            await bus.publish({
                "type": "TEXT_MESSAGE_END", "project_id": project.id,
                "session_id": submitted[-1], "messageId": "answer",
                "status": "succeeded", "content": "新对话回复",
            })
        asyncio.create_task(finish())

    monkeypatch.setattr(module, "submit_message", submit)
    monkeypatch.setattr(module, "start_queued_turn", start)
    manager._responder = ChatSessionResponder(bus, projects, module)
    bot = await manager.create_bot({
        "platform": "wecom", "name": "默认项目", "app_id": "wx-bot",
        "secret": "secret", "enabled": True,
        "default_target_type": "project", "default_project_id": project.id,
    })
    session_key = f"{bot['id']}:single:user-1"
    data = await manager._load()
    data["sessions"][session_key] = old["id"]
    await manager._save(data)
    if reset == "delete":
        await projects.run_db(project.id, lambda _project: module.delete_session(project.id, old["id"]))
    else:
        await projects.run_db(project.id, lambda _project: module.set_archived(project.id, old["id"], True))

    # A slow session lookup must not block the daemon's health endpoint.
    entered, release = threading.Event(), threading.Event()
    original_select = ChatSession.select

    def slow_select(*args, **kwargs):
        entered.set()
        assert release.wait(2)
        return original_select(*args, **kwargs)

    monkeypatch.setattr(ChatSession, "select", slow_select)
    pending = asyncio.create_task(manager.handle_message(IncomingMessage(
        bot_id=bot["id"], message_id="after-reset", conversation_type="single",
        conversation_id="user-1", sender_id="user-1", text="你好",
    )))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
            health = await asyncio.wait_for(client.get("/api/health"), timeout=0.5)
            assert health.status_code == 200
    finally:
        release.set()
    await asyncio.wait_for(pending, timeout=2)
    replacement = (await manager._load())["sessions"][session_key]
    assert replacement != old["id"]
    assert (await manager._load())["session_sources"][replacement] == {
        "conversation_type": "single", "conversation_id": "user-1", "peer_name": "user-1",
        "project_id": project.id, "group_name": "", "sender_id": "user-1", "sender_name": "user-1",
        "initiator_id": "user-1", "initiator_name": "user-1",
    }
    assert submitted == [replacement]
    assert adapters[bot["id"]].sent == [("user-1", "新对话回复")]
    monkeypatch.setattr(ChatSession, "select", original_select)
    await manager.handle_message(IncomingMessage(
        bot_id=bot["id"], message_id="continue", conversation_type="single",
        conversation_id="user-1", sender_id="user-1", text="继续",
    ))
    assert submitted == [replacement, replacement]
    assert (await manager._load())["sessions"][session_key] == replacement
    if reset == "archive":
        archived = await projects.run_db(project.id, lambda _project: module.get_session(project.id, old["id"]))
        assert archived["archived"] is True


@pytest.mark.parametrize("platform", ["wecom", "dingtalk"])
@pytest.mark.parametrize("conversation_type", ["single", "group"])
@pytest.mark.parametrize("legacy", [False, True])
async def test_channel_source_survives_rename_and_archive_without_title_guessing(bots, monkeypatch, platform, conversation_type, legacy):
    manager, project, *_ = bots
    module = ChannelChatModule(manager._event_bus, manager._project_manager)
    monkeypatch.setattr(module, "_validate_engine", lambda _engine: None)

    from services.config import config_store
    metadata = {}
    mappings = {}
    original_get = config_store.get
    monkeypatch.setattr(config_store, "get", lambda key, default=None: {
        "bots": [{"id": "bot-1", "name": "Echo", "platform": platform}],
        "session_sources": metadata,
        "sessions": mappings,
    } if key == "channel_bots" else original_get(key, default))

    def operation(_project):
        channel = module.create_session(project.id, title="Echo", engine="codex_sdk")
        metadata[channel["id"]] = {"conversation_type": conversation_type, "conversation_id": "group:123" if conversation_type == "group" else "user-1", "peer_name": "小王" if conversation_type == "single" else "group:123"}
        if legacy:
            identity = metadata.pop(channel["id"])
            mappings[f"bot-1:{conversation_type}:{identity['conversation_id']}"] = channel["id"]
        ordinary = module.create_session(project.id, title="渠道对话", engine="codex_sdk")
        ChatMessage.create(
            id="channel-source", session=channel["id"], role="user", content="你好",
            author_id=f"channel:{platform}:user-1", author_device_id="channel:bot-1",
            author_name="平台 · 小王",
            created_at="2026-10-03T00:00:00Z",
        )
        assert module.get_session(project.id, channel["id"])["source"] == "channel"
        assert module.get_session(project.id, ordinary["id"])["source"] == "chat"
        module.rename_session(project.id, channel["id"], "新名字")
        archived = module.set_archived(project.id, channel["id"], True)
        assert archived["source"] == "channel"
        assert archived["channel_platform"] == platform
        assert archived["channel_name"] == "Echo"
        assert archived["channel_conversation_type"] == conversation_type
        assert archived["channel_peer_name"] == ("小王" if conversation_type == "single" else "新名字")
        assert archived["channel_conversation_id"] == ("group:123" if conversation_type == "group" else "user-1")
        assert archived["channel_initiator_name"] == "小王"
        assert archived["channel_initiator_id"] == "user-1"
        assert archived["title"] == "新名字"
        assert module.list_sessions(project.id, archived=True)[0]["source"] == "channel"

    await manager._project_manager.run_db(project.id, operation)


@pytest.mark.parametrize("failure", [False, True])
async def test_wecom_waiting_reply_precedes_work_and_finishes_on_error_or_empty_reply(bots, failure):
    manager, project, *_rest, adapters = bots
    bot = await manager.create_bot({
        "platform": "wecom", "name": "机器人", "app_id": "wx-bot", "secret": "secret",
        "enabled": True, "default_target_type": "project", "default_project_id": project.id,
    })
    adapter = adapters[bot["id"]]
    progress = []
    async def start_reply(message):
        progress.append(message.message_id)
    adapter.start_reply = start_reply

    async def respond(*args):
        assert progress == ["message"]
        if failure:
            raise RuntimeError("engine failed")
        return "session", ""
    manager._responder = respond
    await manager.handle_message(IncomingMessage(
        bot_id=bot["id"], message_id="message", conversation_type="single",
        conversation_id="user", sender_id="user", text="hello",
    ))
    expected = "消息处理失败，原因未确认。请在 WorkStep 查看会话状态。" if failure else "处理完成，暂无回复内容。"
    assert adapter.sent == [("user", expected)]
    await manager.handle_message(IncomingMessage(
        bot_id=bot["id"], message_id="message", conversation_type="single",
        conversation_id="user", sender_id="user", text="hello",
    ))
    assert progress == ["message"]


@pytest.mark.parametrize("notice_fails", [False, True])
async def test_generated_reply_delivery_failure_is_reported_without_retrying_the_turn(bots, caplog, notice_fails):
    manager, project, _, _, chats, adapters = bots
    bot = await manager.create_bot({
        "platform": "wecom", "name": "机器人", "app_id": "wx-bot", "secret": "secret",
        "enabled": True, "default_target_type": "project", "default_project_id": project.id,
    })
    attempted = []

    async def send(_message, text):
        attempted.append(text)
        if len(attempted) == 1 or (len(attempted) == 2 and notice_fails):
            raise TimeoutError("private URL and token")

    adapters[bot["id"]].send_text = send
    bus = manager._event_bus
    queue = bus.subscribe(lambda event: event.get("name") == "channel_bots.reply_error")
    try:
        await manager.handle_message(IncomingMessage(bot["id"], "message", "single", "user", "user", "hello"))
        assert len(attempted) == 2 and attempted[0] == "项目回复：hello"
        assert "回复已生成" in attempted[1] and "超时" in attempted[1]
        assert "private" not in attempted[1]
        event = queue.get_nowait()
        assert event["value"]["stage"] == "delivery"
        assert event["value"]["notice_delivered"] is not notice_fails
        assert "private" not in str(event)
        source = (await manager._load())["session_sources"]["session-1"]
        assert source["last_reply_failure"] == attempted[1]
        assert ("Failed to send channel failure notice" in caplog.text) is notice_fails
        assert len(chats) == 1
        await manager.handle_message(IncomingMessage(bot["id"], "follow-up", "single", "user", "user", "why?"))
        assert attempted[2] == "项目回复：why?"
        assert "last_reply_failure" not in (await manager._load())["session_sources"]["session-1"]
    finally:
        bus.unsubscribe(queue)


async def test_queued_channel_messages_show_waiting_and_reuse_latest_session(bots):
    manager, project, *_rest, adapters = bots
    bot = await manager.create_bot({
        "platform": "wecom", "name": "机器人", "app_id": "wx-bot", "secret": "secret",
        "enabled": True, "default_target_type": "project", "default_project_id": project.id,
    })
    adapter = adapters[bot["id"]]
    first_running, second_waiting, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    sessions = []
    async def start_reply(message):
        if message.message_id == "second":
            second_waiting.set()
    adapter.start_reply = start_reply
    async def respond(project_id, session_id, content, *args):
        sessions.append(session_id)
        if content == "first":
            first_running.set()
            await release.wait()
        return session_id or "new-session", "回答"
    manager._responder = respond
    def incoming(id):
        return IncomingMessage(bot_id=bot["id"], message_id=id, conversation_type="single",
            conversation_id="user", sender_id="user", text=id)
    first = asyncio.create_task(manager.handle_message(incoming("first")))
    second = None
    try:
        await asyncio.wait_for(first_running.wait(), 1)
        second = asyncio.create_task(manager.handle_message(incoming("second")))
        await asyncio.wait_for(second_waiting.wait(), 1)
        assert sessions == [None]
    finally:
        release.set()
        await first
        if second:
            await second
    assert sessions == [None, "new-session"]


async def test_slow_channel_waiting_reply_does_not_block_health(bots):
    manager, project, *_rest, adapters = bots
    bot = await manager.create_bot({
        "platform": "wecom", "name": "机器人", "app_id": "wx-bot", "secret": "secret",
        "enabled": True, "default_target_type": "project", "default_project_id": project.id,
    })
    entered, release = asyncio.Event(), asyncio.Event()
    async def delayed_network_reply(message):
        entered.set()
        await release.wait()
    adapters[bot["id"]].start_reply = delayed_network_reply
    pending = asyncio.create_task(manager.handle_message(IncomingMessage(
        bot_id=bot["id"], message_id="slow", conversation_type="single",
        conversation_id="user", sender_id="user", text="hello",
    )))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
            response = await asyncio.wait_for(client.get("/api/health"), timeout=0.5)
            assert response.status_code == 200
    finally:
        release.set()
        await pending


async def test_group_names_senders_and_initiator_are_retained_and_passed_to_assistant(bots):
    manager, project, _, submissions, chats, _ = bots
    bot = await manager.create_bot({
        'platform': 'dingtalk', 'name': '研发机器人', 'app_id': 'bot', 'secret': 'secret',
        'enabled': True, 'default_target_type': 'project', 'default_project_id': project.id,
    })
    received_sources = []
    original_submit = manager._coordinator.submit_message
    async def submit(*args, **kwargs):
        received_sources.append(kwargs.get('channel_source'))
        return await original_submit(*args, **kwargs)
    manager._coordinator.submit_message = submit
    await manager.handle_message(IncomingMessage(
        bot_id=bot['id'], message_id='first', conversation_type='group', conversation_id='room',
        conversation_name='研发群', sender_id='u1', sender_name='小王', text='你好',
    ))
    assert (await manager.recent_groups(bot['id']))[0]['group_name'] == '研发群'
    source = (await manager._load())['session_sources']['session-1']
    assert source['initiator_name'] == '小王'
    assert source['sender_id'] == 'u1'
    assert chats[-1][2] == '你好'
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url='http://test') as client:
        response = await client.post('/api/task/task-1/discussion-groups', json={
            'project_id': project.id, 'bot_id': bot['id'], 'group_id': 'room', 'group_name': '任务讨论群',
        })
        assert response.status_code == 200
        assert response.json()['group_name'] == '任务讨论群'
    await manager.handle_message(IncomingMessage(
        bot_id=bot['id'], message_id='second', conversation_type='group', conversation_id='room',
        sender_id='u2', sender_name='小李', text='继续',
    ))
    assert submissions[-1][2] == '继续'
    assert received_sources[-1]['conversation_name'] == '任务讨论群'
    assert received_sources[-1]['sender_name'] == '小李'
    assert (await manager.recent_groups(bot['id']))[0]['group_name'] == '任务讨论群'


async def test_private_source_preserves_initiator_and_updates_current_sender(bots):
    manager, project, _, _, chats, _ = bots
    bot = await manager.create_bot({
        'platform': 'wecom', 'name': '机器人', 'app_id': 'bot', 'secret': 'secret',
        'enabled': True, 'default_target_type': 'project', 'default_project_id': project.id,
    })
    for key, name in [('first', '小王'), ('second', '王同学')]:
        await manager.handle_message(IncomingMessage(bot_id=bot['id'], message_id=key,
            conversation_type='single', conversation_id='u1', sender_id='u1', sender_name=name, text='你好'))
    source = (await manager._load())['session_sources']['session-1']
    assert source['initiator_name'] == '小王'
    assert source['sender_name'] == '王同学'
    assert chats[-1][2] == '你好'


@pytest.mark.parametrize("engine_id", ["codex_sdk", "claude_agent_sdk"])
async def test_channel_background_uses_separate_instruction_and_survives_reload(bots, monkeypatch, engine_id):
    from engines.core.events import InternalEvent
    import agent_assistants.channel_chat as channel_module

    manager, project, _, _, _, adapters = bots
    module = ChannelChatModule(manager._event_bus, manager._project_manager, register=False)
    monkeypatch.setattr(module, "_validate_engine", lambda _engine: None)
    monkeypatch.setattr(module._config, "validate_engine", lambda _engine: None)
    monkeypatch.setattr(module, "_resolve_engine_models", lambda: (engine_id, "gpt-6.1-sol", None))
    monkeypatch.setattr(module._config, "resolve_engine_models", lambda: (engine_id, "gpt-6.1-sol", None))
    monkeypatch.setattr(module, "get_system_prompt", lambda _project: "Project role")
    monkeypatch.setattr(channel_module, "config_store", manager._store)
    selected_provider = ""
    monkeypatch.setattr("agent_assistants.base.create_engine", lambda _id: SimpleNamespace(
        supports_resume=True, resolve_provider_id=lambda override: override or selected_provider,
    ))
    monkeypatch.setattr("agent_assistants.chat_session_transitions.create_engine", lambda _id: SimpleNamespace(
        resolve_provider_id=lambda override: override or selected_provider,
    ))
    monkeypatch.setattr("agent_assistants.chat_session.create_engine", lambda _id: SimpleNamespace(supports_resume=True))
    monkeypatch.setattr("services.config.config_store.get_assistant_defaults", lambda _id: {
        "engine": engine_id, "model": "gpt-6.1-sol",
    })
    calls = []
    events_queue = manager._event_bus.subscribe()

    async def invoke(engine, model, cwd, prompt, session_id, on_event, **kwargs):
        assert kwargs.get("system_prompt_each_turn") is True
        calls.append((prompt, session_id, kwargs["system_prompt"]))
        await on_event(InternalEvent(type="prompt_input", data={
            "engine": engine, "attempt": 1, "session_id": session_id,
            "instruction_transport": "developer", "prompt": prompt,
            "system_prompt": kwargs["system_prompt"],
        }))
        await on_event(InternalEvent(type="session_started", data={"session_id": "engine-session"}))
        return "回复", [], "engine-session"

    monkeypatch.setattr(module, "_invoke", invoke)
    manager._responder = ChatSessionResponder(manager._event_bus, manager._project_manager, module)
    bot = await manager.create_bot({
        "platform": "dingtalk", "name": "研发机器人", "app_id": "bot", "secret": "never-inject-secret",
        "enabled": True, "default_target_type": "project", "default_project_id": project.id,
    })
    try:
        for index, (sender_id, name) in enumerate((("u1", "小王"), ("u2", "小李"))):
            if index:
                module._sessions.clear()  # Simulate reloading from persistent chat history.
            message = IncomingMessage(
                bot_id=bot["id"], message_id=f"msg-{index}", conversation_type="group",
                conversation_id="group:123", conversation_name="研发群", sender_id=sender_id,
                sender_name=name, text="你好",
            )
            if not index:
                await manager.handle_message(message)
            else:
                entered = threading.Event()
                original_get = manager._store.get

                def slow_get(key, default=None):
                    if key == "channel_bots":
                        entered.set()
                        time.sleep(0.2)
                    return original_get(key, default)

                monkeypatch.setattr(manager._store, "get", slow_get)
                pending = asyncio.create_task(manager.handle_message(message))
                assert await asyncio.to_thread(entered.wait, 2)
                async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
                    assert (await asyncio.wait_for(client.get("/api/health"), 0.3)).status_code == 200
                await asyncio.wait_for(pending, 5)
                monkeypatch.setattr(manager._store, "get", original_get)
        assert len(calls) == 2
        assert [call[1] for call in calls] == [None, "engine-session"]
        for index, (prompt, _, instruction) in enumerate(calls):
            assert "group:123" in instruction and "研发群" in instruction
            assert prompt == "你好"
            assert "研发机器人" in instruction and "dingtalk" in instruction
            assert "小王" in instruction
            assert f'"sender_id": "u{index + 1}"' in instruction
            assert f'"sender_name": "{("小王", "小李")[index]}"' in instruction
            assert "never-inject-secret" not in prompt + instruction
        assert "Project role" in calls[0][2]
        assert ("Project role" in calls[1][2]) == (engine_id != "codex_sdk")
        assert '"sender_name": "小李"' in calls[1][2]
        session_id = (await manager._load())["sessions"][f"{bot['id']}:group:group:123"]
        messages = await manager._project_manager.run_db(project.id, lambda _project: [
            message.prompt for message in ChatMessage.select().where(ChatMessage.session == session_id)
        ])
        assert len([prompt for prompt in messages if prompt]) == 2
        detail = await manager._project_manager.run_db(project.id, lambda _project: module.get_session(project.id, session_id))
        assert "研发群" in detail["messages"][-1]["prompt"]
        assert "你好" in detail["messages"][-1]["prompt"]
        module._sessions.clear()
        reloaded = await manager._project_manager.run_db(project.id, lambda _project: module.get_session(project.id, session_id))
        assert reloaded["messages"][-1]["prompt"] == detail["messages"][-1]["prompt"]
        user_contents = await manager._project_manager.run_db(project.id, lambda _project: [
            message.content for message in ChatMessage.select().where(
                (ChatMessage.session == session_id) & (ChatMessage.role == "user")
            )
        ])
        assert user_contents == ["你好", "你好"]
        published = []
        while not events_queue.empty():
            published.append(events_queue.get_nowait())
        starts = [event for event in published
                  if event.get("type") == "TEXT_MESSAGE_START" and event.get("prompt")]
        assert any("### 独立指令（developer）" in event["prompt"] for event in starts)
        await manager.handle_message(IncomingMessage(
            bot_id=bot["id"], message_id="another-room", conversation_type="group",
            conversation_id="another-group", sender_id="u3", text="新群",
        ))
        assert calls[-1][1] is None
        assert calls[-1][0] == "新群"
        assert "another-group" in calls[-1][2] and "group:123" not in calls[-1][2]
        assert '"conversation_name": ""' in calls[-1][2]

        async def send_to_original_group(message_id, text):
            await manager.handle_message(IncomingMessage(
                bot_id=bot["id"], message_id=message_id, conversation_type="group",
                conversation_id="group:123", sender_id="u1", text=text,
            ))

        selected_provider = "provider-b"
        await send_to_original_group("provider-changed", "接着说")
        assert len(calls) == 3
        group, notice = adapters[bot["id"]].sent[-1]
        assert group == "group:123" and "工作台" in notice and "/new" in notice

        from agent_assistants.chat_session import ChatSessionModule
        workbench = ChatSessionModule(manager._event_bus, manager._project_manager)
        monkeypatch.setattr(workbench, "_validate_engine", lambda _engine: None)
        monkeypatch.setattr(workbench, "_resolve_engine_models", lambda: (engine_id, None, None))
        monkeypatch.setattr(main, "chat_session_module", workbench)
        monkeypatch.setattr(main, "project_manager", manager._project_manager)
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
            confirmed = await client.post(
                f"/api/chat-sessions/{session_id}/handoff",
                json={"project_id": project.id, "engine": engine_id, "provider_id": "", "context_mode": "smart"},
            )
            assert confirmed.status_code == 200, confirmed.text

        await send_to_original_group("provider-confirmed", "确认后继续")
        assert len(calls) == 4 and calls[-1][1] is None
        assert "handoffs.jsonl" in calls[-1][0] and "你好" not in calls[-1][0]

        selected_provider = "provider-c"
        await send_to_original_group("provider-fresh-context", "/new 新的问题")
        assert len(calls) == 5 and calls[-1][1] is None
        assert calls[-1][0].endswith("新的问题") and "handoffs.jsonl" not in calls[-1][0]
        assert (await manager._load())["sessions"][f"{bot['id']}:group:group:123"] == session_id
    finally:
        manager._event_bus.unsubscribe(events_queue)
        await module.shutdown()


@pytest.mark.parametrize('endpoint', ['recent-groups', 'group-whitelist'])
async def test_recent_group_falls_back_to_renamed_conversation_and_db_does_not_block_health(bots, monkeypatch, endpoint):
    manager, project, *_ = bots
    bot = await manager.create_bot({'platform': 'wecom', 'name': '机器人', 'app_id': 'bot', 'secret': 'secret',
        'default_target_type': 'project', 'default_project_id': project.id})
    module = ChannelChatModule(manager._event_bus, manager._project_manager)
    monkeypatch.setattr(module, '_validate_engine', lambda _engine: None)
    session = await manager._project_manager.run_db(project.id, lambda _project: module.create_session(project.id, title='我的测试群', engine='codex_sdk'))
    data = await manager._load()
    data['recent_groups'] = [{'bot_id': bot['id'], 'group_id': 'room', 'group_name': ''}]
    data['sessions'][f"{bot['id']}:group:room"] = session['id']
    data['bots'][0]['group_whitelist'] = {'enabled': True, 'groups': [{'group_id': 'room', 'group_name': ''}]}
    await manager._save(data)
    entered, release = threading.Event(), threading.Event()
    original = ChatSession.select
    def slow_select(*args, **kwargs):
        entered.set()
        assert release.wait(2)
        return original(*args, **kwargs)
    monkeypatch.setattr(ChatSession, 'select', slow_select)
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url='http://test') as client:
        pending = asyncio.create_task(client.get(f"/api/channel-bots/{bot['id']}/{endpoint}"))
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            assert (await asyncio.wait_for(client.get('/api/health'), 0.5)).status_code == 200
        finally:
            release.set()
        response = await asyncio.wait_for(pending, 2)
    assert response.status_code == 200
    if endpoint == 'recent-groups':
        assert response.json()[0]['conversation_title'] == '我的测试群'
        assert response.json()[0]['group_name'] == ''
    else:
        assert response.json()['candidates'] == [{'group_id': 'room', 'group_name': '我的测试群'}]
        assert response.json()['groups'] == [{'group_id': 'room', 'group_name': '我的测试群'}]
        assert (await manager._load())['bots'][0]['group_whitelist']['groups'][0]['group_name'] == ''
    monkeypatch.setattr(ChatSession, 'select', original)
    await manager.bind_group(project.id, 'task-1', bot['id'], 'room')
    assert (await manager.list_task_groups(project.id, 'task-1'))[0]['group_name'] == '我的测试群'


async def test_group_whitelist_prefers_current_names_and_retains_saved_only_groups(bots):
    manager, *_ = bots
    bot = await manager.create_bot(dict(platform='wecom', name='机器人', app_id='names', secret='s'))
    data = await manager._load()
    data['recent_groups'] = [
        {'bot_id': bot['id'], 'group_id': 'room', 'group_name': '当前群名'},
        {'bot_id': bot['id'], 'group_id': 'unknown', 'group_name': ''},
        {'bot_id': 'other-bot', 'group_id': 'unknown', 'group_name': '其他机器人群'},
    ]
    await manager._save(data)
    saved = [{'group_id': 'room', 'group_name': '旧名称'}, {'group_id': 'saved-only', 'group_name': '已保存群'}]
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url='http://test') as client:
        response = await client.put(f"/api/channel-bots/{bot['id']}/group-whitelist", json={'enabled': True, 'groups': saved})
    assert response.status_code == 200
    assert response.json()['groups'] == [{'group_id': 'room', 'group_name': '当前群名'}, saved[1]]
    assert {row['group_id']: row['group_name'] for row in response.json()['candidates']} == {
        'room': '当前群名', 'unknown': '', 'saved-only': '已保存群',
    }


async def test_bot_list_exposes_task_bindings_and_unbinds_without_blocking_health(bots, monkeypatch):
    manager, first, second, *_ = bots
    bot = await manager.create_bot(dict(platform="wecom", name="助手", app_id="binding-list", secret="secret"))
    await manager.bind_group(first.id, "task-1", bot["id"], "group-a", "研发群")
    await manager.bind_group(second.id, "task-2", bot["id"], "group-b")
    entered, release = threading.Event(), threading.Event()
    original = Task.select
    def slow_select(*args, **kwargs):
        entered.set()
        release.wait(2)
        return original(*args, **kwargs)
    monkeypatch.setattr(Task, "select", slow_select)
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        pending = asyncio.create_task(client.get("/api/channel-bots"))
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            assert (await asyncio.wait_for(client.get("/api/health"), .5)).status_code == 200
        finally:
            release.set()
        response = await pending
        assert response.status_code == 200
        bindings = response.json()[0]["task_bindings"]
        assert [(row["task_title"], row["group_id"]) for row in bindings] == [("task-1", "group-a"), ("task-2", "group-b")]
        assert bindings[0]["group_name"] == "研发群"
        assert bindings[0]["project_name"] == first.name
        assert "secret" not in response.json()[0]
        path = f"/api/task/task-1/discussion-groups/{bot['id']}/group-a?project_id={first.id}"
        assert (await client.delete(path)).status_code == 200
        remaining = (await client.get("/api/channel-bots")).json()[0]["task_bindings"]
        assert [row["group_id"] for row in remaining] == ["group-b"]


@pytest.mark.parametrize("default_target", ["project", "task"])
async def test_unlinked_group_stays_silent_until_rebound(bots, default_target):
    manager, first, second, submissions, chats, adapters = bots
    bot = await manager.create_bot(dict(platform="wecom", name="助手", app_id="unlink", secret="secret",
        enabled=True, default_target_type=default_target, default_project_id=first.id,
        default_task_id="task-1" if default_target == "task" else ""))
    adapter = adapters[bot["id"]]
    await manager.bind_group(first.id, "task-1", bot["id"], "room")
    await manager.unbind_group(first.id, "task-1", bot["id"], "room")
    await adapter.on_message(IncomingMessage(bot["id"], "ignored", "group", "room", "user", "你好"))
    assert not submissions and not chats and not adapter.sent
    await manager.bind_group(second.id, "task-2", bot["id"], "room")
    await adapter.on_message(IncomingMessage(bot["id"], "accepted", "group", "room", "user", "你好"))
    assert [row[1] for row in submissions] == ["task-2"]
    assert len(adapter.sent) == 1


async def test_unlink_during_task_submission_suppresses_failure_and_controls(bots):
    from unittest.mock import AsyncMock
    manager, first, _, _, _, adapters = bots
    bot = await manager.create_bot(dict(platform="wecom", name="助手", app_id="active-unlink",
        secret="secret", enabled=True, default_project_id=first.id))
    await manager.bind_group(first.id, "task-1", bot["id"], "room")
    adapter = adapters[bot["id"]]
    adapter.send_card = AsyncMock()
    entered, release = asyncio.Event(), asyncio.Event()

    async def submit(*args, **kwargs):
        entered.set()
        await release.wait()
        await manager._event_bus.publish(dict(type="TEXT_MESSAGE_END", project_id=first.id,
            task_id="task-1", channel="coordinator", messageId="answer", status="failed"))
        return SimpleNamespace(assistant_message_id="answer")

    manager._coordinator.submit_message = submit
    pending = asyncio.create_task(adapter.on_message(
        IncomingMessage(bot["id"], "active", "group", "room", "user", "你好")))
    await asyncio.wait_for(entered.wait(), 2)
    await manager.unbind_group(first.id, "task-1", bot["id"], "room")
    release.set()
    await asyncio.wait_for(pending, 2)
    adapter.send_card.assert_not_awaited()
    assert not adapter.sent


@pytest.mark.parametrize('mode', ['silent', 'sent', 'failed', 'offline'])
async def test_unbind_notice_only_for_removed_group(bots, monkeypatch, mode):
    from unittest.mock import AsyncMock
    manager, first, second, submissions, project_chats, adapters = bots
    bot = await manager.create_bot(dict(platform='wecom', name='助手', app_id='unbind-notice',
                                        secret='secret', enabled=mode != 'offline', default_project_id=second.id))
    await manager.bind_group(first.id, 'task-1', bot['id'], 'room')
    await manager.bind_group(second.id, 'task-2', bot['id'], 'other-room')
    entered, release = asyncio.Event(), asyncio.Event()

    async def send(recipient, text):
        assert await manager.list_task_groups(first.id, 'task-1') == []
        assert recipient.conversation_type == 'group' and recipient.conversation_id == 'room'
        assert text == 'This group has been unlinked from its WorkStep task.'
        entered.set()
        await release.wait()
        if mode == 'failed':
            raise RuntimeError('offline')

    send_text = AsyncMock(side_effect=send)
    if mode != 'offline':
        monkeypatch.setattr(adapters[bot['id']], 'send_text', send_text)
    path = f"/api/task/task-1/discussion-groups/{bot['id']}/room"
    params = {'project_id': first.id, 'notify': mode != 'silent'}
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url='http://test') as client:
        pending = asyncio.create_task(client.delete(path, params=params))
        if mode in ('sent', 'failed'):
            try:
                await asyncio.wait_for(entered.wait(), 2)
                assert (await asyncio.wait_for(client.get('/api/health'), .5)).status_code == 200
                assert (await client.delete(path, params=params)).json() == {'deleted': True, 'notification': 'skipped'}
            finally:
                release.set()
        result = await pending
        assert result.status_code == 200
        expected = {'deleted': True}
        if mode != 'silent':
            expected['notification'] = 'failed' if mode == 'offline' else mode
        assert result.json() == expected
    assert send_text.await_count == int(mode in ('sent', 'failed'))
    assert await manager.list_task_groups(first.id, 'task-1') == []
    assert [row['group_id'] for row in await manager.list_task_groups(second.id, 'task-2')] == ['other-room']
    assert not submissions and not project_chats


async def test_task_channel_stop_callback_bypasses_message_queue(bots):
    from unittest.mock import AsyncMock
    from services.channels.base import ChannelAction
    manager, project, _, submissions, _, adapters = bots
    bot = await manager.create_bot(dict(platform='wecom',name='助手',app_id='buttons',secret='secret',enabled=True))
    await manager.bind_group(project.id,'task-1',bot['id'],'room')
    adapter = adapters[bot['id']]
    adapter.send_card = AsyncMock()
    adapter.update_card = AsyncMock()
    accepted = asyncio.Event()
    async def submit(project_id, task_id, content, key, **kwargs):
        submissions.append((project_id,task_id,content,key))
        accepted.set()
        return SimpleNamespace(assistant_message_id='answer',turn_id='turn')
    async def stop(project_id, task_id, **kwargs):
        assert kwargs == {'expected_message_id':'answer'}
        await manager._event_bus.publish({'type':'TEXT_MESSAGE_END','project_id':project_id,'task_id':task_id,'channel':'coordinator','messageId':'answer','status':'stopped'})
        return True
    manager._coordinator.submit_message = submit
    manager._coordinator.stop_current = stop
    inbound = asyncio.create_task(manager.handle_message(IncomingMessage(bot['id'],'m','group','room','u','开始')))
    await accepted.wait()
    for _ in range(100):
        if adapter.send_card.await_count: break
        await asyncio.sleep(.01)
    card = adapter.send_card.await_args.args[1]
    assert not inbound.done()
    assert await asyncio.wait_for(manager._handle_card_action(ChannelAction(bot['id'],card.id,'0','u',conversation_id='room')),.5) == '已停止'
    await asyncio.wait_for(inbound,.5)
    assert adapter.sent[-1] == ('room','已停止。')
    assert await manager._handle_card_action(ChannelAction(bot['id'],card.id,'0','u')) == '该操作已处理或已失效（操作人：u）'


async def test_dingtalk_optional_card_template_is_saved_and_updated_through_api(bots):
    _, first, *_ = bots
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url='http://test') as client:
        response = await client.post('/api/channel-bots',json={'platform':'dingtalk','name':'卡片助手','app_id':'card-template','secret':'s','card_template_id':'own.schema','review_card_template_id':'review.schema','default_project_id':first.id})
        assert response.status_code == 200
        bot = response.json()
        assert bot['card_template_id'] == 'own.schema'
        assert bot['review_card_template_id'] == 'review.schema'
        assert bot['capabilities']['cards'] is True
        update = await client.patch('/api/channel-bots/'+bot['id'],json={'card_template_id':'','review_card_template_id':''})
        assert update.status_code == 200
        assert (await client.get('/api/channel-bots')).json()[0]['card_template_id'] == ''
        assert (await client.get('/api/channel-bots')).json()[0]['review_card_template_id'] == ''


async def test_create_bot_api_requires_default_project(bots):
    _, first, *_ = bots
    body = {'platform': 'dingtalk', 'name': '助手', 'app_id': 'required-project', 'secret': 's'}
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url='http://test') as client:
        for extra in ({}, {'default_project_id': ''}, {'default_project_id': '   '}, {'default_project_id': first.id, 'default_target_type': ''}):
            assert (await client.post('/api/channel-bots', json={**body, **extra})).status_code == 422
        assert (await client.get('/api/channel-bots')).json() == []
        invalid = await client.post('/api/channel-bots', json={**body, 'default_project_id': 'missing'})
        assert invalid.status_code == 400
        created = await client.post('/api/channel-bots', json={**body, 'default_project_id': first.id})
        assert created.status_code == 200
        assert created.json()['default_target_type'] == 'project'
        for changes in ({'default_project_id': ''}, {'default_project_id': None}, {'default_target_type': ''}, {'default_target_type': None}):
            assert (await client.patch('/api/channel-bots/' + created.json()['id'], json=changes)).status_code == 422


def test_channel_browser_turn_does_not_reuse_platform_sender(monkeypatch):
    import agent_assistants.channel_chat as channel_module
    module = ChannelChatModule(EventBus(), None, register=False)
    store = MemoryStore()
    store.set("channel_bots", {
        "bots": [{"id": "bot", "platform": "wecom"}],
        "sessions": {"bot:group:room": "chat"},
        "session_sources": {"chat": {"sender_id": "u1", "sender_name": "渠道小王"}},
    })
    monkeypatch.setattr(channel_module, "config_store", store)
    monkeypatch.setattr(module, "get_system_prompt", lambda _project: "")
    session = SimpleNamespace(session_id="chat", project_id="project", messages=[{
        "role": "user", "content": "继续", "author_id": "web-user", "author_name": "网页小李",
    }])
    instruction = channel_module.build_channel_background(session)
    assert '"sender_id": "web-user"' in instruction
    assert '"sender_name": "网页小李"' in instruction
    assert "渠道小王" not in instruction


async def test_channel_session_binding_uses_actual_group_and_rejects_private_or_stale_session(bots):
    manager, project, other, submissions, project_chats, _adapters = bots
    async def respond_unique(project_id, session_id, content, assistant_id, model):
        project_chats.append((project_id, session_id, content))
        return session_id or f"session-{len(project_chats)}", "已收到"
    manager._responder = respond_unique
    bot = await manager.create_bot({
        "platform": "wecom", "name": "助手", "app_id": "bind-from-group",
        "secret": "secret", "enabled": True,
        "default_target_type": "project", "default_project_id": project.id,
    })
    await manager.handle_message(IncomingMessage(bot['id'], 'first', 'group', 'room', 'alice', '绑定到任务', conversation_name='研发群'))
    session_id = (await manager._load())['sessions'][f"{bot['id']}:group:room"]
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url='http://test') as client:
        path = f'/api/channel-bots/sessions/{session_id}/bind-task'
        response = await client.post(path, json={'project_id': project.id, 'task_id': 'task-1'})
        assert response.status_code == 200
        assert response.json()['group_id'] == 'room'
        assert response.json()['group_name'] == '研发群'
        assert (await client.post(path, json={'project_id': other.id, 'task_id': 'task-2'})).status_code == 400
        await manager.handle_message(IncomingMessage(bot['id'], 'private', 'single', 'alice', 'alice', '你好'))
        private_session = (await manager._load())['sessions'][f"{bot['id']}:single:alice"]
        assert (await client.post(f'/api/channel-bots/sessions/{private_session}/bind-task', json={
            'project_id': project.id, 'task_id': 'task-1',
        })).status_code == 400
        assert (await client.post('/api/channel-bots/sessions/stale/bind-task', json={
            'project_id': project.id, 'task_id': 'task-1',
        })).status_code == 404
    await manager.handle_message(IncomingMessage(bot['id'], 'second', 'group', 'room', 'alice', '继续'))
    assert submissions[-1][1] == 'task-1'


def test_channel_assistant_can_use_binding_tool_with_session_context():
    from agent_assistants.channel_chat import CHANNEL_CHAT_CONFIG
    assert CHANNEL_CHAT_CONFIG.workstep_tools is True
    assert CHANNEL_CHAT_CONFIG.system_prompt == ''


async def test_channel_session_binding_slow_task_lookup_keeps_health_responsive(bots, monkeypatch):
    manager, project, _, _, _, _ = bots
    bot = await manager.create_bot({
        'platform': 'wecom', 'name': '助手', 'app_id': 'slow-binding',
        'secret': 'secret', 'enabled': True,
        'default_target_type': 'project', 'default_project_id': project.id,
    })
    await manager.handle_message(IncomingMessage(bot['id'], 'first', 'group', 'room', 'alice', '绑定任务'))
    session_id = (await manager._load())['sessions'][f"{bot['id']}:group:room"]
    entered, release = threading.Event(), threading.Event()
    original = Task.get_or_none
    def slow_lookup(*args, **kwargs):
        entered.set()
        release.wait(2)
        return original(*args, **kwargs)
    monkeypatch.setattr(Task, 'get_or_none', slow_lookup)
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url='http://test') as client:
        pending = asyncio.create_task(client.post(f'/api/channel-bots/sessions/{session_id}/bind-task', json={
            'project_id': project.id, 'task_id': 'task-1',
        }))
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            assert (await asyncio.wait_for(client.get('/api/health'), .5)).status_code == 200
        finally:
            release.set()
        assert (await pending).status_code == 200


async def test_channel_binding_prompt_uses_current_session_identity(bots, monkeypatch):
    import agent_assistants.channel_chat as channel_module
    manager, project, _, _, _, _ = bots
    bot = await manager.create_bot({
        'platform': 'wecom', 'name': '助手', 'app_id': 'binding-prompt',
        'secret': 'secret', 'enabled': True,
        'default_target_type': 'project', 'default_project_id': project.id,
    })
    await manager.handle_message(IncomingMessage(bot['id'], 'first', 'group', 'room', 'alice', '绑定任务'))
    session_id = (await manager._load())['sessions'][f"{bot['id']}:group:room"]
    monkeypatch.setattr(channel_module, 'config_store', manager._store)
    module = ChannelChatModule(manager._event_bus, manager._project_manager, register=False)
    monkeypatch.setattr(module, 'get_system_prompt', lambda _project: '')
    session = SimpleNamespace(project_id=project.id, session_id=session_id, messages=[])
    prompt = channel_module.build_channel_background(session)
    assert f'"project_id": "{project.id}"' in prompt
    assert f'"session_id": "{session_id}"' in prompt
    assert '"conversation_id": "room"' in prompt


@pytest.mark.parametrize("platform", ["wecom", "dingtalk"])
async def test_private_whitelist(bots, platform):
    manager, project, _, _, chats, adapters = bots
    bot = await manager.create_bot(dict(platform=platform, name="白名单", app_id="allow", secret="s", enabled=True,
        default_target_type="project", default_project_id=project.id))
    path = f"/api/channel-bots/{bot['id']}/private-whitelist"
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        users = [{"sender_id": "saved", "sender_name": "已保存"}]
        assert (await client.put(path, json={"enabled": True, "users": users})).status_code == 200
        for index, sender in enumerate(["blocked", "saved", ""]):
            await manager.handle_message(IncomingMessage(bot['id'], f"m{index}", "single", "different", sender, "你好"))
        assert len(chats) == len(adapters[bot['id']].sent) == 1
        assert {u['sender_id'] for u in (await client.get(path)).json()['candidates']} == {"blocked", "saved"}
        manager._private_users.clear()
        assert (await client.get(path)).json()['candidates'] == users
        await manager.update_bot(bot['id'], {"name": "改名"})
        assert (await client.get(path)).json()['users'] == users
        await manager.handle_message(IncomingMessage(bot['id'], "group", "group", "room", "blocked", "群聊"))
        assert len(chats) == 2
        group_path = path.replace("private-whitelist", "group-whitelist")
        groups = [{"group_id": "room", "group_name": "允许群"}]
        assert (await client.put(group_path, json={"enabled": True, "groups": groups})).status_code == 200
        for index, sender in enumerate(["blocked", "saved", "other-user"]):
            await manager.handle_message(IncomingMessage(bot['id'], f"allowed-group{index}", "group", "room", sender, "@机器人"))
        assert len(chats) == 5
        await manager.handle_message(IncomingMessage(bot['id'], "denied-group", "group", "other-room", "saved", "@机器人"))
        assert len(chats) == 5
        assert "other-room" in {row['group_id'] for row in (await client.get(group_path)).json()['candidates']}
        await manager.handle_message(IncomingMessage(bot['id'], "private-other", "single", "dm", "other-user", "拒绝私聊"))
        assert len(chats) == 5
        assert (await client.get(path)).json()['users'] == users
        assert (await client.get(group_path)).json()['groups'] == groups
        await client.put(group_path, json={"enabled": True, "groups": []})
        await manager.handle_message(IncomingMessage(bot['id'], "empty-group", "group", "room", "saved", "拒绝群聊"))
        assert len(chats) == 5
        await client.put(group_path, json={"enabled": False, "groups": []})
        await manager.handle_message(IncomingMessage(bot['id'], "off-group", "group", "other-room", "blocked", "允许群聊"))
        assert len(chats) == 6
        await client.put(path, json={"enabled": True, "users": []})
        await manager.handle_message(IncomingMessage(bot['id'], "empty", "single", "saved", "saved", "拒绝"))
        assert len(chats) == 6
        await client.put(path, json={"enabled": False, "users": users})
        await manager.handle_message(IncomingMessage(bot['id'], "off", "single", "blocked", "blocked", "允许"))
        assert len(chats) == 7


async def test_private_whitelist_slow_save(bots, monkeypatch):
    manager, *_ = bots
    bot = await manager.create_bot(dict(platform="wecom", name="名单", app_id="slow-allow", secret="s"))
    entered, release = threading.Event(), threading.Event()
    original = manager._store.set
    def slow_set(*args):
        entered.set()
        assert release.wait(2)
        return original(*args)
    monkeypatch.setattr(manager._store, "set", slow_set)
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        pending = asyncio.create_task(client.put(f"/api/channel-bots/{bot['id']}/private-whitelist", json={"enabled": True, "users": []}))
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            assert (await asyncio.wait_for(client.get('/api/health'), .3)).status_code == 200
        finally:
            release.set()
        assert (await pending).status_code == 200


async def test_review_input_is_consumed_before_coordinator_and_respects_whitelist(bots):
    from unittest.mock import AsyncMock
    manager,project,_,submissions,project_chats,adapters = bots
    bot = await manager.create_bot({'platform':'wecom','name':'审核','app_id':'review-input','secret':'s',
        'enabled':True,'default_target_type':'task','default_project_id':project.id,'default_task_id':'task-1'})
    manager._controls.review_message = AsyncMock(return_value='审核意见已保存')
    await manager.handle_message(IncomingMessage(bot['id'],'opinion','single','member','member','需要改进'))
    assert adapters[bot['id']].sent[-1] == ('member','审核意见已保存')
    assert not submissions and not project_chats
    await manager.save_private_whitelist(bot['id'], True, [])
    manager._controls.review_message.reset_mock()
    await manager.handle_message(IncomingMessage(bot['id'],'denied','single','member','member','被限制的意见'))
    manager._controls.review_message.assert_not_awaited()


async def test_rebind_bot_default_route_starts_new_project_chat_and_keeps_task_groups(bots):
    manager, first, second, submissions, chats, adapters = bots
    bot = await manager.create_bot({
        "platform": "wecom", "name": "数字人入口", "app_id": "rebind-bot",
        "secret": "secret", "enabled": True,
        "default_target_type": "project", "default_project_id": first.id,
    })
    await manager.bind_group(first.id, "task-1", bot["id"], "group")
    await manager.handle_message(IncomingMessage(bot["id"], "before", "single", "user", "user", "before"))
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        result = await client.patch('/api/channel-bots/' + bot['id'], json={
            "default_target_type": "project", "default_project_id": second.id, "default_task_id": "",
        })
    assert result.status_code == 200
    assert result.json()['enabled'] is True
    await manager.handle_message(IncomingMessage(bot["id"], "after", "single", "user", "user", "after"))
    assert chats[-1][:2] == (second.id, None)
    await manager.handle_message(IncomingMessage(bot["id"], "group-message", "group", "group", "user", "task"))
    assert submissions[-1][:2] == (first.id, "task-1")
