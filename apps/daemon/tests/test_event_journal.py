"""Turn event journal behavior through its public interface."""

import asyncio
import json
import time
import tracemalloc

import pytest

from agent_assistants.event_journal import TurnEventJournal
from engines.core.agui import to_agui_events


@pytest.mark.parametrize("operation", ["start", "record", "finish", "snapshot", "timeline"])
def test_large_journal_operations_do_not_hold_full_tool_output(tmp_path, operation):
    journal = TurnEventJournal()
    ref = journal.start(tmp_path, "large", "message")
    journal.close()
    with (tmp_path / ref.relative_path).open("w", encoding="utf-8") as handle:
        for seq in range(1, 1025):
            event = {"type": "tool_call_update", "seq": seq, "data": {
                "tool_call_id": str(seq), "status": "completed", "kind": "execute",
                "raw_output": "x" * 8192,
            }}
            handle.write(json.dumps(event) + "\n")
    journal = TurnEventJournal()
    operations = {
        "start": lambda: journal.start(tmp_path, "large", "message"),
        "record": lambda: journal.record(ref, {"type": "status"}),
        "finish": lambda: journal.finish(ref),
        "snapshot": lambda: journal.snapshot(ref),
        "timeline": lambda: journal.timeline(ref, cursor=500, limit=10),
    }
    try:
        tracemalloc.start()
        operations[operation]()
        _, peak = tracemalloc.get_traced_memory()
        assert peak < 4 * 1024 * 1024
    finally:
        tracemalloc.stop()
        journal.close()


def test_journal_legacy_order_missing_sequences_and_early_response(tmp_path):
    journal = TurnEventJournal()
    ref = journal.start(tmp_path, "legacy", "message")
    journal.close()
    records = [
        {"type": "interaction_response", "seq": 8, "data": {"interaction_id": "answered"}},
        {"type": "interaction_request", "seq": 4, "data": {"interaction_id": "answered"}},
        {"type": "interaction_request", "seq": 5, "data": {"interaction_id": "open", "method": "session/request_permission"}},
        {"type": "interaction_request", "seq": 6, "data": {"interaction_id": "open", "method": "other"}},
        {"type": "status"},
    ]
    (tmp_path / ref.relative_path).write_text(
        "\n".join(json.dumps(event) for event in records) + "\n", encoding="utf-8",
    )
    journal = TurnEventJournal()
    try:
        assert journal.snapshot(ref)["summary"]["last_event_seq"] == 0
        assert journal.timeline(ref, cursor=4, limit=2) == {
            "events": [records[0], records[2]], "event_count": 5,
            "last_event_seq": 5, "next_cursor": 5, "complete": False,
        }
        journal.finish(ref)
        events = journal.timeline(ref)["events"]
        assert len(events) == 5
        assert events[-1]["seq"] == 9
        assert events[-1]["data"] == {
            "interaction_id": "open", "method": "session/request_permission",
            "response": {"outcome": {"outcome": "cancelled"}},
        }
    finally:
        journal.close()


@pytest.mark.parametrize("output_field", ["raw_output", "content"])
def test_live_journal_does_not_keep_large_tool_output_in_file_index(tmp_path, output_field):
    journal = TurnEventJournal(flush_bytes=1)
    ref = journal.start(tmp_path, "live", "message")
    try:
        tracemalloc.start()
        for index in range(128):
            output = str(index) + "x" * 65536
            journal.record(ref, {"type": "tool_call_update", "data": {
                "tool_call_id": str(index), "status": "in_progress", "kind": "execute",
                output_field: output if output_field == "raw_output" else [
                    {"type": "content", "content": {"type": "text", "text": output}},
                ],
            }})
        current, _ = tracemalloc.get_traced_memory()
        assert current < 4 * 1024 * 1024
    finally:
        tracemalloc.stop()
        journal.close()


def test_delete_session_removes_nested_logs_and_indexes_without_recreating_them(tmp_path):
    journal = TurnEventJournal(flush_bytes=10**9)
    ref = journal.start(tmp_path, "session-delete", "message", "engine-session")
    journal.record(ref, {"type": "text", "data": {"text": "buffered"}})
    directory = tmp_path / "event_logs" / "session-delete"
    (directory / "engine-session" / "message.index.json").write_text("{}")
    other = tmp_path / "event_logs" / "other"
    other.mkdir()
    (other / "keep.jsonl").write_text("keep")
    journal.delete_session(tmp_path, "session-delete")
    journal.delete_session(tmp_path, "session-delete")
    journal.close()
    assert not directory.exists()
    assert (other / "keep.jsonl").read_text() == "keep"


