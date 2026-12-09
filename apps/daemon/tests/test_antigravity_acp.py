from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from engines.antigravity import AntigravityEngine


@pytest.mark.parametrize("input_tokens,cache_read,cache_write", [
    (22_290, 2_235_308, 0),
    (300, 120, 150),
    (300, 0, 0),
])
def test_prompt_usage_keeps_antigravity_cached_input_separate(input_tokens, cache_read, cache_write):
    from acp import schema

    total = input_tokens + cache_read + cache_write + 1_767
    response = schema.PromptResponse(stopReason="end_turn", usage=schema.Usage(
        inputTokens=input_tokens, outputTokens=1_767, totalTokens=total,
        cachedReadTokens=cache_read, cachedWriteTokens=cache_write, thoughtTokens=984,
    ))
    event = AntigravityEngine()._map_prompt_response_usage(response)

    assert event.data["cache_input_included"] is False
    assert event.data["input_tokens"] == input_tokens
    assert event.data["cache_read_input_tokens"] == cache_read
    assert event.data["cache_creation_input_tokens"] == cache_write
    assert event.data["total_tokens"] == total
    assert event.data["thought_tokens"] == 984


def test_prompt_usage_cache_rate_uses_all_input_in_statistics():
    import json
    from acp import schema
    from services.usage_accounting import parse_usage

    event = AntigravityEngine()._map_prompt_response_usage(schema.PromptResponse(
        stopReason="end_turn",
        usage=schema.Usage(inputTokens=22_290, outputTokens=1_767,
                           totalTokens=2_259_365, cachedReadTokens=2_235_308),
    ))
    usage = parse_usage(json.dumps(event.data), "antigravity")
    assert usage["cache_input_included"] is False
    rate = usage["cache_read_tokens"] / (
        usage["input_tokens"] + usage["cache_read_tokens"] + usage["cache_write_tokens"]
    )
    assert round(rate * 100, 2) == 99.01


def test_prompt_usage_without_usage_is_not_fabricated():
    from acp import schema

    assert AntigravityEngine()._map_prompt_response_usage(
        schema.PromptResponse(stopReason="end_turn")
    ) is None


def test_only_native_antigravity_engine_is_registered():
    from engines.core.registry import list_all_engines
    engines = list_all_engines()
    assert engines["antigravity"] is AntigravityEngine
    assert "antigravity_sdk" not in engines
    assert AntigravityEngine.RUNTIME_PACKAGE.kind == "native"
    assert AntigravityEngine.install_command() is None


def test_native_auth_has_no_key_gate(monkeypatch, tmp_path):
    binary = tmp_path / "agy"
    binary.write_text("fixture")
    monkeypatch.setattr(AntigravityEngine, "resolve_binary", staticmethod(lambda: str(binary)))
    engine = AntigravityEngine()
    assert engine.get_command() == [str(binary), "acp"]
    assert engine.is_configured()
    assert engine._is_acp_native
    assert [field.key for field in engine.config_schema()] == ['permission_mode', 'thinking_effort']
    assert engine.supported_provider_protocols() == set()
    assert engine.supports_process_reuse
    assert engine.supports_thinking_effort
    assert engine.supports_live_step_message
    assert engine.supports_vision
    assert engine.supports_tool_approval
    assert engine.supports_manual_compaction
    assert not engine.supports_session_fork


