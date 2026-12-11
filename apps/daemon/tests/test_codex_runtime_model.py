import asyncio
import json
import time

from engines.codex.runtime_model import runtime_model_event


async def test_native_model_can_require_exact_turn_identity(tmp_path):
    sid = '12345678-1234-4234-9234-123456789abc'
    folder = tmp_path / 'sessions'
    folder.mkdir()
    path = folder / f'rollout-{sid}.jsonl'
    def row(turn_id, model):
        return json.dumps({'type': 'turn_context', 'timestamp': '2026-12-04T00:00:00Z',
                           'payload': {'turn_id': turn_id, 'model': model}}) + '\n'
    # Timestamp alone cannot distinguish a recent previous turn from this one.
    path.write_text(row('previous', 'stale-model') + row('current', 'actual-model')
                    + row('neighbor', 'other-model'))
    assert (await runtime_model_event(sid, 0, str(tmp_path), turn_id='current')).data == {'model': 'actual-model'}
    assert await runtime_model_event(sid, 0, str(tmp_path), turn_id='missing') is None


async def test_native_model_is_thread_scoped_new_turn_only_and_nonblocking(tmp_path, monkeypatch):
    sid = '12345678-1234-4234-9234-123456789abc'
    folder = tmp_path / 'sessions' / '2026' / '12' / '01'
    folder.mkdir(parents=True)
    file = folder / f'rollout-{sid}.jsonl'
    def context(model, stamp):
        return json.dumps({'type':'turn_context','timestamp':stamp,'payload':{'model':model}})+'\n'
    file.write_text(context('old-model','2026-12-01T00:00:00Z')+context('native-real-model','2026-12-01T01:00:00Z'))
    event = await runtime_model_event(sid, 1796086800, str(tmp_path))
    assert event.type == 'session_info_update'
    assert event.data == {'model':'native-real-model'}
    assert await runtime_model_event(sid, 9999999999, str(tmp_path)) is None
    assert await runtime_model_event('other-thread', 0, str(tmp_path)) is None
    # Missing or partial native records must not invent a configured model.
    file.write_text('partial')
    assert await runtime_model_event(sid, 0, str(tmp_path)) is None
    import engines.codex.runtime_model as module
    original = module._read_model
    def slow(*args):
        time.sleep(.12)
        return original(*args)
    monkeypatch.setattr(module, '_read_model', slow)
    task = asyncio.create_task(runtime_model_event(sid, 0, str(tmp_path)))
    start = asyncio.get_running_loop().time()
    await asyncio.sleep(.02)
    assert asyncio.get_running_loop().time()-start < .09
    await task


async def test_cli_parser_emits_native_model_for_the_current_thread(tmp_path):
    from types import SimpleNamespace
    from engines.codex import CodexEngine

    sid = "12345678-1234-4234-9234-123456789abc"
    folder = tmp_path / "sessions"
    folder.mkdir()
    (folder / f"rollout-{sid}.jsonl").write_text(json.dumps({
        "type": "turn_context", "timestamp": "2026-12-01T01:00:00Z",
        "payload": {"model": "native-real-model"},
    }) + "\n")
    stream = asyncio.StreamReader()
    for event in [{"type": "thread.started", "thread_id": sid}, {"type": "turn.started"}]:
        stream.feed_data((json.dumps(event) + "\n").encode())
    stream.feed_eof()
    engine = CodexEngine()
    engine._process = SimpleNamespace(stdout=stream)
    events = [event async for event in engine._parse_stdout(model_since=1796086800, codex_home=str(tmp_path))]
    assert any(event.type == "session_info_update" and event.data == {"model": "native-real-model"} for event in events)