@pytest.mark.parametrize("session_id", [".", "..", "../other"])
def test_delete_session_rejects_parent_and_root_segments(tmp_path, session_id):
    journal = TurnEventJournal()
    (tmp_path / "event_logs").mkdir()
    try:
        with pytest.raises(ValueError):
            journal.delete_session(tmp_path, session_id)
        assert (tmp_path / "event_logs").is_dir()
    finally:
        journal.close()


def test_delete_session_does_not_follow_directory_or_nested_symlinks(tmp_path):
    journal = TurnEventJournal()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.jsonl").write_text("keep")
    logs = tmp_path / "event_logs"
    logs.mkdir()
    (logs / "linked").symlink_to(outside, target_is_directory=True)
    nested = logs / "nested"
    nested.mkdir()
    (nested / "link").symlink_to(outside, target_is_directory=True)
    try:
        journal.delete_session(tmp_path, "linked")
        journal.delete_session(tmp_path, "nested")
        assert not (logs / "linked").is_symlink()
        assert not nested.exists()
        assert (outside / "keep.jsonl").read_text() == "keep"
    finally:
        journal.close()


def test_journal_summary_identifies_successful_file_edits_without_loading_details(tmp_path):
    journal = TurnEventJournal()
    ref = journal.start(tmp_path, "session-edits", "message-edits")
    for tool_id, kind, path, status in [
        ("edit", "edit", "src/main.py", "completed"),
        ("read", "read", "read.py", "completed"),
        ("failed", "edit", "failed.py", "failed"),
        ("pending", "edit", "pending.py", "in_progress"),
    ]:
        journal.record(ref, {"type": "tool_call", "data": {
            "tool_call_id": tool_id, "kind": kind, "title": "tool", "raw_input": {"path": path},
        }})
        journal.record(ref, {"type": "tool_call_update", "data": {
            "tool_call_id": tool_id, "status": status, "raw_output": "x" * 100_000,
        }})
    journal.record(ref, {"type": "tool_call", "data": {
        "tool_call_id": "codex", "kind": "edit", "raw_input": {"changes": [
            {"path": "src/main.py", "diff": "large patch"}, {"path": "docs/a.md"},
        ]},
    }})
    journal.record(ref, {"type": "tool_call_update", "data": {"tool_call_id": "codex", "status": "completed"}})
    journal.finish(ref)
    try:
        snapshot = journal.snapshot(ref)
        assert snapshot["summary"]["edited_files"] == ["src/main.py", "docs/a.md"]
        assert "large patch" not in str(snapshot["summary"])
        assert len(str(snapshot["summary"])) < 1000
        assert not snapshot["events"]
    finally:
        journal.close()


async def test_file_edit_summary_snapshot_keeps_slow_storage_off_the_event_loop(tmp_path, monkeypatch):
    journal = TurnEventJournal()
    ref = await journal.astart(tmp_path, "session-edit-slow", "message-edit-slow")
    original = journal._iter_events
    def slow_read(ref):
        time.sleep(0.25)
        return original(ref)
    monkeypatch.setattr(journal, "_iter_events", slow_read)
    started = time.perf_counter()
    snapshot = asyncio.create_task(journal.asnapshot(ref))
    try:
        await asyncio.sleep(0.02)
        assert time.perf_counter() - started < 0.15
        assert (await snapshot)["summary"]["edited_files"] == []
    finally:
        await journal.aclose()


async def test_async_journal_io_does_not_block_the_event_loop(tmp_path, monkeypatch):
    """Slow journal storage must not delay unrelated daemon coroutines."""
    journal = TurnEventJournal()
    original_read = journal._iter_events

    def slow_read(ref):
        time.sleep(0.25)
        return original_read(ref)

    monkeypatch.setattr(journal, "_iter_events", slow_read)
    started = time.perf_counter()

    async def canary():
        await asyncio.sleep(0.02)
        return time.perf_counter() - started

    canary_task = asyncio.create_task(canary())
    ref = await journal.astart(tmp_path, "session-async", "message-async")
    elapsed = await canary_task
    await journal.aclose()

    assert ref.relative_path.endswith("message-async.jsonl")
    assert elapsed < 0.15


async def test_async_journal_preserves_record_order(tmp_path):
    journal = TurnEventJournal()
    ref = await journal.astart(tmp_path, "session-order", "message-order")

    await asyncio.gather(*(
        journal.arecord(ref, {"type": "status", "data": {"index": index}})
        for index in range(20)
    ))
    await journal.afinish(ref)
    timeline = await journal.atimeline(ref)
    await journal.aclose()

    assert [event["data"]["index"] for event in timeline["events"]] == list(range(20))


