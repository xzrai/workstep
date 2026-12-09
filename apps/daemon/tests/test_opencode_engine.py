"""OpencodeEngine（ACP 原生）单元测试。"""

import asyncio
import json
import os
import struct
import threading
from unittest import mock

import pytest

from engines.opencode import OpencodeEngine


@pytest.fixture(autouse=True)
def _clean_config(monkeypatch, tmp_path):
    """隔离 WorkStep 管理的权限配置文件。"""
    monkeypatch.setattr(
        "engines.opencode.engine._managed_config_path",
        lambda: str(tmp_path / "opencode.json"),
    )
    monkeypatch.setattr("engines.opencode.engine._GLOBAL_CONFIG_PATH", str(tmp_path / "missing.json"))


@pytest.mark.parametrize("input_tokens,cache_read,cache_write", [
    (322, 59_505, 0), (300, 120, 150), (300, 0, 0),
])
def test_prompt_usage_keeps_cached_input_separate(input_tokens, cache_read, cache_write):
    from acp import schema
    from services.usage_accounting import parse_usage

    total = input_tokens + cache_read + cache_write + 375
    response = schema.PromptResponse(stopReason="end_turn", usage=schema.Usage(
        inputTokens=input_tokens, outputTokens=375, totalTokens=total,
        cachedReadTokens=cache_read, cachedWriteTokens=cache_write,
    ))
    event = OpencodeEngine()._map_prompt_response_usage(response)
    usage = parse_usage(json.dumps(event.data), "opencode")
    assert usage["cache_input_included"] is False
    assert usage["input_tokens"] == input_tokens
    assert usage["cache_read_tokens"] == cache_read
    assert usage["cache_write_tokens"] == cache_write
    assert usage["total_tokens"] == total


def test_prompt_response_without_usage():
    from acp import schema

    assert OpencodeEngine()._map_prompt_response_usage(
        schema.PromptResponse(stopReason="end_turn")
    ) is None


def test_registry_discovery():
    from engines.core.registry import list_all_engines

    assert list_all_engines()["opencode"] is OpencodeEngine


def test_resolve_binary_priority(monkeypatch):
    monkeypatch.setenv("OPENCODE_BIN", "/nonexistent/opencode")
    with mock.patch("shutil.which", return_value=None):
        assert OpencodeEngine.resolve_binary() is None
    monkeypatch.setenv("OPENCODE_BIN", "/usr/local/bin/opencode-fake")
    with mock.patch("os.path.isfile", return_value=True):
        assert OpencodeEngine.resolve_binary() == "/usr/local/bin/opencode-fake"
    monkeypatch.delenv("OPENCODE_BIN")
    with mock.patch("shutil.which", return_value="/opt/opencode"):
        assert OpencodeEngine.resolve_binary() == "/opt/opencode"


def test_is_installed_and_version_without_binary(monkeypatch):
    monkeypatch.delenv("OPENCODE_BIN", raising=False)
    with mock.patch("shutil.which", return_value=None), \
         mock.patch("os.path.isfile", return_value=False):
        assert OpencodeEngine.is_installed() is False
        assert OpencodeEngine.get_version() is None


def _windows_executable(path, *, subsystem=3, magic=0x20B):
    data = bytearray(256)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 128)
    data[128:132] = b"PE\0\0"
    struct.pack_into("<H", data, 152, magic)
    struct.pack_into("<H", data, 220, subsystem)
    path.write_bytes(data)
    return str(path)


@pytest.mark.parametrize("magic", [0x10B, 0x20B])
def test_windows_cli_executable_is_accepted(monkeypatch, tmp_path, magic):
    binary = _windows_executable(tmp_path / "opencode.exe", magic=magic)
    monkeypatch.setenv("OPENCODE_BIN", binary)
    with mock.patch("engines.opencode.engine.sys.platform", "win32"):
        assert OpencodeEngine.resolve_binary() == binary


