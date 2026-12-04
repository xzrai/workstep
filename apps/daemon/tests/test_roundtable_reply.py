"""Public Markdown and private control JSON share one reply without leaking commands."""

import json

import pytest

from agent_assistants.roundtable_reply import public_text, result_payload
from services.llm_json import JsonEnvelopeError


def test_plain_markdown_needs_no_json():
    text = "实现完成。\n\n- 已修改代码\n- 测试通过"
    assert public_text(text) == text
    assert json.loads(result_payload(text)) == {"content": text}


def test_control_block_is_hidden_even_when_every_tag_is_split():
    body = "已经完成实现。\n\n下一步交给测试。"
    text = body + '\n\n<json>\n{"follow_ups":[{"target_agent_id":"qa","task":"验证"}]}\n</json>'
    visible = ""
    for index in range(1, len(text) + 1):
        current = public_text(text[:index])
        assert current.startswith(visible)
        assert current in body or current == body
        visible = current
    assert visible == body
    data = json.loads(result_payload(text))
    assert data["content"] == body
    assert data["follow_ups"][0]["target_agent_id"] == "qa"


def test_code_examples_are_public_not_executable_controls():
    body = '示例：\n```xml\n<json>\n{"assignments":[]}\n</json>\n```\n结束。'
    assert public_text(body) == body
    assert json.loads(result_payload(body)) == {"content": body}


@pytest.mark.parametrize("body", ['{"name":"demo","enabled":true}', '```json\n{"name":"demo","enabled":true}\n```'])
def test_plain_json_examples_are_not_mistaken_for_the_legacy_result_schema(body):
    assert public_text(body) == body
    assert json.loads(result_payload(body)) == {"content": body}


@pytest.mark.parametrize("text", [
    '正文\n<json>\n{"action":',
    '正文\n<json>\n{"action":"discuss"}\n',
    '正文\n<json>\n{"action":"answer"}\n</json>\n<json>\n{}\n</json>',
    '正文\n<json>\n{"action":"answer"}\n</json>未授权尾文',
    '正文\n<json>\n[]\n</json>',
])
def test_incomplete_or_multiple_command_blocks_never_produce_actions(text):
    assert public_text(text) == "正文"
    with pytest.raises(JsonEnvelopeError):
        result_payload(text)


@pytest.mark.parametrize("envelope", [lambda x: x, lambda x: "<json>\n" + x + "\n</json>", lambda x: "```json\n" + x + "\n```"])
def test_legacy_whole_json_remains_readable_and_has_no_preview_truncation(envelope):
    body = "代码已完成。" * 7000
    text = envelope(json.dumps({"content": body, "summary": "完成"}, ensure_ascii=False))
    assert public_text(text) == body
    assert json.loads(result_payload(text))["content"] == body


def test_control_strings_may_contain_literal_closing_tags():
    text = '正文\n<json>\n{"summary":"使用 </json> 标记"}\n</json>'
    assert json.loads(result_payload(text))["summary"] == "使用 </json> 标记"


def test_compact_control_tags_do_not_leak_when_an_engine_omits_tag_newlines():
    text = '正文\n<json>{"summary":"完成"}</json>'
    assert public_text(text) == "正文"
    assert json.loads(result_payload(text)) == {"content": "正文", "summary": "完成"}


_JSON_EXAMPLES = [
    '{"name":"demo"}',
    '```json\n{"name":"demo"}\n```',
]
_CONTROL = '<json>\n{"follow_ups":[{"target_agent_id":"qa","task":"核验"}]}\n</json>'


@pytest.mark.parametrize("example", _JSON_EXAMPLES)
@pytest.mark.parametrize("chunk_size", [1, 2, 7, 31])
def test_json_example_then_real_tail_control_streams_only_the_markdown(example, chunk_size):
    body = example + "\n\n随后请测试。"
    text = body + "\n\n" + _CONTROL
    received = visible = ""
    for offset in range(0, len(text), chunk_size):
        received += text[offset:offset + chunk_size]
        current = public_text(received)
        assert current.startswith(visible)
        assert body.startswith(current)
        visible = current
    assert visible == body
    result = json.loads(result_payload(text))
    assert result["content"] == body
    assert result["follow_ups"] == [{"target_agent_id": "qa", "task": "核验"}]


