"""Public interaction protocol shared by every engine adapter."""

import asyncio

import pytest

from engines.core.acp_base import AcpEngineBase
from engines.core.events import InternalEvent
from engines.core.interactions import (
    claude_ask_user_request,
    elicitation_request,
    permission_request,
)


class InteractionEngine(AcpEngineBase):
    def __init__(self):
        self.approvals: list[tuple[str, str | None]] = []
        self.answers: list[tuple[str, str]] = []

    @staticmethod
    def is_installed():
        return True

    @staticmethod
    def get_version():
        return "test"

    @staticmethod
    def resolve_binary():
        return "test"

    async def spawn(self, prompt, cwd, **kwargs):
        if False:
            yield

    async def stop(self):
        return None

    async def inject_response(self, tool_use_id, content):
        self.answers.append((tool_use_id, content))

    async def approve_tool_option(self, tool_use_id, option_id):
        self.approvals.append((tool_use_id, option_id))

    @property
    def supports_resume(self):
        return False

    @property
    def supports_interactive(self):
        return True

    def build_resume_params(self, session_id):
        return {}


@pytest.mark.anyio
@pytest.mark.parametrize("engine_id,config", [
    ("claude", {"permission_mode": "bypassPermissions"}),
    ("claude_agent_sdk", {"permission_mode": "bypassPermissions"}),
    ("antigravity", {"permission_mode": "bypassPermissions"}),
    ("tau", {"permission_mode": "allow"}),
    ("qoder_sdk", {"permission_mode": "bypassPermissions"}),
    ("opencode", {"permission_mode": "allow"}),
])
async def test_shared_backend_approval_uses_effective_engine_config(engine_id, config):
    from engines.core.registry import _ALL_ENGINES
    engine = _ALL_ENGINES[engine_id]()
    engine.configure_interaction_policy(config)
    published = []
    event = elicitation_request(
        interaction_id="consent", message="Allow browser?",
        requested_schema={"type": "object", "properties": {}},
    )
    assert await engine.request_interaction(event, published.append) == {
        "action": "accept", "content": {},
    }
    permission = permission_request(
        interaction_id="tool", session_id="session", tool_call={},
        options=[{"option_id": "custom-allow", "kind": "allow_once", "name": "允许"}],
    )
    assert await engine.request_interaction(permission, published.append) == {
        "outcome": {"outcome": "selected", "option_id": "custom-allow"},
    }
    assert published == []


@pytest.mark.anyio
@pytest.mark.parametrize("runtime,config", [
    ("ask", {"approval_mode": "auto_review"}),
    (None, {"approval_mode": "unknown"}),
])
async def test_assistant_ask_overrides_engine_auto(runtime, config):
    engine = InteractionEngine()
    from engines.codex.sdk import CodexSDKEngine
    engine.PERMISSION_POLICY = CodexSDKEngine.PERMISSION_POLICY
    engine._runtime_permission_mode = runtime
    engine.configure_interaction_policy(config)
    queue = asyncio.Queue()
    event = elicitation_request(
        interaction_id="consent", message="Allow browser?",
        requested_schema={"type": "object", "properties": {}},
    )
    pending = asyncio.create_task(engine.request_interaction(event, queue.put))
    await asyncio.wait_for(queue.get(), 1)
    assert not pending.done()
    await engine.respond_interaction(event.data, {"action": "decline"})
    assert await pending == {"action": "decline"}


@pytest.mark.anyio
async def test_assistant_auto_overrides_engine_manual_but_keeps_questions():
    engine = InteractionEngine()
    engine.ENGINE_ID = "qoder_sdk"
    engine._runtime_permission_mode = "auto"
    engine.configure_interaction_policy({"permission_mode": "default"})
    assert engine.runtime_permission_decision() is True
    queue = asyncio.Queue()
    event = elicitation_request(
        interaction_id="question", message="Choose account",
        requested_schema={"type": "object", "properties": {"account": {"type": "string"}}},
    )
    pending = asyncio.create_task(engine.request_interaction(event, queue.put))
    await asyncio.wait_for(queue.get(), 1)
    assert not pending.done()
    await engine.respond_interaction(event.data, {"action": "accept", "content": {"account": "demo"}})
    assert (await pending)["content"] == {"account": "demo"}