@pytest.mark.parametrize("source", ["override", "env", "path"])
def test_windows_desktop_is_never_launched_for_version(monkeypatch, tmp_path, source):
    binary = _windows_executable(tmp_path / "opencode.exe", subsystem=2)
    monkeypatch.delenv("OPENCODE_BIN", raising=False)
    monkeypatch.setattr(OpencodeEngine, "get_binary_override", staticmethod(
        lambda: binary if source == "override" else None
    ))
    if source == "env":
        monkeypatch.setenv("OPENCODE_BIN", binary)
    with mock.patch("engines.opencode.engine.sys.platform", "win32"), \
         mock.patch("shutil.which", return_value=binary), \
         mock.patch("subprocess.run") as run:
        assert OpencodeEngine.resolve_binary() is None
        assert OpencodeEngine.is_installed() is False
        assert OpencodeEngine.get_version() is None
        assert OpencodeEngine().get_command() == []
        run.assert_not_called()


def test_windows_path_skips_desktop_to_find_cli(monkeypatch, tmp_path):
    desktop = _windows_executable(tmp_path / "desktop.exe", subsystem=2)
    cli = _windows_executable(tmp_path / "cli.exe")
    monkeypatch.delenv("OPENCODE_BIN", raising=False)
    with mock.patch("engines.opencode.engine.sys.platform", "win32"), \
         mock.patch("os.get_exec_path", return_value=["desktop", "cli"]), \
         mock.patch("shutil.which", side_effect=lambda name, path=None:
                    cli if path == "cli" else desktop):
        assert OpencodeEngine.resolve_binary() == cli


def test_windows_invalid_executable_is_not_probed(monkeypatch, tmp_path):
    binary = tmp_path / "opencode.exe"
    binary.write_bytes(b"MZ")
    monkeypatch.setenv("OPENCODE_BIN", str(binary))
    with mock.patch("engines.opencode.engine.sys.platform", "win32"), \
         mock.patch("subprocess.run") as run:
        assert OpencodeEngine.get_version() is None
        run.assert_not_called()


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
def test_version_probe_hides_windows_console(platform):
    with mock.patch("engines.opencode.engine.sys.platform", platform), \
         mock.patch.object(OpencodeEngine, "resolve_binary", return_value="opencode"), \
         mock.patch("subprocess.CREATE_NO_WINDOW", 0x08000000, create=True), \
         mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout="1.2.3\n")) as run:
        assert OpencodeEngine.get_version() == "1.2.3"
        assert run.call_args.args[0] == ["opencode", "--version"]
        assert run.call_args.kwargs.get("creationflags", 0) == (
            0x08000000 if platform == "win32" else 0
        )


@pytest.mark.anyio
async def test_model_catalog_slow_binary_inspection_keeps_loop_responsive(monkeypatch):
    entered = threading.Event()
    release = threading.Event()

    def inspect():
        entered.set()
        assert release.wait(1)
        return None

    monkeypatch.setattr(OpencodeEngine, "resolve_binary", staticmethod(inspect))
    task = asyncio.create_task(OpencodeEngine().list_models("/tmp"))
    try:
        for _ in range(100):
            if entered.is_set():
                break
            await asyncio.sleep(0.005)
        assert entered.is_set()
        assert not task.done()
    finally:
        release.set()
        result = await task
    assert result == []


def test_get_command_uses_acp_subcommand(monkeypatch):
    with mock.patch.object(OpencodeEngine, "resolve_binary", return_value="/opt/opencode"):
        assert OpencodeEngine().get_command() == ["/opt/opencode", "acp"]
    with mock.patch.object(OpencodeEngine, "resolve_binary", return_value=None):
        assert OpencodeEngine().get_command() == []
        # 无二进制时非 ACP 原生（安全降级）
        assert OpencodeEngine()._is_acp_native is False


def test_permission_mode_always_ask():
    assert OpencodeEngine().get_permission_mode() == "ask"


