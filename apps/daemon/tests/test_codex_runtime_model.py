import asyncio
import json
import time

from engines.codex_runtime_model import runtime_model_event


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
    import engines.codex_runtime_model as module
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