def test_default_cli_location_and_override(monkeypatch, tmp_path):
    import engines.antigravity.engine as module
    monkeypatch.setattr(module.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(module.shutil, "which", lambda _: None)
    monkeypatch.delenv("ANTIGRAVITY_BIN", raising=False)
    binary = tmp_path / ".local" / "bin" / "agy"
    binary.parent.mkdir(parents=True)
    binary.write_text("fixture")
    monkeypatch.setattr(AntigravityEngine, "_binary_override", None)
    assert AntigravityEngine.resolve_binary() == str(binary)
    monkeypatch.setattr(AntigravityEngine, "_binary_override", str(tmp_path / "missing"))
    assert AntigravityEngine.resolve_binary() is None


@pytest.mark.asyncio
async def test_native_account_models_come_from_acp_and_keep_host_environment(monkeypatch):
    monkeypatch.setattr(AntigravityEngine, "resolve_binary", staticmethod(lambda: "/fixture/agy"))
    monkeypatch.setenv("ANTIGRAVITY_HOST_FIXTURE", "preserved")
    class Client:
        async def initialize(self, **kwargs): return SimpleNamespace()
        async def new_session(self, **kwargs):
            return SimpleNamespace(config_options=[SimpleNamespace(id="model", options=[
                SimpleNamespace(value="native-account-model", name="Account model", description=None)])])
    @asynccontextmanager
    async def process(handler, *cmd, **kwargs):
        assert cmd == ("/fixture/agy", "acp")
        assert kwargs["env"]["ANTIGRAVITY_HOST_FIXTURE"] == "preserved"
        yield Client(), object()
    monkeypatch.setattr("engines.core.acp_base.acp.spawn_agent_process", process)
    models = await AntigravityEngine().list_models("/tmp")
    assert [m.id for m in models] == ["native-account-model"]


@pytest.mark.asyncio
async def test_permission_setting_requires_confirmation_and_uses_native_flag(monkeypatch):
    from engines.core.permissions import encode_permission_selection
    import engines.antigravity.engine as module
    values = {}
    monkeypatch.setattr(module.config_store, 'get', lambda key, default=None: values.get(key, default))
    monkeypatch.setattr(module.config_store, 'set', lambda key, value: values.__setitem__(key, value))
    monkeypatch.setattr(AntigravityEngine, 'resolve_binary', staticmethod(lambda: '/managed/agy'))
    engine = AntigravityEngine()
    assert engine.get_command() == ['/managed/agy', 'acp']
    assert engine.runtime_permission_decision() is None
    with pytest.raises(ValueError, match='confirmation'):
        await engine.save_config_values({'permission_mode':'bypassPermissions'})
    assert values == {}
    await engine.save_config_values({'permission_mode':'bypassPermissions'}, confirmed={'permission_mode':True})
    assert engine.get_command() == ['/managed/agy', 'acp', '--dangerously-skip-permissions']
    assert engine.runtime_permission_decision() is True
    await engine.set_permission_mode(encode_permission_selection('antigravity', {'permission_mode':'default'}))
    assert engine.get_command() == ['/managed/agy', 'acp']
    assert engine.runtime_permission_decision() is None
    await engine.set_permission_mode('danger-full-access')
    assert engine.get_command()[-1] == '--dangerously-skip-permissions'
    with pytest.raises(ValueError):
        await engine.save_config_values({'permission_mode':'not-a-mode'})


@pytest.mark.asyncio
async def test_step_permission_override_reaches_command_and_does_not_leak(monkeypatch):
    from engines.core.acp_base import AcpEngineBase
    from engines.core.events import InternalEvent
    import engines.antigravity.engine as module
    monkeypatch.setattr(module.config_store, 'get', lambda key, default=None: 'default')
    monkeypatch.setattr(AntigravityEngine, 'resolve_binary', staticmethod(lambda: '/managed/agy'))
    seen = []
    async def capture(self, *args, **kwargs):
        seen.append((self.get_command(), self.runtime_permission_decision()))
        yield InternalEvent(type='status', data={'status':'done'})
    monkeypatch.setattr(AcpEngineBase, 'spawn', capture)
    engine = AntigravityEngine()
    async for _ in engine.spawn('hello', '/tmp', config_overrides={'permission_mode':'bypassPermissions'}):
        pass
    assert seen == [(['/managed/agy', 'acp', '--dangerously-skip-permissions'], True)]
    assert engine.get_command() == ['/managed/agy', 'acp']
    assert engine.runtime_permission_decision() is None
    await engine.set_permission_mode('danger-full-access')
    async for _ in engine.spawn('hello', '/tmp', config_overrides={'permission_mode':'default'}):
        pass
    assert seen[-1] == (['/managed/agy', 'acp'], None)
    assert engine.get_command()[-1] == '--dangerously-skip-permissions'


@pytest.mark.asyncio
async def test_slow_command_configuration_does_not_block_model_discovery(monkeypatch):
    import asyncio
    import threading
    import time
    started, finished = threading.Event(), threading.Event()
    def slow_command(self):
        started.set()
        time.sleep(.2)
        finished.set()
        return []
    monkeypatch.setattr(AntigravityEngine, 'get_command', slow_command)
    request = asyncio.create_task(AntigravityEngine().list_models('/tmp'))
    while not started.is_set():
        await asyncio.sleep(0)
    await asyncio.sleep(.01)
    assert not finished.is_set()
    assert await request == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["auto", "accept-edits", "plan"])