@pytest.mark.parametrize(
    ("stored", "bridge", "file_mode"),
    [
        ("ask", "ask", "ask"),
        ("allow", "auto", "allow"),
        ("deny", "read-only", "deny"),
    ],
)
def test_permission_mode_translated_for_approval_bridge(monkeypatch, stored, bridge, file_mode):
    """引擎配置 allow/deny 必须翻译成审批桥懂的词汇，否则漏网的
    request_permission 会被一律拒绝（已设 allow 仍报权限不足）。"""
    monkeypatch.setattr(
        "engines.opencode.engine.config_store.get_opencode_config",
        lambda: {"permission_mode": stored},
    )
    engine = OpencodeEngine()
    assert engine.get_permission_mode() == bridge
    # OPENCODE_CONFIG 文件仍用 opencode 原生词汇。
    env = engine.project_skill_env("/tmp/some-project")
    data = json.loads(open(env["OPENCODE_CONFIG"], encoding="utf-8").read())
    assert data["permission"]["edit"] == file_mode
    assert data["permission"]["bash"] == file_mode


@pytest.mark.anyio
async def test_allow_mode_auto_approves_bridge_permission():
    """桥接层词汇 auto 必须自动放行（allow 翻译的目标）。"""
    from acp import schema

    from engines.core.acp_streaming_client import ACPStreamingClient

    client = ACPStreamingClient("auto")
    tool_call = schema.ToolCall(
        toolCallId="call-1", title="bash", kind="execute", rawInput={},
    )
    options = [
        schema.PermissionOption(optionId="allow-once", name="Allow", kind="allow_once"),
        schema.PermissionOption(optionId="reject", name="Reject", kind="reject_once"),
    ]
    response = await client.request_permission("ses-1", tool_call, options)
    assert response.outcome.outcome == "selected"
    assert response.outcome.option_id == "allow-once"


def test_project_skill_env_injects_permission_config():
    engine = OpencodeEngine()
    env = engine.project_skill_env("/tmp/some-project")
    assert "OPENCODE_CONFIG" in env
    data = json.loads(open(env["OPENCODE_CONFIG"], encoding="utf-8").read())
    assert data["permission"]["edit"] == "ask"
    assert data["permission"]["bash"] == "ask"


def test_permission_config_merges_global(monkeypatch, tmp_path):
    global_cfg = tmp_path / "global.json"
    global_cfg.write_text(
        json.dumps({"provider": {"x": {"name": "X"}}, "$schema": "s"}),
        encoding="utf-8",
    )
    monkeypatch.setattr("engines.opencode.engine._GLOBAL_CONFIG_PATH", str(global_cfg))
    env = OpencodeEngine().project_skill_env("/tmp/p")
    data = json.loads(open(env["OPENCODE_CONFIG"], encoding="utf-8").read())
    assert data["provider"] == {"x": {"name": "X"}}  # 保留用户配置
    assert data["permission"]["edit"] == "ask"  # 覆盖权限


def test_capabilities_honest(monkeypatch):
    engine = OpencodeEngine()
    monkeypatch.setattr(engine, "get_command", lambda: ["opencode", "acp"])
    assert engine.supports_resume is True
    assert engine.supports_tool_approval is True
    assert engine.supports_vision is True
    assert engine.supports_thinking_effort is False
    assert "openai_chat_completions" in engine.supported_provider_protocols()


def test_runtime_package():
    assert OpencodeEngine.RUNTIME_PACKAGE.name == "opencode-ai"
    assert OpencodeEngine.RUNTIME_PACKAGE.kind == "npm"


def test_build_provider_runtime_env():
    provider = {
        "id": "p1",
        "api_key": "sk-test",
        "protocol_base_urls": {"openai_chat_completions": "http://127.0.0.1:9/v1"},
    }
    rt = OpencodeEngine().build_provider_runtime(provider, "model-x", "openai_chat_completions")
    assert rt.env["OPENAI_BASE_URL"] == "http://127.0.0.1:9/v1"
    assert rt.env["OPENAI_API_KEY"] == "sk-test"


