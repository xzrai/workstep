"""ACP 运行中插入消息收敛到 AcpEngineBase（默认等整轮结束，opt-in 打断重发）。

- 基类 ``AcpEngineBase.LIVE_INTERRUPT_ON_MESSAGE`` 默认为 ``False``：不发
  ``session/cancel``，等当前轮自然结束后再发插入消息，且在新 prompt 之前
  发射 ``live_message(delivered)``。
- OpenCode / Antigravity / CodeBuddy 显式声明 ``LIVE_INTERRUPT_ON_MESSAGE = True``：
  运行中收到插入消息即 ``session/cancel`` 打断本轮，``cancelled`` 且队列非空时
  不收尾，先发 ``live_message(delivered)`` 切段再同会话重发；cancel 失败则回退
  等待当前轮结束。
- CodeBuddy 额外声明 ``LIVE_CANCEL_COOLDOWN_SECONDS``，跨越 CLI 500ms cancel barrier。
"""

import asyncio
from contextlib import asynccontextmanager
import time
from types import SimpleNamespace

import pytest

import acp
from engines.antigravity import AntigravityEngine
from engines.core.acp_base import AcpEngineBase
from engines.core.base import ProviderRuntimeConfig
from engines.core.events import InternalEvent
from engines.codebuddy import CodeBuddyEngine
from engines.codebuddy import quota as codebuddy_quota
from engines.opencode import OpencodeEngine


class _OpencodeProbe(OpencodeEngine):
    """去副作用的 opencode：不写权限配置文件，不碰 runtime。"""

    def get_command(self):
        # 单元测试通过 fake ACP client 驱动，不依赖宿主是否安装 OpenCode。
        return ["opencode", "acp"]

    def project_skill_env(self, cwd: str):
        return {}

    async def set_permission_mode(self, mode: str) -> None:
        return None

    def runtime_permission_mode(self):
        return None

    def resolve_provider_runtime(self, provider_id="", model=None, protocol=None):
        return ProviderRuntimeConfig()

    def _validate_session_inputs(self, init_resp, add_dirs, mcp_servers):
        return None

    def _acp_prompt_blocks(self, prompt, images=None):
        return []


class _FakeClient:
    """首轮 prompt 等 cancel，第二轮正常结束；记录调用与 cancel。"""

    def __init__(self):
        self.prompts: list[list] = []
        self.cancels: list[str] = []
        self.cancel_event = asyncio.Event()
        self.wait_for_cancel = True

    async def initialize(self, **kwargs):
        return SimpleNamespace(protocol_version=acp.PROTOCOL_VERSION)

    async def new_session(self, **kwargs):
        return SimpleNamespace(session_id="sess-1")

    async def cancel(self, session_id: str, **kwargs):
        self.cancels.append(session_id)
        self.cancel_event.set()

    async def prompt(self, session_id: str, prompt: list, **kwargs):
        self.prompts.append(list(prompt))
        if self.wait_for_cancel and len(self.prompts) == 1:
            await asyncio.wait_for(self.cancel_event.wait(), timeout=10)
            return SimpleNamespace(stop_reason="cancelled")
        return SimpleNamespace(stop_reason="end_turn")


def _install_fake(monkeypatch, client):
    @asynccontextmanager
    async def _spawn(handler, *args, **kwargs):
        client.handler = handler
        yield client, SimpleNamespace()

    monkeypatch.setattr(acp, "spawn_agent_process", _spawn)


def _block_text(block) -> str:
    text = getattr(block, "text", None)
    if isinstance(text, str):
        return text
    content = getattr(block, "content", None)
    if isinstance(content, dict):
        return str(content.get("text") or "")
    return str(block)