async def test_native_modes_keep_approval_bridge_and_plan_toggle(monkeypatch, mode):
    from engines.core.acp_base import AcpEngineBase
    from engines.core.events import InternalEvent
    from engines.core.permissions import encode_permission_selection
    import engines.antigravity.engine as module
    values = {}
    monkeypatch.setattr(module.config_store, 'get', lambda key, default=None: values.get(key, default))
    monkeypatch.setattr(module.config_store, 'set', lambda key, value: values.__setitem__(key, value))
    monkeypatch.setattr(AntigravityEngine, 'resolve_binary', staticmethod(lambda: '/managed/agy'))
    engine = AntigravityEngine()
    assert engine.supports_plan_mode
    assert {o.value for o in engine.config_schema()[0].options} >= {'auto', 'accept-edits', 'plan'}
    await engine.save_config_values({'permission_mode': mode})
    await engine.set_permission_mode(encode_permission_selection('antigravity', {'permission_mode':mode}))
    calls = []
    class Client:
        async def set_config_option(self, **kwargs):
            calls.append(kwargs)
    async def capture(self, *args, **kwargs):
        assert self.get_command() == ['/managed/agy', 'acp']
        assert self.runtime_permission_decision() is None
        await self._configure_session_mode(Client(), 'session', kwargs.get('plan_mode'))
        yield InternalEvent(type='status', data={'status':'done'})
    monkeypatch.setattr(AcpEngineBase, 'spawn', capture)
    for plan in [None, True, False]:
        async for _ in engine.spawn('hello', '/tmp', plan_mode=plan):
            pass
    assert [c['value'] for c in calls] == [mode, 'plan', 'default' if mode == 'plan' else mode]
    assert all(c['config_id'] == 'mode' and c['session_id'] == 'session' for c in calls)


@pytest.mark.asyncio
async def test_plan_downgrades_full_access_and_restores_it(monkeypatch):
    from engines.core.acp_base import AcpEngineBase
    from engines.core.events import InternalEvent
    import engines.antigravity.engine as module
    monkeypatch.setattr(module.config_store, 'get', lambda key, default=None: 'bypassPermissions')
    monkeypatch.setattr(AntigravityEngine, 'resolve_binary', staticmethod(lambda: '/managed/agy'))
    seen = []
    async def capture(self, *args, **kwargs):
        seen.append((self.get_command(), self.runtime_permission_decision()))
        yield InternalEvent(type='status', data={'status':'done'})
    monkeypatch.setattr(AcpEngineBase, 'spawn', capture)
    engine = AntigravityEngine()
    for plan in [True, False]:
        async for _ in engine.spawn('hello', '/tmp', plan_mode=plan):
            pass
    assert seen == [(['/managed/agy', 'acp'], None), (['/managed/agy', 'acp', '--dangerously-skip-permissions'], True)]


@pytest.mark.asyncio
async def test_thinking_effort_config_persists_and_resolves_for_assistants(monkeypatch):
    import engines.antigravity.engine as module
    values = {}
    monkeypatch.setattr(module.config_store, 'get', lambda key, default=None: values.get(key, default))
    monkeypatch.setattr(module.config_store, 'set', lambda key, value: values.__setitem__(key, value))
    engine = AntigravityEngine()
    assert engine.get_config_values()['thinking_effort'] == ''
    await engine.save_config_values({'thinking_effort': 'high'})
    assert engine.get_config_values()['thinking_effort'] == 'high'
    assert module.config_store.get_engine_thinking_effort('antigravity') == 'high'
    await engine.save_config_values({'thinking_effort': 'auto'})
    assert engine.get_config_values()['thinking_effort'] == ''
    assert module.config_store.get_engine_thinking_effort('antigravity') == ''
    await engine.save_config_values({'thinking_effort': 'xhigh'})
    assert engine.get_config_values()['thinking_effort'] == 'xhigh'
    await engine.save_config_values({}, clear={'thinking_effort': True})
    assert engine.get_config_values()['thinking_effort'] == ''
    with pytest.raises(ValueError, match='thinking effort'):
        await engine.save_config_values({'thinking_effort': 'ultra'})