async def test_concurrent_db_thread_record_during_flush_does_not_lose_events(tmp_path, monkeypatch):
    import threading
    from pathlib import Path

    journal = TurnEventJournal(flush_interval=10)
    ref = await journal.astart(tmp_path, "session-concurrent", "message-concurrent")
    await journal.arecord(ref, {"type": "status", "data": {"index": 1}})
    target = journal.resolve(tmp_path, ref)
    entered, release, record_started = threading.Event(), threading.Event(), threading.Event()
    original = Path.open

    def slow_open(path, mode="r", *args, **kwargs):
        if path == target and mode == "ab" and not entered.is_set():
            entered.set()
            release.wait(2)
        return original(path, mode, *args, **kwargs)

    def record_from_db_thread():
        record_started.set()
        journal.record(ref, {"type": "status", "data": {"index": 2}})

    monkeypatch.setattr(Path, "open", slow_open)
    flush = asyncio.create_task(journal.async_flush(ref))
    record = None
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        record = asyncio.create_task(asyncio.to_thread(record_from_db_thread))
        assert await asyncio.to_thread(record_started.wait, 1)
        await asyncio.sleep(0.02)
    finally:
        release.set()
        await flush
        if record is not None:
            await record
    try:
        timeline = await journal.atimeline(ref)
        assert [event["data"]["index"] for event in timeline["events"]] == [1, 2]
        assert [event["seq"] for event in timeline["events"]] == [1, 2]
    finally:
        await journal.aclose()


def test_journal_recovers_snapshot_without_exposing_thoughts_in_summary(tmp_path):
    journal = TurnEventJournal()
    ref = journal.start(tmp_path, "session-1", "message-1")

    journal.record(ref, {
        "type": "agent_message_chunk",
        "data": {"content": {"text": "部分回复"}},
    })
    journal.record(ref, {
        "type": "agent_thought_chunk",
        "data": {"content": {"text": "很长的思考过程"}},
    })
    journal.record(ref, {
        "type": "tool_call",
        "data": {"tool_call_id": "tool-1", "title": "读取文件"},
    })
    journal.sync(ref, durable=True)

    snapshot = journal.snapshot(ref)
    assert snapshot["content"] == "部分回复"
    assert snapshot["summary"]["thought_characters"] == 7
    assert snapshot["summary"]["tool_count"] == 1
    assert "很长的思考过程" not in str(snapshot["summary"])

    timeline = journal.timeline(ref)
    assert [event["type"] for event in timeline["events"]] == [
        "agent_message_chunk",
        "agent_thought_chunk",
        "tool_call",
    ]
    assert timeline["complete"] is True


def test_async_question_survives_journal_summary_and_agui_replay(tmp_path):
    journal = TurnEventJournal()
    ref = journal.start(tmp_path, "session-question", "message-question")
    journal.record(ref, {
        "type": "async_question",
        "data": {
            "source_item_id": "call-1",
            "questions": [{"title": "处理方式？", "options": ["复制差异块"]}],
        },
    })
    journal.finish(ref)

    summary_events = journal.snapshot(ref)["events"]
    assert len(summary_events) == 1
    mapped = to_agui_events(summary_events[0])
    assert mapped[0]["type"] == "CUSTOM"
    assert mapped[0]["name"] == "workstep.async_question"
    assert mapped[0]["value"]["questions"][0]["options"] == ["复制差异块"]


def test_journal_ignores_an_incomplete_trailing_line(tmp_path):
    journal = TurnEventJournal()
    ref = journal.start(tmp_path, "session-1", "message-1")
    journal.record(ref, {"type": "usage_update", "data": {"used": 10}})
    journal.sync(ref, durable=True)

    path = journal.resolve(tmp_path, ref)
    with path.open("ab") as handle:
        handle.write(b'{"seq":999')

    timeline = journal.timeline(ref)
    assert len(timeline["events"]) == 1
    assert timeline["events"][0]["type"] == "usage_update"