@pytest.mark.asyncio
async def test_opencode_delivers_before_replacement_reply_and_handles_repeated_insert(monkeypatch):
    engine = _OpencodeProbe()
    client = _FakeClient()
    _install_fake(monkeypatch, client)
    monkeypatch.setattr(engine, "_map_notification", lambda event: event)
    queue = asyncio.Queue()
    queue.put_nowait(("live-1", "第二个问题"))
    replacement_started = asyncio.Event()
    second_cancelled = asyncio.Event()

    async def prompt(session_id, prompt, **kwargs):
        client.prompts.append(list(prompt))
        number = len(client.prompts)
        await client.handler.updates.put(InternalEvent(
            "agent_message_chunk", {"content": {"text": f"回复{number}"}},
        ))
        if number == 1:
            await client.cancel_event.wait()
            return SimpleNamespace(stop_reason="cancelled")
        if number == 2:
            replacement_started.set()
            await second_cancelled.wait()
            return SimpleNamespace(stop_reason="cancelled")
        return SimpleNamespace(stop_reason="end_turn")

    async def cancel(session_id, **kwargs):
        client.cancels.append(session_id)
        if len(client.cancels) == 1:
            client.cancel_event.set()
        else:
            second_cancelled.set()

    client.prompt = prompt
    client.cancel = cancel

    async def insert_again():
        await replacement_started.wait()
        queue.put_nowait(("live-2", "第三个问题"))

    inserting = asyncio.create_task(insert_again())
    events = []
    try:
        async with asyncio.timeout(3):
            async for event in engine.spawn(prompt="第一个问题", cwd="/tmp", live_message_queue=queue):
                events.append(event)
    finally:
        inserting.cancel()
        await asyncio.gather(inserting, return_exceptions=True)

    ordered = [
        event.data["content"]["text"] if event.type == "agent_message_chunk"
        else event.data["message_id"]
        for event in events if event.type in {"agent_message_chunk", "live_message"}
    ]
    assert ordered == ["回复1", "live-1", "回复2", "live-2", "回复3"]
    assert client.cancels == ["sess-1", "sess-1"]


@pytest.mark.asyncio
async def test_opencode_cancels_and_reprompts_on_live_message(monkeypatch):
    engine = _OpencodeProbe()
    client = _FakeClient()
    _install_fake(monkeypatch, client)
    queue: asyncio.Queue = asyncio.Queue()
    queue.put_nowait(("live-1", "新消息打断上一轮"))

    events = []
    async for event in engine.spawn(
        prompt="第一轮问题", cwd="/tmp", live_message_queue=queue,
    ):
        events.append(event)

    assert client.cancels == ["sess-1"]
    assert len(client.prompts) == 2
    assert any(
        "新消息打断上一轮" in _block_text(block)
        for block in client.prompts[1]
    ), client.prompts
    delivered = [
        event for event in events
        if event.type == "live_message"
        and event.data.get("message_id") == "live-1"
        and event.data.get("status") == "delivered"
    ]
    assert delivered, [event.to_dict() for event in events]
    assert not any(
        event.type == "status" and event.data.get("status") == "stopped"
        for event in events
    )
    assert events[-1].type == "status" and events[-1].data.get("status") == "done"


@pytest.mark.asyncio
async def test_opencode_falls_back_to_waiting_when_cancel_fails(monkeypatch):
    engine = _OpencodeProbe()
    client = _FakeClient()

    async def _boom(session_id: str, **kwargs):
        client.cancels.append(session_id)
        raise RuntimeError("agent 不支持 session/cancel")

    client.cancel = _boom  # type: ignore[method-assign]
    client.wait_for_cancel = False
    original_prompt = client.prompt

    async def slow_prompt(**kwargs):
        if not client.prompts:
            await asyncio.sleep(0.15)
        return await original_prompt(**kwargs)

    client.prompt = slow_prompt
    _install_fake(monkeypatch, client)
    queue: asyncio.Queue = asyncio.Queue()
    queue.put_nowait(("live-1", "等整轮结束再说"))

    events = []
    async for event in engine.spawn(
        prompt="第一轮问题", cwd="/tmp", live_message_queue=queue,
    ):
        events.append(event)

    assert len(client.prompts) == 2
    assert client.cancels == ["sess-1"]
    delivered = [
        event for event in events
        if event.type == "live_message"
        and event.data.get("message_id") == "live-1"
        and event.data.get("status") == "delivered"
    ]
    assert delivered


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_reason", ["cancelled", "max_tokens", "max_turn_requests", "refusal"])
async def test_opencode_replacement_prompt_preserves_terminal_reason(monkeypatch, stop_reason):
    engine = _OpencodeProbe()
    client = _FakeClient()
    _install_fake(monkeypatch, client)
    original_prompt = client.prompt

    async def prompt(**kwargs):
        response = await original_prompt(**kwargs)
        if len(client.prompts) == 2:
            return SimpleNamespace(stop_reason=stop_reason)
        return response

    client.prompt = prompt
    queue = asyncio.Queue()
    queue.put_nowait(("live-1", "新问题"))
    events = [event async for event in engine.spawn(
        prompt="原问题", cwd="/tmp", live_message_queue=queue,
    )]
    if stop_reason == "cancelled":
        assert events[-1].type == "status"
        assert events[-1].data["status"] == "stopped"
    else:
        assert events[-1].type == "error"
        assert events[-1].data["stop_reason"] == stop_reason
    assert not any(e.type == "status" and e.data.get("status") == "done" for e in events)