@pytest.mark.asyncio
async def test_list_models_populates_per_model_thought_levels(monkeypatch):
    monkeypatch.setattr(AntigravityEngine, "resolve_binary", staticmethod(lambda: "/fixture/agy"))
    levels_by_model = {
        "gemini-4-neon": ["low", "medium", "high", "xhigh"],
        "claude-sonnet-5-5": ["low", "medium", "high"],
        "gpt-oss-120b-medium": None,
    }
    closed = []

    def tl_option(levels):
        if levels is None:
            return []
        return [SimpleNamespace(id="thought_level", options=[SimpleNamespace(value=v, name=v) for v in levels])]

    class Client:
        async def initialize(self, **kwargs):
            return SimpleNamespace()

        async def new_session(self, **kwargs):
            return SimpleNamespace(
                session_id="s-models",
                config_options=[
                    SimpleNamespace(
                        id="model",
                        options=[
                            SimpleNamespace(value=mid, name=mid, description=None)
                            for mid in levels_by_model
                        ],
                    ),
                    *tl_option(["low", "medium", "high", "xhigh"]),
                ],
            )

        async def set_config_option(self, *, config_id, session_id, value):
            assert config_id == "model" and session_id == "s-models"
            return SimpleNamespace(config_options=tl_option(levels_by_model[value]))

        async def close_session(self, *, session_id):
            closed.append(session_id)

    @asynccontextmanager
    async def process(handler, *cmd, **kwargs):
        yield Client(), object()

    monkeypatch.setattr("engines.core.acp_base.acp.spawn_agent_process", process)
    models = await AntigravityEngine().list_models("/tmp")
    assert {m.id: m.supported_reasoning_efforts for m in models} == levels_by_model
    assert closed == ["s-models"]


@pytest.mark.asyncio
async def test_configure_session_thinking_effort_uses_thought_level_and_clamps():
    engine = AntigravityEngine()
    engine._active_permission_config = {"permission_mode": "default", "thinking_effort": "medium"}
    calls = []

    class Client:
        async def set_config_option(self, **kwargs):
            calls.append(kwargs)

    four_levels = [SimpleNamespace(id="thought_level", options=[SimpleNamespace(value=v) for v in ("low", "medium", "high", "xhigh")])]
    three_levels = [SimpleNamespace(id="thought_level", options=[SimpleNamespace(value=v) for v in ("low", "medium", "high")])]
    no_levels = [SimpleNamespace(id="model", options=[])]

    await engine._configure_session_thinking_effort(Client(), "s1", None, four_levels)
    await engine._configure_session_thinking_effort(Client(), "s1", "auto", four_levels)
    await engine._configure_session_thinking_effort(Client(), "s1", "minimal", four_levels)
    await engine._configure_session_thinking_effort(Client(), "s1", "xhigh", three_levels)
    await engine._configure_session_thinking_effort(Client(), "s1", "high", no_levels)
    assert [(c["config_id"], c["value"]) for c in calls] == [
        ("thought_level", "medium"),
        ("thought_level", "low"),
        ("thought_level", "high"),
    ]


def test_antigravity_maps_invoke_subagent_and_update_steps_events():
    from acp import schema

    engine = AntigravityEngine()
    start = engine.normalize_event(engine._map_notification(schema.ToolCallStart(
        sessionUpdate="tool_call",
        toolCallId="sub-1",
        title="Run invoke_subagent",
        kind="other",
        status="in_progress",
        rawInput={"TypeName": "research", "Role": "Quick Checker", "Prompt": "Inspect repo", "Model": "flash_lite"},
    )))
    assert start is not None and start.type == "subagent"
    assert start.data["task_id"] == "sub-1"
    assert start.data["status"] == "running"
    assert start.data["stage"] == "started"
    assert start.data["agent_name"] == "Quick Checker"
    assert start.data["task_type"] == "research"
    assert start.data["prompt"] == "Inspect repo"

    done = engine.normalize_event(engine._map_notification(schema.ToolCallProgress(
        sessionUpdate="tool_call_update",
        toolCallId="sub-1",
        status="completed",
        rawOutput="All checks passed",
    )))
    assert done is not None and done.type == "subagent"
    assert done.data["task_id"] == "sub-1"
    assert done.data["status"] == "completed"
    assert done.data["stage"] == "notification"
    assert done.data["agent_name"] == "Quick Checker"
    assert done.data["prompt"] == "Inspect repo"
    assert done.data["result"] == "All checks passed"

    plan = engine.normalize_event(engine._map_notification(schema.ToolCallStart(
        sessionUpdate="tool_call",
        toolCallId="plan-1",
        title="Run update_steps",
        kind="other",
        status="in_progress",
        rawInput={"steps": [
            {"title": "Check config", "status": "done"},
            {"title": "Wire events", "status": "in_progress"},
            {"title": "Run tests", "status": "pending"},
        ]},
    )))
    assert plan is not None and plan.type == "plan"
    assert plan.data["entries"] == [
        {"content": "Check config", "priority": "medium", "status": "completed"},
        {"content": "Wire events", "priority": "medium", "status": "in_progress"},
        {"content": "Run tests", "priority": "medium", "status": "pending"},
    ]