def test_permission_request_keeps_acp_option_ids_and_labels():
    event = permission_request(
        interaction_id="permission-1",
        session_id="session-1",
        tool_call={
            "tool_call_id": "tool-1",
            "title": "运行测试",
            "kind": "execute",
            "raw_input": {"command": "pytest"},
        },
        options=[
            {"option_id": "once", "name": "仅允许一次", "kind": "allow_once"},
            {"option_id": "deny", "name": "拒绝", "kind": "reject_once"},
        ],
    )

    assert event.type == "interaction_request"
    assert event.data == {
        "interaction_id": "permission-1",
        "method": "session/request_permission",
        "session_id": "session-1",
        "tool_call": {
            "tool_call_id": "tool-1",
            "title": "运行测试",
            "kind": "execute",
            "raw_input": {"command": "pytest"},
        },
        "options": [
            {"option_id": "once", "name": "仅允许一次", "kind": "allow_once"},
            {"option_id": "deny", "name": "拒绝", "kind": "reject_once"},
        ],
    }


def test_claude_ask_user_maps_to_acp_form_elicitation():
    event = claude_ask_user_request(
        "ask-1",
        {
            "questions": [
                {
                    "header": "范围",
                    "question": "选择实现范围",
                    "multiSelect": True,
                    "options": [
                        {"label": "后端", "description": "实现事件桥接"},
                        {"label": "前端", "description": "实现消息交互"},
                    ],
                },
                {
                    "header": "补充",
                    "question": "还有什么要求？",
                    "options": [],
                },
            ]
        },
    )

    assert event.type == "interaction_request"
    assert event.data["method"] == "elicitation/create"
    schema = event.data["requested_schema"]
    assert schema["required"] == ["question_0", "question_1"]
    assert schema["properties"]["question_0"] == {
        "type": "array",
        "title": "范围",
        "description": "选择实现范围",
        "items": {
            "anyOf": [
                {"const": "后端", "title": "后端", "description": "实现事件桥接"},
                {"const": "前端", "title": "前端", "description": "实现消息交互"},
            ]
        },
        "_meta": {"allowInput": True},
    }
    assert schema["properties"]["question_1"] == {
        "type": "string",
        "title": "补充",
        "description": "还有什么要求？",
        "_meta": {"allowInput": True},
    }


def test_elicitation_request_preserves_json_schema():
    requested_schema = {
        "type": "object",
        "properties": {"name": {"type": "string", "title": "名称"}},
        "required": ["name"],
    }
    event = elicitation_request(
        interaction_id="form-1",
        message="请填写名称",
        requested_schema=requested_schema,
        session_id="session-1",
        tool_call_id="tool-1",
    )

    assert event.data["requested_schema"] == requested_schema
    assert event.data["session_id"] == "session-1"
    assert event.data["tool_call_id"] == "tool-1"


@pytest.mark.anyio
async def test_base_engine_routes_acp_permission_selection_to_adapter():
    engine = InteractionEngine()
    request = permission_request(
        interaction_id="permission-1",
        session_id="session-1",
        tool_call={"tool_call_id": "tool-1"},
        options=[{"option_id": "once", "name": "允许", "kind": "allow_once"}],
    ).data

    delivered = await engine.respond_interaction(
        request,
        {"outcome": {"outcome": "selected", "option_id": "once"}},
    )

    assert delivered is True
    assert engine.approvals == [("tool-1", "once")]


@pytest.mark.anyio
async def test_base_engine_routes_elicitation_content_to_tool_response():
    engine = InteractionEngine()
    request = elicitation_request(
        interaction_id="ask-1",
        message="请选择",
        requested_schema={"type": "object", "properties": {}},
        tool_call_id="tool-ask-1",
    ).data

    delivered = await engine.respond_interaction(
        request,
        {"action": "accept", "content": {"question_0": "前端"}},
    )

    assert delivered is True
    assert engine.answers == [("tool-ask-1", '{"question_0": "前端"}')]