def test_commentary_survives_replay_without_becoming_response_content(tmp_path):
    journal = TurnEventJournal()
    ref = journal.start(tmp_path, "session-phases", "message-phases")
    for phase, item_id, content in [
        ("commentary", "progress-1", "我先定位。"),
        ("commentary", "progress-2", "正在核对。"),
        ("final_answer", "answer", "已完成。"),
    ]:
        journal.record(ref, {
            "type": "agent_message_chunk",
            "data": {"content": {"text": content}, "phase": phase, "source_item_id": item_id},
        })
    journal.finish(ref)
    restored = TurnEventJournal()
    snapshot = restored.snapshot(ref)
    assert snapshot["content"] == "已完成。"
    assert snapshot["summary"]["commentary_characters"] == 10
    assert snapshot["summary"]["commentary_preview"] == [
        {"text": "我先定位。", "complete": True},
        {"text": "正在核对。", "complete": False},
    ]
    assert snapshot["summary"]["thought_characters"] == 0
    replay = [mapped for event in restored.timeline(ref)["events"]
              for mapped in to_agui_events(event)]
    assert [(event.get("phase"), event.get("source_item_id"), event["delta"])
            for event in replay] == [
        ("commentary", "progress-1", "我先定位。"),
        ("commentary", "progress-2", "正在核对。"),
        ("final_answer", "answer", "已完成。"),
    ]


def test_journal_finish_cancels_unanswered_interactions(tmp_path):
    journal = TurnEventJournal()
    ref = journal.start(tmp_path, "session-stop", "message-stop")
    journal.record(ref, {
        "type": "interaction_request",
        "data": {
            "interaction_id": "permission-stop",
            "method": "session/request_permission",
        },
    })

    journal.finish(ref, {"type": "status", "data": {"status": "stopped"}})

    events = journal.timeline(ref)["events"]
    assert [event["type"] for event in events] == [
        "interaction_request",
        "interaction_response",
        "status",
    ]
    assert events[1]["data"] == {
        "interaction_id": "permission-stop",
        "method": "session/request_permission",
        "response": {"outcome": {"outcome": "cancelled"}},
    }


async def test_journal_flushes_a_quiet_tail_after_the_buffer_interval(tmp_path):
    journal = TurnEventJournal(flush_interval=0.01)
    ref = await journal.astart(tmp_path, "session-quiet", "message-quiet")

    await journal.arecord(ref, {"type": "agent_message_chunk", "data": {"content": {"text": "tail"}}})
    await asyncio.sleep(0.03)

    path = journal.resolve(tmp_path, ref)
    assert '"agent_message_chunk"' in path.read_text(encoding="utf-8")
    await journal.aclose()


async def test_slow_scheduled_journal_flush_keeps_event_loop_responsive(tmp_path, monkeypatch):
    import threading

    journal = TurnEventJournal(flush_interval=0.01)
    ref = await journal.astart(tmp_path, "session-timer", "message-timer")
    entered, release = threading.Event(), threading.Event()
    original = journal.sync
    loop_thread = threading.get_ident()
    threads = []

    def slow_sync(*args, **kwargs):
        threads.append(threading.get_ident())
        entered.set()
        release.wait(2)
        return original(*args, **kwargs)

    monkeypatch.setattr(journal, "sync", slow_sync)
    try:
        started = time.monotonic()
        await journal.arecord(ref, {"type": "agent_message_chunk", "data": {"text": "tail"}})
        assert await asyncio.to_thread(entered.wait, 1)
        await asyncio.sleep(0.01)
        assert time.monotonic() - started < 0.5
        assert threads[0] != loop_thread
    finally:
        release.set()
        await journal.aclose()


def test_journal_summary_keeps_first_output_and_elapsed_times(tmp_path):
    journal = TurnEventJournal()
    ref = journal.start(tmp_path, "session-ttft", "message-ttft")

    journal.record(ref, {
        "type": "status",
        "data": {"status": "running"},
        "timestamp": "2026-09-17T00:00:00.000000+00:00",
    })
    journal.record(ref, {
        "type": "agent_thought_chunk",
        "data": {"content": {"text": "thinking"}},
        "timestamp": "2026-09-17T00:00:00.500000+00:00",
    })
    journal.record(ref, {
        "type": "agent_message_chunk",
        "data": {"content": {"text": "answer"}},
        "timestamp": "2026-09-17T00:00:01.000000+00:00",
    })
    journal.record(ref, {
        "type": "status",
        "data": {"status": "done"},
        "timestamp": "2026-09-17T00:00:02.000000+00:00",
    })

    summary = journal.snapshot(ref)["summary"]
    assert summary["first_output_at"] == "2026-09-17T00:00:00.500000+00:00"
    assert summary["elapsed_ms"] == 2000