@pytest.mark.parametrize("raw_text,expected", [
    (
        "\n⚠ Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 3h4m13s.\n",
        "Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 3h4m13s.",
    ),
    (
        "\n⚠ Third-party quota reached. Please switch to Gemini models or upgrade your subscription to increase your limits. Resets in 47m27s.\n",
        "Third-party quota reached. Please switch to Gemini models or upgrade your subscription to increase your limits. Resets in 47m27s.",
    ),
    (
        "⚠ Model quota exceeded. Resets in 10m.",
        "Model quota exceeded. Resets in 10m.",
    ),
])
def test_antigravity_maps_inline_quota_warning_chunks_to_error_events(raw_text, expected):
    from acp import schema

    engine = AntigravityEngine()
    event = engine._map_notification(schema.AgentMessageChunk(
        sessionUpdate="agent_message_chunk",
        content=schema.TextContentBlock(type="text", text=raw_text),
    ))
    assert event is not None
    assert event.type == "error"
    assert event.data["message"] == expected


@pytest.mark.parametrize("normal_text", [
    " ⚠",
    " ⚠️",
    "\n⚠ 注意：请先备份数据库\n",
    "已完成代码修改，日志中出现过 Individual quota reached 报错。",
    "\n⚠ Individual quota reached.\n第二行正文\n",
])
def test_antigravity_keeps_normal_warning_prose_as_message_chunks(normal_text):
    from acp import schema

    engine = AntigravityEngine()
    event = engine._map_notification(schema.AgentMessageChunk(
        sessionUpdate="agent_message_chunk",
        content=schema.TextContentBlock(type="text", text=normal_text),
    ))
    assert event is not None
    assert event.type == "agent_message_chunk"
    assert event.data["content"]["text"] == normal_text


def test_antigravity_skips_immediate_retry_for_quota_errors():
    engine = AntigravityEngine()
    assert engine._execution_retry_delays(
        "Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 3h4m13s."
    ) == ()
    assert engine._execution_retry_delays(
        "Third-party quota reached. Please switch to Gemini models or upgrade your subscription to increase your limits. Resets in 47m27s."
    ) == ()
    assert engine._execution_retry_delays("Verification Required") == ()
    assert engine._execution_retry_delays(
        "Verification Required: Verify your account to continue.\nhttps://accounts.google.com/v3/signin/continue?plt=abc"
    ) == ()
    assert engine._execution_retry_delays("transient transport failure") == (0,)


@pytest.mark.parametrize("raw_text,expected", [
    ("\n⚠ Verification Required\n", "Verification Required"),
    ("⚠ Verification Required", "Verification Required"),
    ("\n⚠ Verify your account to continue.\n", "Verify your account to continue."),
])
def test_antigravity_maps_inline_verification_warning_to_error_event(raw_text, expected):
    from acp import schema

    engine = AntigravityEngine()
    event = engine._map_notification(schema.AgentMessageChunk(
        sessionUpdate="agent_message_chunk",
        content=schema.TextContentBlock(type="text", text=raw_text),
    ))
    assert event is not None
    assert event.type == "error"
    assert event.data["message"] == expected