@pytest.mark.anyio
async def test_model_catalog_reads_large_acp_response_after_notification(monkeypatch):
    class Stdin:
        def __init__(self):
            self.writes = []

        def write(self, payload):
            self.writes.append(json.loads(payload))

        async def drain(self):
            pass

    class Process:
        def __init__(self):
            self.stdin = Stdin()
            self.stdout = asyncio.StreamReader(limit=65536)
            for payload in (
                {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": 1}},
                {"jsonrpc": "2.0", "method": "session/update", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "result": {"configOptions": [{
                    "id": "model", "name": "Models", "options": [
                        {"value": "large", "name": "Large", "extra": "x" * 70000},
                    ],
                }]}},
            ):
                self.stdout.feed_data((json.dumps(payload) + "\n").encode())
            self.stdout.feed_eof()

        def kill(self):
            pass

        async def wait(self):
            pass

    process = Process()

    async def spawn(*args, **kwargs):
        return process

    monkeypatch.setattr("engines.opencode.engine.asyncio.create_subprocess_exec", spawn)
    monkeypatch.setattr(OpencodeEngine, "resolve_binary", staticmethod(lambda: "/bin/opencode"))
    models = await OpencodeEngine().list_models("/tmp")
    assert [(model.id, model.label) for model in models] == [("large", "Large")]
    assert [item["method"] for item in process.stdin.writes] == ["initialize", "session/new"]


def test_permission_config_write_failure_stops_spawn(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "engines.opencode.engine._managed_config_path", lambda: str(tmp_path / "missing" / "config.json")
    )
    monkeypatch.setattr("engines.opencode.engine.os.makedirs", mock.Mock(side_effect=OSError("readonly")))
    with pytest.raises(RuntimeError, match='permission configuration'):
        OpencodeEngine().project_skill_env("/tmp")


@pytest.mark.anyio
async def test_resume_prefers_resume_over_load_to_avoid_replay(monkeypatch):
    """续轮必须走 session/resume 而非 session/load。

    opencode 的 session/load 会把整段历史当实时 update 重播，
    旧正文混入新回复；resume 实测恢复上下文且不重播。
    """
    from contextlib import asynccontextmanager

    from acp import schema

    class Client:
        loaded = False
        resumed = False
        prompts = 0

        async def initialize(self, **kwargs):
            return schema.InitializeResponse(
                protocolVersion=1,
                agentCapabilities=schema.AgentCapabilities(
                    loadSession=True,
                    sessionCapabilities=schema.SessionCapabilities(
                        resume=schema.SessionResumeCapabilities(),
                    ),
                ),
            )

        async def load_session(self, **kwargs):
            self.loaded = True
            return object()

        async def resume_session(self, **kwargs):
            self.resumed = True
            return object()

        async def set_config_option(self, **kwargs):
            return None

        async def prompt(self, *, prompt, **kwargs):
            self.prompts += 1
            return type("Response", (), {"usage": None, "stop_reason": "end_turn"})()

    client = Client()

    @asynccontextmanager
    async def fake_spawn(*args, **kwargs):
        yield client, object()

    monkeypatch.setattr("engines.core.acp_base.acp.spawn_agent_process", fake_spawn)
    engine = OpencodeEngine()
    monkeypatch.setattr(engine, "get_command", lambda: ["opencode", "acp"])
    events = [event async for event in engine.spawn(
        "你是谁", "/tmp", session_id="ses_old",
    )]

    assert client.resumed is True
    assert client.loaded is False
    assert client.prompts == 1
    # fake 未推送任何 chunk 会触发空轮保护，只断言没有其它错误。
    assert not [
        event for event in events
        if event.type == "error" and not event.data.get("empty_turn")
    ]