def test_journal_preserves_last_output_rate_sample_across_tools_and_finish(tmp_path):
    journal = TurnEventJournal()
    ref = journal.start(tmp_path, "rate", "message")
    try:
        for second, kind, text in [
            (0, "agent_message_chunk", "首段"),
            (1, "agent_message_chunk", "中文中文"),
            (2, "agent_thought_chunk", "abcdefgh"),
            (3, "tool_call_update", "x" * 40000),
            (50, "agent_message_chunk", "single batch"),
        ]:
            journal.record(ref, {
                "type": kind,
                "data": {"content": {"text": text}, "raw_output": text},
                "timestamp": f"2026-11-08T00:00:{second:02d}+00:00",
            })
        journal.finish(ref)
        assert journal.snapshot(ref)["summary"]["output_rate_sample"] == {
            "units": 24, "elapsed_ms": 2000,
        }
    finally:
        journal.close()


@pytest.mark.parametrize("texts, expected", [
    (["中" * 100] * 5 + ["中" * 10] * 6, {"units": 1840, "elapsed_ms": 10000}),
    (["a"] * 11, {"units": 10, "elapsed_ms": 10000}),
])
def test_journal_output_sample_uses_segment_without_chunk_rounding(tmp_path, texts, expected):
    journal = TurnEventJournal()
    ref = journal.start(tmp_path, "window", "message")
    try:
        for second, text in enumerate(texts):
            journal.record(ref, {
                "type": "agent_message_chunk",
                "data": {"content": {"text": text}},
                "timestamp": f"2026-11-08T00:00:{second:02d}+00:00",
            })
        assert journal.snapshot(ref)["summary"]["output_rate_sample"] == expected
    finally:
        journal.close()


def test_journal_rate_includes_codex_commentary(tmp_path):
    journal = TurnEventJournal()
    ref = journal.start(tmp_path, "commentary-rate", "message")
    try:
        for second, text in enumerate(["开始", "正在核对", "继续验证"]):
            journal.record(ref, {
                "type": "agent_message_chunk",
                "data": {"content": {"text": text}, "phase": "commentary"},
                "timestamp": f"2026-11-08T00:00:{second:02d}+00:00",
            })
        assert journal.snapshot(ref)["summary"]["output_rate_sample"] == {
            "units": 32, "elapsed_ms": 2000,
        }
    finally:
        journal.close()


def test_first_output_includes_tool_call_but_not_user_or_empty_output(tmp_path):
    journal = TurnEventJournal()
    ref = journal.start(tmp_path, "first-tool", "message")
    try:
        for second, kind, data in [
            (0, "message_started", {}),
            (1, "agent_message_chunk", {"content": {"text": ""}}),
            (2, "user_message_chunk", {"content": {"text": "input"}}),
            (3, "tool_call", {"tool_call_id": "tool", "title": "Bash", "raw_input": {"command": "ls"}}),
            (9, "agent_thought_chunk", {"content": {"text": "thinking"}}),
        ]:
            journal.record(ref, {"type": kind, "data": data,
                "timestamp": f"2026-11-08T00:00:{second:02d}+00:00"})
        assert journal.snapshot(ref)["summary"]["first_output_at"] == "2026-11-08T00:00:03+00:00"
    finally:
        journal.close()


def test_output_rate_sampler_handles_sparse_and_short_output():
    from agent_assistants.output_rate import OutputRateSampler
    for elapsed in (500, 3000):
        sampler = OutputRateSampler()
        sampler.record({"type": "agent_thought_chunk", "data": {"content": {"text": "first"}}}, 0)
        sampler.record({"type": "agent_thought_chunk", "data": {"content": {"text": "中文"}}}, elapsed)
        assert sampler.last_sample == {"units": 8, "elapsed_ms": elapsed}


def test_commentary_projection_preserves_all_items_and_characters(tmp_path):
    journal = TurnEventJournal()
    ref = journal.start(tmp_path, "long-commentary", "reply")
    texts = [(f"第{index}条。" + "这是合成长正文。" * 50) for index in range(14)]
    try:
        journal.record(ref, {"type": "agent_thought_chunk", "data": {"content": {"text": "不展示分析" * 3000}}})
        for index, text in enumerate(texts):
            for chunk in (text[:23], text[23:]):
                journal.record(ref, {"type": "agent_message_chunk", "data": {
                    "phase": "commentary", "source_item_id": str(index), "content": {"text": chunk},
                }})
            journal.record(ref, {"type": "tool_call", "data": {"tool_call_id": str(index)}})
        journal.finish(ref)
        summary = journal.snapshot(ref)["summary"]
        assert [item["text"] for item in summary["commentary_preview"]] == texts
        assert all(item["complete"] for item in summary["commentary_preview"])
        assert summary["commentary_full"] is True
        assert "不展示分析" not in json.dumps(summary, ensure_ascii=False)
    finally:
        journal.close()
