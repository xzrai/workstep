"""Phase-aware items stream live; phase-less models classify by turn shape."""

from types import SimpleNamespace as N

import pytest

from engines.codex.sdk import CodexSDKEngine
from engines.core.events import InternalEvent


def test_model_reroute_reports_actual_destination_to_verification():
    events = CodexSDKEngine()._map_notification(N(method='model/rerouted', payload=N(
        from_model='requested-model', to_model='actual-fallback', reason='capacity',
    )), {})
    assert any(e.type == 'session_info_update' and e.data == {'model': 'actual-fallback'}
               for e in events)


@pytest.mark.parametrize('phase', ['final_answer', 'commentary'])
@pytest.mark.parametrize('early_delta', [False, True])
def test_phased_item_streams_before_completion(phase, early_delta):
    engine = CodexSDKEngine()
    state = {'emitted_text': False, 'tool_emitted': set()}

    def notify(method, **payload):
        return engine._map_notification(N(method=method, payload=N(**payload)), state)

    chunks = []
    if early_delta:
        assert notify('item/agentMessage/delta', item_id='answer', delta='部分') == []
    chunks += notify('item/started', item=N(root=N(type='agentMessage', id='answer', phase=phase)))
    if not early_delta:
        chunks += notify('item/agentMessage/delta', item_id='answer', delta='部分')
    assert [e.data['content']['text'] for e in chunks] == ['部分']
    assert chunks[0].data.get('phase') == phase
    more = notify('item/agentMessage/delta', item_id='answer', delta='正文')
    assert [e.data['content']['text'] for e in more] == ['正文']
    assert more[0].data.get('phase') == phase

    # Completion must not repeat live text.
    assert notify('item/completed', item=N(root=N(
        type='agentMessage', id='answer', phase=phase, text='部分正文',
    ))) == []
    terminal = notify('turn/completed', turn=N(status=N(value='completed'), error=None))
    assert [e.type for e in terminal] == ['status']
    assert notify('item/agentMessage/delta', item_id='answer', delta='重复') == []


@pytest.mark.parametrize('phase', ['final_answer', 'commentary', 'partial_answer'])
def test_native_phase_value_is_never_reclassified_by_turn_shape(phase):
    """A model that reports phases keeps the live path for every phase value."""
    engine = CodexSDKEngine()
    state = {'emitted_text': False, 'tool_emitted': set()}

    def notify(method, **payload):
        return engine._map_notification(N(method=method, payload=N(**payload)), state)

    notify('item/started', item=N(root=N(type='agentMessage', id='answer', phase=phase)))
    chunks = notify('item/agentMessage/delta', item_id='answer', delta='正文')
    # Native phases keep their value (partial_answer is not a WorkStep phase
    # and stays unphased); none of them are buffered for the turn boundary.
    assert len(chunks) == 1
    expected = None if phase == 'partial_answer' else phase
    assert chunks[0].data.get('phase') == expected
    notify('item/completed', item=N(root=N(
        type='agentMessage', id='answer', phase=phase, text='正文',
    )))
    terminal = notify('turn/completed', turn=N(status=N(value='completed'), error=None))
    # Nothing was buffered: the terminal only carries the status event.
    assert [e.type for e in terminal] == ['status']


def test_unphased_stream_buffers_deltas_without_emitting():
    engine = CodexSDKEngine()
    state = {'emitted_text': False, 'tool_emitted': set()}
    engine._map_notification(N(method='item/started', payload=N(
        item=N(root=N(type='agentMessage', id='answer')),
    )), state)
    first = engine._map_notification(N(method='item/agentMessage/delta', payload=N(
        item_id='answer', delta='第一段',
    )), state)
    second = engine._map_notification(N(method='item/agentMessage/delta', payload=N(
        item_id='answer', delta='第二段',
    )), state)
    assert first == [] and second == []
    assert state['turn_buffer'] == {'item_id': 'answer', 'text': '第一段第二段'}