class _WaitingAcpProbe(AcpEngineBase):
    ENGINE_ID = "waiting_acp_probe"
    COMMAND = ["waiting-acp"]

    @staticmethod
    def resolve_binary():
        return "waiting-acp"

    @staticmethod
    def is_installed():
        return True

    @staticmethod
    def get_version():
        return "1.0.0"

    def get_command(self):
        return list(self.COMMAND)

    def project_skill_env(self, cwd: str):
        return {}

    def resolve_provider_runtime(self, provider_id="", model=None, protocol=None):
        return ProviderRuntimeConfig()

    def _validate_session_inputs(self, init_resp, add_dirs, mcp_servers):
        return None

    def _acp_prompt_blocks(self, prompt, images=None):
        return []


class _AntigravityProbe(AntigravityEngine):
    def get_command(self):
        return ["agy", "acp"]

    def project_skill_env(self, cwd: str):
        return {}

    def get_config_values(self):
        return {"permission_mode": "default", "thinking_effort": ""}

    def resolve_provider_runtime(self, provider_id="", model=None, protocol=None):
        return ProviderRuntimeConfig()

    def _validate_session_inputs(self, init_resp, add_dirs, mcp_servers):
        return None

    def _acp_prompt_blocks(self, prompt, images=None):
        return []


class _CodeBuddyProbe(CodeBuddyEngine):
    def get_command(self):
        return ["codebuddy", "--acp"]

    def project_skill_env(self, cwd: str):
        return {}

    def resolve_provider_runtime(self, provider_id="", model=None, protocol=None):
        return ProviderRuntimeConfig()

    def _validate_session_inputs(self, init_resp, add_dirs, mcp_servers):
        return None

    def _acp_prompt_blocks(self, prompt, images=None):
        return []


class _ConfigOptionClient(_FakeClient):
    async def set_config_option(self, **kwargs):
        return SimpleNamespace()


@pytest.mark.asyncio
async def test_codebuddy_live_message_cancels_waits_barrier_and_delivers_before_reply(monkeypatch):
    async def no_env():
        return {}

    monkeypatch.setattr(codebuddy_quota, "execution_env", no_env)
    assert CodeBuddyEngine.LIVE_INTERRUPT_ON_MESSAGE is True
    assert CodeBuddyEngine.LIVE_CANCEL_COOLDOWN_SECONDS >= 0.55

    engine = _CodeBuddyProbe()
    # 加速单测，同时保留真实 barrier 门槛校验（0.08s 屏障 vs 0.12s 冷却）。
    monkeypatch.setattr(engine, "LIVE_CANCEL_COOLDOWN_SECONDS", 0.12)
    client = _ConfigOptionClient()
    _install_fake(monkeypatch, client)
    monkeypatch.setattr(engine, "_map_notification", lambda event: event)

    cancel_at: list[float] = []
    barrier_seconds = 0.08

    async def cancel(session_id: str, **kwargs):
        client.cancels.append(session_id)
        cancel_at.append(time.monotonic())
        client.cancel_event.set()

    async def prompt(session_id: str, prompt: list, **kwargs):
        client.prompts.append(list(prompt))
        number = len(client.prompts)
        if number == 1:
            await client.handler.updates.put(InternalEvent(
                "agent_message_chunk", {"content": {"text": "回复1"}},
            ))
            await asyncio.wait_for(client.cancel_event.wait(), timeout=5)
            return SimpleNamespace(stop_reason="cancelled")
        # 复现 CodeBuddy CLI 的 cancel barrier：冷却不足直接短路返回 cancelled。
        if cancel_at and (time.monotonic() - cancel_at[-1]) < barrier_seconds:
            return SimpleNamespace(stop_reason="cancelled")
        await client.handler.updates.put(InternalEvent(
            "agent_message_chunk", {"content": {"text": f"回复{number}"}},
        ))
        return SimpleNamespace(stop_reason="end_turn")

    client.cancel = cancel  # type: ignore[method-assign]
    client.prompt = prompt  # type: ignore[method-assign]

    queue = asyncio.Queue()
    queue.put_nowait(("live-1", "新消息打断上一轮"))
    events = [event async for event in engine.spawn(
        prompt="原问题", cwd="/tmp", live_message_queue=queue,
    )]

    assert client.cancels == ["sess-1"]
    assert len(client.prompts) == 2
    assert any("新消息打断上一轮" in _block_text(block) for block in client.prompts[1])
    ordered = [
        event.data["content"]["text"] if event.type == "agent_message_chunk"
        else event.data["message_id"]
        for event in events if event.type in {"agent_message_chunk", "live_message"}
    ]
    assert ordered == ["回复1", "live-1", "回复2"]
    assert not any(
        event.type == "status" and event.data.get("status") == "stopped"
        for event in events
    )
    assert events[-1].type == "status" and events[-1].data.get("status") == "done"