@pytest.mark.parametrize("example", _JSON_EXAMPLES)
@pytest.mark.parametrize("tail", ['<j', '<json>', '<json>\n{"follow_ups":',
                                   '<json>\n{"follow_ups":[]}',
                                   '<json>\n{"follow_ups":[]}\n</js'])
def test_json_example_does_not_bypass_incomplete_tail_control(example, tail):
    body = example + "\n\n随后请测试。"
    text = body + "\n\n" + tail
    assert public_text(text) == body
    with pytest.raises(JsonEnvelopeError):
        result_payload(text)


@pytest.mark.parametrize("example", _JSON_EXAMPLES)
def test_json_example_with_following_prose_and_no_control_is_plain_markdown(example):
    body = example + "\n\n随后请测试。"
    assert public_text(body) == body
    assert json.loads(result_payload(body)) == {"content": body}


@pytest.mark.parametrize("envelope", [lambda x: x, lambda x: "<json>\n" + x + "\n</json>",
                                      lambda x: "```json\n" + x + "\n```"])
def test_legacy_whole_result_still_streams_when_split_one_character_at_a_time(envelope):
    body = '完成“示例”与转义。\n路径：C:\\demo\\code'
    text = envelope(json.dumps({"content": body, "summary": "完成"}, ensure_ascii=False))
    previous = ""
    for end in range(1, len(text) + 1):
        current = public_text(text[:end])
        assert current.startswith(previous)
        assert body.startswith(current)
        previous = current
    assert previous == body
    assert json.loads(result_payload(text))["content"] == body


_PLAIN_PREFIX_EXAMPLES = [
    "{id} 是路径参数。\n\n- 读取详情\n- 更新记录",
    '```json\n{"content":"示例值","assignments":[]}\n```\n\n这里只是请求示例，不要派工。',
    '{"content":"示例值","assignments":[]}\n\n这里只是请求示例，不要派工。',
]


@pytest.mark.parametrize("body", _PLAIN_PREFIX_EXAMPLES)
@pytest.mark.parametrize("chunk_size", [1, 7, 31])
def test_json_looking_prefix_with_explanation_is_public_markdown(body, chunk_size):
    received = ""
    for offset in range(0, len(body), chunk_size):
        received += body[offset:offset + chunk_size]
        current = public_text(received)
        if received.startswith("{id}"):
            assert current == received.rstrip()
        elif "这里只是" in received:
            assert current == received.rstrip()
    assert public_text(received) == body
    assert json.loads(result_payload(received)) == {"content": body}


@pytest.mark.parametrize("envelope", [lambda x: x, lambda x: "```json\n" + x + "\n```"])
def test_legacy_requires_a_whole_reply_and_does_not_execute_example_assignments(envelope):
    data = {"content": "旧回复", "assignments": []}
    raw = envelope(json.dumps(data, ensure_ascii=False))
    assert public_text(raw) == data["content"]
    assert json.loads(result_payload(raw)) == data
    markdown = raw + "\n\n后面这句属于普通正文。"
    assert public_text(markdown) == markdown
    assert json.loads(result_payload(markdown)) == {"content": markdown}


@pytest.mark.parametrize("body", _PLAIN_PREFIX_EXAMPLES)
def test_plain_prefix_examples_still_hide_and_reject_incomplete_real_controls(body):
    text = body + '\n\n<json>\n{"follow_ups":[]}'
    assert public_text(text) == body
    with pytest.raises(JsonEnvelopeError):
        result_payload(text)


_BATCH_BODIES = [
    *[example + "\n\n随后请测试。" for example in _JSON_EXAMPLES],
    *_PLAIN_PREFIX_EXAMPLES,
    "这是正在显示的正文。",
]


@pytest.mark.parametrize("body", _BATCH_BODIES)
@pytest.mark.parametrize("chunk_size", [1, 7, 31])
def test_batch_markdown_is_authoritative_even_when_control_has_content(body, chunk_size):
    control = '<json>\n{"content":"另外一段文本","follow_ups":[{"target_agent_id":"qa","task":"核验"}]}\n</json>'
    text = body + "\n\n" + control
    received = ""
    for offset in range(0, len(text), chunk_size):
        received += text[offset:offset + chunk_size]
        if "<json>" in received:
            assert public_text(received) == body
    result = json.loads(result_payload(text))
    assert result["content"] == public_text(text) == body
    assert result["follow_ups"] == [{"target_agent_id": "qa", "task": "核验"}]