async def test_codex_cli_detects_rollout_and_item_compaction_without_blocking(tmp_path, monkeypatch):
    from engines.codex import CodexEngine
    from engines.codex.runtime_model import rollout_size, runtime_compaction_event

    engine = CodexEngine()
    item_event = engine._map_event({
        "type": "item.completed",
        "item": {"id": "cmp-1", "type": "context_compaction", "summary": "保留关键上下文"},
    })
    assert item_event is not None and item_event.type == "compacted"
    assert item_event.data == {"summary": "保留关键上下文"}

    payload_event = engine._map_event({
        "type": "event_msg",
        "payload": {"type": "context_compacted"},
    })
    assert payload_event is not None and payload_event.type == "compacted"

    sid = "12345678-1234-4234-9234-123456789def"
    folder = tmp_path / "sessions" / "2026" / "12" / "03"
    folder.mkdir(parents=True)
    rollout = folder / f"rollout-{sid}.jsonl"
    rollout.write_text(json.dumps({"type": "compacted", "timestamp": "2026-12-03T01:00:00Z"}) + "\n")

    before = await rollout_size(sid, str(tmp_path))
    assert before > 0
    # Old compaction before this turn must NOT trigger a new compacted event.
    assert await runtime_compaction_event(sid, str(tmp_path), after_offset=before) is None

    # Appending a new compacted record during the turn MUST emit compacted.
    with rollout.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"type": "compacted", "timestamp": "2026-12-03T02:00:00Z"}) + "\n")
    detected = await runtime_compaction_event(sid, str(tmp_path), after_offset=before)
    assert detected is not None and detected.type == "compacted"

    # Verify non-blocking execution via asyncio.to_thread.
    import engines.codex.runtime_model as module
    original = module._read_compaction
    def slow(*args, **kwargs):
        time.sleep(0.12)
        return original(*args, **kwargs)
    monkeypatch.setattr(module, "_read_compaction", slow)
    task = asyncio.create_task(runtime_compaction_event(sid, str(tmp_path), after_offset=before))
    start = asyncio.get_running_loop().time()
    await asyncio.sleep(0.02)
    assert asyncio.get_running_loop().time() - start < 0.09
    assert (await task).type == "compacted"


async def test_codex_spawn_emits_rollout_compaction_once_without_duplicating_stdout(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from engines.codex import CodexEngine

    sid = "12345678-1234-4234-9234-123456789abc"
    folder = tmp_path / "sessions" / "2026" / "12" / "03"
    folder.mkdir(parents=True)
    rollout = folder / f"rollout-{sid}.jsonl"
    rollout.write_text(json.dumps({"type": "compacted", "timestamp": "2026-12-03T01:00:00Z"}) + "\n")

    class FakeStdin:
        def write(self, _data): pass
        async def drain(self): pass
        def close(self): pass

    class FakeStderr:
        async def read(self, _n=-1): return b""

    def make_process(stdout_events, *, append_rollout_compaction=False):
        stdout = asyncio.StreamReader()
        for item in stdout_events:
            stdout.feed_data((json.dumps(item) + "\n").encode())
        stdout.feed_eof()

        async def wait():
            if append_rollout_compaction:
                with rollout.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps({"type": "compacted", "timestamp": "2026-12-03T02:00:00Z"}) + "\n")
            return 0

        return SimpleNamespace(stdin=FakeStdin(), stdout=stdout, stderr=FakeStderr(), wait=wait)

    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(CodexEngine, "resolve_binary", staticmethod(lambda: "/fake/codex"))

    # Case 1: stdout omits both thread.started and compaction on resume, rollout appends compacted -> spawn yields 1 compacted event.
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec",
        lambda *_a, **_kw: asyncio.sleep(0, result=make_process([
            {"type": "turn.started"},
            {"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "ok"}},
            {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}},
        ], append_rollout_compaction=True)),
    )
    events = [e async for e in CodexEngine().spawn(prompt="hi", cwd=str(tmp_path), session_id=sid)]
    assert [e.type for e in events].count("compacted") == 1

    # Case 2: stdout already emits compaction AND rollout appends one -> spawn still yields only 1 compacted event.
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec",
        lambda *_a, **_kw: asyncio.sleep(0, result=make_process([
            {"type": "thread.started", "thread_id": sid},
            {"type": "item.completed", "item": {"id": "c1", "type": "context_compaction"}},
            {"type": "item.completed", "item": {"id": "m2", "type": "agent_message", "text": "ok"}},
            {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}},
        ], append_rollout_compaction=True)),
    )
    events_dedup = [e async for e in CodexEngine().spawn(prompt="hi", cwd=str(tmp_path), session_id=sid)]
    assert [e.type for e in events_dedup].count("compacted") == 1