def _write_agy_conversation_db(db_path: Path, steps: list[tuple[int, int, bytes]]) -> None:
    import sqlite3

    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE steps ("
            "idx integer PRIMARY KEY, "
            "step_type integer NOT NULL DEFAULT 0, "
            "status integer NOT NULL DEFAULT 3, "
            "step_payload blob)"
        )
        conn.executemany(
            "INSERT INTO steps (idx, step_type, status, step_payload) VALUES (?, ?, 3, ?)",
            steps,
        )
        conn.commit()
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_antigravity_spawn_attaches_verification_url_from_conversation_db_off_loop(
    monkeypatch, tmp_path
):
    import asyncio
    import json
    import time
    from contextlib import asynccontextmanager
    from acp import schema
    from engines.antigravity import engine as agy_module
    from engines.core.base import ProviderRuntimeConfig

    session_id = "23e2f5b4-6f70-4b58-b617-2fa79b97d606"
    gemini_dir = tmp_path / "isolated" / ".gemini"
    db_path = gemini_dir / "antigravity-cli" / "conversations" / f"{session_id}.db"
    verify_url = (
        "https://accounts.google.com/v3/signin/continue"
        "?plt=TOKEN123&continue=https://developers.google.com/gemini-code-assist/auth/auth_success_gemini"
        "&sarp=1&scc=1&flowName=GlifWebSignIn&authuser"
    )
    raw_http_json = json.dumps({
        "error": {
            "code": 403,
            "message": "Verify your account to continue.",
            "status": "PERMISSION_DENIED",
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                    "reason": "VALIDATION_REQUIRED",
                    "domain": "cloudcode-pa.googleapis.com",
                    "metadata": {
                        "validation_error_message": "Verify your account to continue.",
                        "validation_learn_more_url": "https://support.google.com/accounts?p=al_alert",
                        "validation_url": verify_url,
                        "validation_url_link_text": "Verify your account",
                    },
                }
            ],
        }
    }).replace("&", "\\u0026")
    payload = b"\x0a\x15Verification Required" + b"HTTP 403 Forbidden\n" + raw_http_json.encode("utf-8")
    _write_agy_conversation_db(db_path, [
        (0, 14, b"user message"),
        (1, 17, payload),
    ])

    engine = AntigravityEngine()
    monkeypatch.setattr(engine, "get_command", lambda: ["/usr/bin/agy", "acp"])
    monkeypatch.setattr(engine, "project_skill_env", lambda cwd: {})
    monkeypatch.setattr(engine, "get_permission_mode", lambda: "default")
    monkeypatch.setattr(engine, "_permission_config", lambda overrides=None: {
        "permission_mode": "default", "thinking_effort": "",
    })
    monkeypatch.setattr(
        engine,
        "resolve_provider_runtime",
        lambda provider_id="", model=None: ProviderRuntimeConfig(
            provider_id="prov-1",
            model=model,
            env={"HOME": str(tmp_path / "isolated"), "GEMINI_HOME": str(gemini_dir)},
            engine_config=("--gemini-dir", str(gemini_dir), "--app-data-dir", "antigravity-cli"),
        ),
    )

    class FakeClient:
        def __init__(self, handler):
            self.handler = handler
            self.success = True

        async def initialize(self, **kwargs):
            return SimpleNamespace(agent_capabilities=SimpleNamespace(prompt_capabilities=None))

        async def new_session(self, **kwargs):
            return SimpleNamespace(session_id=session_id, config_options=[])

        async def set_config_option(self, **kwargs):
            return SimpleNamespace(config_options=[])

        async def prompt(self, **kwargs):
            await self.handler.updates.put(schema.AgentMessageChunk(
                sessionUpdate="agent_message_chunk",
                content=schema.TextContentBlock(type="text", text="\n⚠ Verification Required\n"),
            ))
            return SimpleNamespace(stop_reason="end_turn", usage=None)

    created_client = {}

    @asynccontextmanager
    async def fake_pooled_process(eng, handler, cmd, **kwargs):
        eng._handler = handler
        client = FakeClient(handler)
        created_client["client"] = client
        yield client, object()

    monkeypatch.setattr("engines.core.acp_reuse.pooled_acp_process", fake_pooled_process)

    # Slow I/O canary: DB read must execute off the event loop so concurrent coroutines stay responsive.
    orig_read = agy_module._read_antigravity_verification_detail

    def slow_read(path):
        time.sleep(0.12)
        return orig_read(path)

    monkeypatch.setattr(agy_module, "_read_antigravity_verification_detail", slow_read)

    ticks = 0
    done_flag = False

    async def canary():
        nonlocal ticks
        while not done_flag:
            ticks += 1
            await asyncio.sleep(0.01)

    canary_task = asyncio.create_task(canary())
    events = []
    try:
        async for ev in engine.spawn(prompt="hi", cwd=str(tmp_path)):
            events.append(ev)
    finally:
        done_flag = True
        await canary_task

    assert ticks >= 5, f"event loop blocked during verification DB read (ticks={ticks})"
    assert created_client["client"].success is False
    error_events = [ev for ev in events if ev.type == "error"]
    assert len(error_events) == 1
    assert verify_url in error_events[0].data["message"]
    assert "Verify your account to continue." in error_events[0].data["message"]
    assert not any(ev.type == "status" and ev.data.get("status") == "done" for ev in events)
    assert not any(ev.type == "agent_message_chunk" for ev in events)


