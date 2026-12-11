import asyncio

import pytest

from services.chat_response_review import context_messages, parse_verdict, review_reply
from services.llm_json import trailing_json_start


def test_review_and_revision_do_not_change_main_conversation_history():
    user = {"id": "user", "role": "user", "content": "原始请求"}
    candidate = {"id": "draft", "role": "assistant", "content": "原始回复",
                 "status": "succeeded", "response_review": {"kind": "candidate", "turn_id": "user"}}
    review = {"id": "review", "role": "assistant", "content": "复核意见",
              "status": "succeeded", "response_review": {"kind": "review", "turn_id": "user"}}
    revision = {"id": "revision", "role": "assistant", "content": "修改稿",
                "status": "succeeded", "response_review": {"kind": "revision", "turn_id": "user"}}
    follow_up = {"id": "follow-up", "role": "user", "content": "新请求"}

    assert context_messages([user, candidate, review, revision, follow_up]) == [user, candidate, follow_up]


@pytest.mark.parametrize("response", [
    '{}',
    'Good.\n<json>\n{"passed":"true"}\n</json>',
    '<json>\n{"passed":false}\n</json>',
    'Fix the heading.\n<json>\n{"passed":false,"reason":42}\n</json>',
    'Fix the heading.\n<json>\n{"passed":false}',
    'Good.\n<json>\n{"passed":true}\n</json>\nExtra text.',
    'Good.\n```json\n{"passed":"true"}\n```',
    'Good.\n```json\n{"passed":true}\n```\nExtra text.',
    'Good.\n```\n```json\n{"passed":true}\n```',
    'Good.\n{"passed":"true"}',
    'Good.\n{"passed":true,"extra":null}',
    'Good.\n{"passed":true}\nMore text.',
    'Good.\n```text\n{"passed":true}\n```',
])
def test_invalid_verdict(response):
    with pytest.raises(ValueError):
        parse_verdict(response)


@pytest.mark.parametrize("opening, closing", [("<json>", "</json>"), ("```json", "```")])
def test_verdict_returns_markdown_before_the_trailing_json(opening, closing):
    body = "Fix the heading.\n\nUse **Summary**."
    assert parse_verdict(body + f'\n\n{opening}\n{{"passed":false}}\n{closing}') == (False, body)


def test_verdict_accepts_the_standalone_bare_json_returned_by_codex():
    body = "发布版本：**v1.0.32**\n\n未满足请求：候选尚未打 Tag 或发布。"
    assert parse_verdict(body + '\n\n{"passed": false}') == (False, body)


def test_stream_hides_bare_verdict_as_its_chunks_arrive():
    body = "Please fix the heading.\n\n"
    verdict = '{"passed": false}'
    for size in range(1, len(verdict) + 1):
        assert trailing_json_start(body + verdict[:size], partial=True, allow_bare_verdict=True) == len(body)
    assert trailing_json_start(body + '{"example": true}', partial=True, allow_bare_verdict=True) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(('limit', 'verdicts', 'expected'), [
    (1, [False], [('review', 'rejected')]),
    (3, [False, True], [('review', 'rejected'), ('revision', 'succeeded'), ('review', 'passed')]),
    (0, [False, False, False, True], [
        ('review', 'rejected'), ('revision', 'succeeded'), ('review', 'rejected'),
        ('revision', 'succeeded'), ('review', 'rejected'), ('revision', 'succeeded'), ('review', 'passed'),
    ]),
])
async def test_review_loop(limit, verdicts, expected):
    verdicts = iter(verdicts)
    messages = []
    candidates = []
    feedback = []

    async def review(candidate):
        candidates.append(candidate)
        return next(verdicts), "具体原因"

    async def revise(candidate, reason):
        feedback.append((candidate, reason))
        return candidate + "，已修改"

    async def publish(kind, status, content):
        if status != "running":
            messages.append((kind, status))

    final, status = await review_reply("首稿", limit, review, revise, publish)
    assert messages == expected
    assert len(candidates) == len(feedback) + 1
    assert final == candidates[-1]
    assert status == expected[-1][1]


@pytest.mark.asyncio
@pytest.mark.parametrize("broken_stage", ["review", "revision"])
async def test_error_never_replays_initial_reply(broken_stage):
    events = []

    async def review(_candidate):
        if broken_stage == "review":
            raise RuntimeError("Quota exceeded. Check your plan and billing details.")
        return False, "缺少理由"

    async def revise(_candidate, _reason):
        raise TimeoutError

    async def publish(kind, status, content):
        events.append((kind, status, content))

    assert await review_reply("完整首稿", 0, review, revise, publish) == ("完整首稿", "error")
    assert events[-1] == (broken_stage, "error", (
        "Quota exceeded. Check your plan and billing details."
        if broken_stage == "review" else "Response review timed out"
    ))


@pytest.mark.asyncio
async def test_unlimited_review_can_stop_after_three_rejections():
    events = []
    reached_fourth = asyncio.Event()

    async def review(_):
        if sum(event == ("review", "running") for event in events) == 4:
            reached_fourth.set()
            await asyncio.Event().wait()
        return False, "Concrete reason"

    async def revise(candidate, _):
        return candidate + " revision"

    async def publish(kind, status, _):
        events.append((kind, status))

    task = asyncio.create_task(review_reply("draft", 0, review, revise, publish))
    await asyncio.wait_for(reached_fourth.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert events.count(("review", "rejected")) == 3
    assert events[-1] == ("review", "stopped")


@pytest.mark.asyncio
@pytest.mark.parametrize(("revisions", "last_draft"), [
    (["  首稿  "], "首稿"),
    (["第二版", "首稿"], "第二版"),
    ([" "], "首稿"),
])
async def test_unlimited_review_stops_when_revision_makes_no_progress(revisions, last_draft):
    drafts = iter(revisions)
    events = []

    async def review(candidate):
        return False, "缺少理由"

    async def revise(candidate, reason):
        return next(drafts)

    async def publish(kind, status, content):
        events.append((kind, status))

    assert await review_reply("首稿", 0, review, revise, publish) == (last_draft, "error")
    assert events.count(("review", "running")) == len(revisions)
    assert events[-1] == ("revision", "error")


@pytest.mark.asyncio
@pytest.mark.parametrize("slow_stage", ["review", "revision"])
async def test_review_stop_rejects_result_even_if_engine_suppresses_cancel(slow_stage):
    events = []
    entered = asyncio.Event()
    stopped = asyncio.Event()

    async def stall():
        try:
            entered.set()
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            pass

    async def review(candidate):
        if slow_stage == "review":
            await stall()
        return False, "缺少理由"

    async def revise(candidate, reason):
        await stall()
        return "迟到的正文"

    async def publish(kind, status, content):
        events.append((kind, status))

    task = asyncio.create_task(review_reply(
        "首稿", 0, review, revise, publish, stop_requested=stopped.is_set,
    ))
    await asyncio.wait_for(entered.wait(), timeout=1)
    stopped.set()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert events[-1] == (slow_stage, "stopped")