def test_unphased_narration_is_commentary_at_tool_boundary():
    """The screenshot case: narration before a tool must not pile into body."""
    engine = CodexSDKEngine()
    state = {'emitted_text': False, 'tool_emitted': set()}

    def notify(method, **payload):
        return engine._map_notification(N(method=method, payload=N(**payload)), state)

    notify('item/started', item=N(root=N(type='agentMessage', id='n1')))
    assert notify('item/agentMessage/delta', item_id='n1', delta='我先查 Code Map。') == []
    tool = notify('item/started', item=N(
        root=N(type='commandExecution', id='c1', command='rg phase'),
    ))
    assert [(e.type, e.data.get('phase'), e.data['content']['text'])
            for e in tool if e.type == 'agent_message_chunk'] == [
        ('agent_message_chunk', 'commentary', '我先查 Code Map。'),
    ]
    assert any(e.type == 'tool_call' for e in tool)

    notify('item/started', item=N(root=N(type='agentMessage', id='a1')))
    assert notify('item/agentMessage/delta', item_id='a1', delta='结论如下。') == []
    assert notify('item/completed', item=N(root=N(
        type='agentMessage', id='a1', text='结论如下。',
    ))) == []
    terminal = notify('turn/completed', turn=N(status=N(value='completed'), error=None))
    assert [(e.type, e.data.get('phase'), e.data['content']['text'])
            for e in terminal if e.type == 'agent_message_chunk'] == [
        ('agent_message_chunk', 'final_answer', '结论如下。'),
    ]
    assert terminal[-1].type == 'status'


def test_unphased_second_message_closes_first_as_commentary():
    engine = CodexSDKEngine()
    state = {'emitted_text': False, 'tool_emitted': set()}

    def notify(method, **payload):
        return engine._map_notification(N(method=method, payload=N(**payload)), state)

    notify('item/started', item=N(root=N(type='agentMessage', id='n1')))
    assert notify('item/agentMessage/delta', item_id='n1', delta='第一段') == []
    notify('item/started', item=N(root=N(type='agentMessage', id='n2')))
    second = notify('item/agentMessage/delta', item_id='n2', delta='第二段')
    assert [(e.type, e.data.get('phase'), e.data['content']['text'])
            for e in second if e.type == 'agent_message_chunk'] == [
        ('agent_message_chunk', 'commentary', '第一段'),
    ]
    terminal = notify('turn/completed', turn=N(status=N(value='completed'), error=None))
    assert [(e.type, e.data.get('phase'), e.data['content']['text'])
            for e in terminal if e.type == 'agent_message_chunk'] == [
        ('agent_message_chunk', 'final_answer', '第二段'),
    ]


def test_unphased_completion_sends_only_missing_tail_and_preserves_visualize_marker():
    engine = CodexSDKEngine()
    state = {'emitted_text': False, 'tool_emitted': set()}

    def notify(method, **payload):
        return engine._map_notification(N(method=method, payload=N(**payload)), state)

    notify('item/started', item=N(root=N(type='agentMessage', id='answer')))
    marker = '\ue200visualize{"path":"/tmp/report.html"}\ue201'
    first = notify('item/agentMessage/delta', item_id='answer', delta='正文\n' + marker[:10])
    assert first == []
    second = notify('item/agentMessage/delta', item_id='answer', delta=marker[10:])
    assert second == []
    completed = notify('item/completed', item=N(root=N(
        type='agentMessage', id='answer', text='正文\n' + marker + '\n尾部',
    )))
    assert completed == []
    terminal = notify('turn/completed', turn=N(status=N(value='completed'), error=None))
    chunks = [e for e in terminal if e.type == 'agent_message_chunk']
    assert [e.data['content']['text'] for e in chunks] == ['正文\n[report.html](file:///tmp/report.html)\n尾部']
    assert all(e.data.get('phase') == 'final_answer' for e in chunks)


def test_unphased_buffer_closes_as_answer_before_live_message():
    engine = CodexSDKEngine()
    state = {'emitted_text': False, 'tool_emitted': set()}

    def notify(method, **payload):
        return engine._map_notification(N(method=method, payload=N(**payload)), state)

    notify('item/started', item=N(root=N(type='agentMessage', id='a1')))
    assert notify('item/agentMessage/delta', item_id='a1', delta='旧回复') == []
    # The engine flushes the buffer itself before queueing live_message; the
    # mapper helper must expose that ordering.
    flushed = engine._close_turn_buffer(
        state, InternalEvent("live_message", {"status": "delivered"}),
    )
    assert [(e.type, e.data.get('phase'), e.data['content']['text']) for e in flushed] == [
        ('agent_message_chunk', 'final_answer', '旧回复'),
    ]