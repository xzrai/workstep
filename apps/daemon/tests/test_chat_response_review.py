import pytest

from services.chat_response_review import parse_verdict, review_reply


@pytest.mark.parametrize("response", [
    '{}',
    '<json>\n{"passed":"true"}\n</json>',
    '<json>\n{"passed":false,"reason":" "}\n</json>',
    '<json>\n{"passed":true,"reason":42}\n</json>',
])
def test_invalid_verdict(response):
    with pytest.raises(ValueError):
        parse_verdict(response)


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
            raise ValueError("invalid report")
        return False, "缺少理由"

    async def revise(_candidate, _reason):
        raise TimeoutError

    async def publish(kind, status, content):
        events.append((kind, status))

    assert await review_reply("完整首稿", 0, review, revise, publish) == ("完整首稿", "error")
    assert events[-1] == (broken_stage, "error")


@pytest.mark.asyncio
async def test_unlimited_review_can_stop_after_three_rejections():
    import asyncio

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