@pytest.mark.asyncio
async def test_antigravity_cancels_and_delivers_before_replacement_reply(monkeypatch):
    assert AntigravityEngine.LIVE_INTERRUPT_ON_MESSAGE is True
    engine = _AntigravityProbe()
    client = _ConfigOptionClient()
    _install_fake(monkeypatch, client)
    monkeypatch.setattr(engine, "_map_notification", lambda event: event)

    async def prompt(session_id: str, prompt: list, **kwargs):
        client.prompts.append(list(prompt))
        number = len(client.prompts)
        await client.handler.updates.put(InternalEvent(
            "agent_message_chunk", {"content": {"text": f"回复{number}"}},
        ))
        if number == 1:
            await asyncio.wait_for(client.cancel_event.wait(), timeout=5)
            return SimpleNamespace(stop_reason="cancelled")
        return SimpleNamespace(stop_reason="end_turn")

    client.prompt = prompt  # type: ignore[method-assign]
    queue = asyncio.Queue()
    queue.put_nowait(("live-1", "打断反重力"))
    events = [event async for event in engine.spawn(
        prompt="原问题", cwd="/tmp", live_message_queue=queue,
    )]

    assert client.cancels == ["sess-1"]
    ordered = [
        event.data["content"]["text"] if event.type == "agent_message_chunk"
        else event.data["message_id"]
        for event in events if event.type in {"agent_message_chunk", "live_message"}
    ]
    assert ordered == ["回复1", "live-1", "回复2"]
    assert events[-1].type == "status" and events[-1].data.get("status") == "done"


@pytest.mark.asyncio
async def test_acp_base_default_waits_without_cancel_and_delivers_before_reply(monkeypatch):
    """未启用打断的 ACP 引擎走基类默认：绝不发 cancel，等整轮结束后先发 delivered 再追发。"""
    assert AcpEngineBase.LIVE_INTERRUPT_ON_MESSAGE is False
    engine = _WaitingAcpProbe()
    client = _FakeClient()
    client.wait_for_cancel = False

    async def prompt(session_id: str, prompt: list, **kwargs):
        client.prompts.append(list(prompt))
        number = len(client.prompts)
        if number == 1:
            await asyncio.sleep(0.15)
        await client.handler.updates.put(InternalEvent(
            "agent_message_chunk", {"content": {"text": f"回复{number}"}},
        ))
        return SimpleNamespace(stop_reason="end_turn")

    client.prompt = prompt  # type: ignore[method-assign]
    _install_fake(monkeypatch, client)
    monkeypatch.setattr(engine, "_map_notification", lambda event: event)

    queue = asyncio.Queue()
    queue.put_nowait(("live-1", "等整轮结束再追发"))
    events = [event async for event in engine.spawn(
        prompt="第一轮", cwd="/tmp", live_message_queue=queue,
    )]

    assert client.cancels == []
    assert len(client.prompts) == 2
    ordered = [
        event.data["content"]["text"] if event.type == "agent_message_chunk"
        else event.data["message_id"]
        for event in events if event.type in {"agent_message_chunk", "live_message"}
    ]
    assert ordered == ["回复1", "live-1", "回复2"]
    assert events[-1].type == "status" and events[-1].data.get("status") == "done"


@pytest.mark.asyncio
async def test_acp_base_default_stops_on_cancelled_without_consuming_queue(monkeypatch):
    """未启用打断时，若首轮返回 cancelled，直接 stopped，不消费插入队列。"""
    engine = _WaitingAcpProbe()
    client = _FakeClient()

    async def prompt(session_id: str, prompt: list, **kwargs):
        client.prompts.append(list(prompt))
        return SimpleNamespace(stop_reason="cancelled")

    client.prompt = prompt  # type: ignore[method-assign]
    _install_fake(monkeypatch, client)

    queue = asyncio.Queue()
    queue.put_nowait(("live-1", "不应被发送"))
    events = [event async for event in engine.spawn(
        prompt="第一轮", cwd="/tmp", live_message_queue=queue,
    )]

    assert client.cancels == []
    assert len(client.prompts) == 1
    assert events[-1].type == "status" and events[-1].data.get("status") == "stopped"
    assert not queue.empty()