@pytest.mark.parametrize("body", _BATCH_BODIES)
@pytest.mark.parametrize("suffix", ["后续公开说明", "\n\n后续公开说明"])
def test_batch_control_content_never_exempts_trailing_public_text(body, suffix):
    text = body + '\n\n<json>\n{"content":"另外一段文本","follow_ups":[{"target_agent_id":"qa","task":"核验"}]}\n</json>' + suffix
    assert public_text(text) == body
    with pytest.raises(JsonEnvelopeError):
        result_payload(text)


@pytest.mark.parametrize("suffix", ["后续公开说明", "\n后续公开说明"])
def test_tagged_legacy_content_with_external_suffix_is_not_a_whole_legacy_reply(suffix):
    text = '<json>\n{"content":"旧回复","follow_ups":[]}\n</json>' + suffix
    with pytest.raises(JsonEnvelopeError):
        result_payload(text)


def test_old_content_without_external_prose_still_accepts_trailing_whitespace():
    text = '  \n<json>\n{"content":"旧回复","follow_ups":[]}\n</json>\n  '
    assert public_text(text) == "旧回复"
    assert json.loads(result_payload(text)) == {"content": "旧回复", "follow_ups": []}



def _indented_control_example(indent):
    lines = ['<json>', '{"follow_ups":[{"target_agent_id":"qa","task":"示例核验"}]}', '</json>']
    return "接口示例：\n\n" + "\n".join(indent + line for line in lines)


@pytest.mark.parametrize("indent", ["    ", "\t"], ids=["four-spaces", "tab"])
@pytest.mark.parametrize("chunk_size", [1, 2, 7, 31])
@pytest.mark.parametrize("real_control", [False, True])
def test_indented_markdown_controls_are_public_and_only_the_real_tail_executes(indent, chunk_size, real_control):
    body = _indented_control_example(indent)
    control = '<json>\n{"follow_ups":[{"target_agent_id":"reviewer","task":"真正核验"}]}\n</json>'
    text = body + ("\n\n" + control if real_control else "")
    received = previous = ""
    for offset in range(0, len(text), chunk_size):
        received += text[offset:offset + chunk_size]
        visible = public_text(received)
        assert visible.startswith(previous)
        assert body.startswith(visible)
        previous = visible
    assert previous == body
    result = json.loads(result_payload(text))
    assert result["content"] == body
    assert result.get("follow_ups", []) == ([{"target_agent_id": "reviewer", "task": "真正核验"}] if real_control else [])


@pytest.mark.parametrize("indent", ["    ", "\t"], ids=["four-spaces", "tab"])
@pytest.mark.parametrize("chunk_size", [1, 2, 7, 31])
@pytest.mark.parametrize("real_control", [False, True])
def test_leading_indented_markdown_matches_streamed_and_persisted_body(indent, chunk_size, real_control):
    body = "\n".join(indent + line for line in ['<json>', '{"assignments":[]}', '</json>'])
    text = body + ("\n\n" + _CONTROL if real_control else "") + "\n\n"
    received = previous = ""
    for offset in range(0, len(text), chunk_size):
        received += text[offset:offset + chunk_size]
        visible = public_text(received)
        assert visible.startswith(previous)
        assert body.startswith(visible)
        previous = visible
    assert previous == body
    result = json.loads(result_payload(text))
    assert result["content"] == public_text(text) == body
    assert "assignments" not in result
    assert result.get("follow_ups", []) == ([{"target_agent_id": "qa", "task": "核验"}] if real_control else [])


@pytest.mark.parametrize("indent", ["    ", "\t"], ids=["four-spaces", "tab"])
@pytest.mark.parametrize("partial_tag", ["<j", '<json>\n{"follow_ups":[]}'])
def test_incomplete_indented_examples_are_still_plain_markdown(indent, partial_tag):
    text = "接口示例：\n\n" + "\n".join(indent + line for line in partial_tag.splitlines())
    assert public_text(text) == text
    assert json.loads(result_payload(text)) == {"content": text}


@pytest.mark.parametrize("indent", ["    ", "\t"], ids=["four-spaces", "tab"])
def test_incomplete_real_control_after_indented_example_is_rejected(indent):
    body = _indented_control_example(indent)
    text = body + '\n\n<json>\n{"follow_ups":[]}'
    assert public_text(text) == body
    with pytest.raises(JsonEnvelopeError):
        result_payload(text)