def test_antigravity_verification_url_extraction_edge_cases(tmp_path):
    from engines.antigravity.engine import (
        _antigravity_conversation_db_path,
        _enrich_verification_message,
        _extract_verification_detail_from_payload,
        _read_antigravity_verification_detail,
    )

    # Reject unsafe / non-Google URLs, prefer validation_url over learn_more_url, support appeal_url & Help fallback.
    unsafe_payload = (
        '{"error":{"details":[{"@type":"type.googleapis.com/google.rpc.ErrorInfo",'
        '"reason":"VALIDATION_REQUIRED","metadata":{'
        '"validation_url":"javascript:alert(1)",'
        '"validation_learn_more_url":"https://support.google.com/accounts?p=al_alert",'
        '"appeal_url":"https://accounts.google.com/appeal?id=42"}}]}}'
    ).encode("utf-8")
    assert _extract_verification_detail_from_payload(unsafe_payload) == (
        "https://accounts.google.com/appeal?id=42",
        None,
    )

    non_google_payload = (
        '{"error":{"details":[{"@type":"type.googleapis.com/google.rpc.ErrorInfo",'
        '"reason":"VALIDATION_REQUIRED","metadata":{"validation_url":"https://evil.example.com/phish"}}]}}'
    ).encode("utf-8")
    assert _extract_verification_detail_from_payload(non_google_payload) == (None, None)

    help_only_payload = (
        '{"@type":"type.googleapis.com/google.rpc.Help","links":['
        '{"description":"Learn more","url":"https://support.google.com/accounts?p=al_alert"},'
        '{"description":"Verify your account","url":"https://accounts.google.com/v3/signin/continue?plt=xyz"}'
        ']}'
    ).encode("utf-8")
    assert _extract_verification_detail_from_payload(help_only_payload) == (
        "https://accounts.google.com/v3/signin/continue?plt=xyz",
        None,
    )

    # Latest error step is NOT verification -> must not reuse older verification URL.
    db_path = tmp_path / "conv.db"
    _write_agy_conversation_db(db_path, [
        (1, 17, help_only_payload),
        (4, 17, b'{"error":{"code":400,"status":"FAILED_PRECONDITION","message":"location"}}'),
    ])
    assert _read_antigravity_verification_detail(db_path) == (None, None)

    # Already contains URL -> keep unchanged.
    already = "Verification Required: https://accounts.google.com/v3/signin/continue?plt=existing"
    assert _enrich_verification_message(already, "https://accounts.google.com/other", "msg") == already

    # Path resolution rejects traversal and honors --gemini-dir / HOME.
    assert _antigravity_conversation_db_path("../escape", ["agy", "acp"], {"HOME": str(tmp_path)}) is None
    assert _antigravity_conversation_db_path("sid-1", ["agy", "acp"], {"HOME": str(tmp_path)}) == (
        tmp_path / ".gemini" / "antigravity-cli" / "conversations" / "sid-1.db"
    )
    assert _antigravity_conversation_db_path(
        "sid-2",
        ["agy", "acp", "--gemini-dir", str(tmp_path / "custom-gem"), "--app-data-dir", "custom-app"],
        {"HOME": str(tmp_path)},
    ) == (tmp_path / "custom-gem" / "custom-app" / "conversations" / "sid-2.db")