@pytest.mark.anyio
async def test_base_engine_can_pause_an_in_process_tool_for_user_input():
    engine = InteractionEngine()
    published = []
    request = elicitation_request(
        interaction_id="ask-1",
        message="请选择",
        requested_schema={"type": "object", "properties": {}},
        tool_call_id="tool-ask-1",
    )

    waiting = asyncio.create_task(
        engine.request_interaction(request, published.append)
    )
    await asyncio.sleep(0)

    assert published == [request]
    assert waiting.done() is False
    delivered = await engine.respond_interaction(
        request.data,
        {"action": "accept", "content": {"answer": "继续"}},
    )

    assert delivered is True
    assert await waiting == {
        "action": "accept",
        "content": {"answer": "继续"},
    }
    assert engine.answers == []


def test_base_engine_normalizes_ask_user_aliases_from_every_adapter():
    engine = InteractionEngine()
    event = engine.normalize_interaction_event(
        InternalEvent(
            type="tool_use",
            data={
                "id": "ask-1",
                "name": "request_user_input",
                "input": {"question": "请输入名称"},
            },
        )
    )

    assert event.type == "interaction_request"
    assert event.data["interaction_id"] == "ask-1"
    assert event.data["method"] == "elicitation/create"


@pytest.mark.anyio
async def test_sdk_multi_select_answers_preserve_array_and_question_identity():
    engine = InteractionEngine()
    published = []
    tool_input = {"questions": [{
        "header": "范围", "question": "选择实现范围", "multiSelect": True,
        "options": [{"label": "前端"}, {"label": "后端"}],
    }]}
    waiting = asyncio.create_task(engine.handle_tool_permission(
        published.append, tool_name="AskUserQuestion", tool_input=tool_input,
        tool_use_id="multi-ask",
    ))
    await asyncio.sleep(0)
    request = published[0]
    field = request.data["requested_schema"]["properties"]["question_0"]
    assert field["type"] == "array"
    assert [choice["const"] for choice in field["items"]["anyOf"]] == ["前端", "后端"]
    await engine.respond_interaction(request.data, {
        "action": "accept", "content": {"question_0": ["前端", "后端"]},
    })
    allowed, result = await waiting
    assert allowed
    assert result == {"questions": tool_input["questions"], "answers": {"选择实现范围": ["前端", "后端"]}}


@pytest.mark.anyio
async def test_builtin_agent_multi_select_uses_standard_schema_and_returns_array():
    from engines.pydantic_ai import PydanticAIEngine

    engine = PydanticAIEngine()
    published = []

    async def publish(event):
        published.append(event)
        await engine.respond_interaction(event.data, {
            "action": "accept", "content": {"answer": ["前端", "后端"]},
        })

    result = await engine._ask_user(
        publish, question="选择实现范围", options=["前端", "后端"], multiple=True,
    )
    field = published[0].data["requested_schema"]["properties"]["answer"]
    assert field["type"] == "array"
    assert [choice["const"] for choice in field["items"]["anyOf"]] == ["前端", "后端"]
    # 问题只由 message 承载；字段不得重复携带，否则交互卡片会把同一文本渲染两次。
    assert published[0].data["message"] == "选择实现范围"
    assert "description" not in field
    assert result == {"answer": ["前端", "后端"]}


@pytest.mark.anyio
@pytest.mark.parametrize("engine_id,config", [
    ("codex", {"approval_policy": "full-auto"}),
    ("codex_sdk", {"approval_mode": "auto_review"}),
    ("codex_sdk", {"approval_mode": ""}),
    ("claude_agent_sdk", {"permission_mode": "auto"}),
])
async def test_native_auto_keeps_requests_escalated_by_engine(engine_id, config):
    from engines.core.registry import _ALL_ENGINES
    from engines.core.permissions import encode_permission_selection
    engine = InteractionEngine()
    engine.PERMISSION_POLICY = _ALL_ENGINES[engine_id].PERMISSION_POLICY
    engine._runtime_permission_mode = encode_permission_selection(engine_id, config)
    engine.configure_interaction_policy(config)
    queue = asyncio.Queue()
    event = permission_request(interaction_id="native-auto", session_id="s", tool_call={},
        options=[{"option_id": "deny", "kind": "reject_once", "name": "拒绝"}])
    pending = asyncio.create_task(engine.request_interaction(event, queue.put))
    await asyncio.wait_for(queue.get(), 1)
    assert not pending.done()
    await engine.respond_interaction(event.data, {"outcome": {"option_id": "deny"}})
    await asyncio.wait_for(pending, 1)
