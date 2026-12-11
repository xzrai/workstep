import asyncio
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
import pytest
pytest.importorskip("tau_agent", reason="Tau SDK is installed manually")
from engines.tau import engine as adapter

@pytest.fixture(autouse=True)
def isolated_tau_sessions(tmp_path, monkeypatch):
    monkeypatch.setattr(adapter, "CONFIG_DIR", tmp_path)


class MappingTests(unittest.TestCase):
    def setUp(self):
        self.engine = adapter.TauEngine()

    def test_text_and_thought(self):
        for native, expected in [('text_delta','agent_message_chunk'),('thinking_delta','agent_thought_chunk')]:
            events = self.engine.map_event({'type':'message_update','assistantMessageEvent':{'type':native,'delta':'你好'}})
            self.assertEqual(events[0].type, expected)
            self.assertEqual(events[0].data['content']['text'], '你好')

    def test_tool_lifecycle(self):
        start = self.engine.map_event({'type':'tool_execution_start','toolCallId':'call-1','toolName':'bash','args':{'command':'ls'}})
        self.assertEqual(start[0].data['tool_call_id'], 'call-1')
        self.assertEqual(start[0].data['raw_input'], {'command':'ls'})
        self.assertEqual(start[1].data['status'], 'in_progress')
        for failed in [False, True]:
            end = self.engine.map_event({'type':'tool_execution_end','toolCallId':'call-1','toolName':'bash','isError':failed,'result':{'content':[{'type':'text','text':'output'}]}})
            self.assertEqual(end[0].data['status'], 'failed' if failed else 'completed')
            self.assertIn('output', json.dumps(end[0].data['raw_output']))

    def test_usage_omits_default_and_cost(self):
        self.assertEqual(self.engine.map_event({'type':'message_end','message':{'role':'assistant','usage':{'input':0,'output':0}}}), [])
        event = self.engine.map_event({'type':'message_end','message':{'role':'assistant','usage':{'input':3,'output':2,'totalTokens':5,'cost':{'total':0}}}})[0]
        self.assertEqual(event.data['total_tokens'], 5)
        self.assertNotIn('cost', event.data)

    def test_usage_keeps_cache_input_separate(self):
        # Tau SDK reports Usage.input as fresh (uncached) tokens: the cache
        # denominator must be input + cache read + cache write, never input alone.
        usage = {'input': 63, 'output': 1487, 'totalTokens': 35438, 'cacheRead': 33888}
        event = self.engine.map_event({'type':'message_end','message':{'role':'assistant','usage':usage}})[0]
        self.assertEqual(event.type, 'usage_update')
        self.assertEqual(event.data['input_tokens'], 63)
        self.assertEqual(event.data['cache_read_input_tokens'], 33888)
        self.assertIs(event.data['cache_input_included'], False)
        self.assertEqual(event.data['total_tokens'], 35438)
        rate = event.data['cache_read_input_tokens'] / (
            event.data['input_tokens']
            + event.data['cache_read_input_tokens']
            + event.data['cache_creation_input_tokens']
        )
        self.assertAlmostEqual(rate, 33888 / 33951)

    def test_error_redaction(self):
        self.engine._secrets = ['test-secret']
        event = self.engine.map_event({'type':'message_end','message':{'role':'assistant','stopReason':'error','errorMessage':'key=test-secret'}})[0]
        self.assertNotIn('test-secret', event.data['message'])

    def test_session_path_rejects_traversal(self):
        with self.assertRaises(ValueError):
            self.engine.session_path('../escape')

class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_system_instructions_restore_replace_clear_and_reset(self):
        from engines.core.base import ProviderRuntimeConfig
        from tau_agent.messages import AssistantMessage
        from tau_agent.provider_events import AssistantDoneEvent
        from tau_agent.session import JsonlSessionStorage, SessionInfoEntry

        requests = []

        class Provider:
            def __init__(self, config, **kwargs):
                pass

            async def stream_response(self, **kwargs):
                requests.append((kwargs['system'], [getattr(message, 'text', '') for message in kwargs['messages']]))
                yield AssistantDoneEvent(reason='stop', message=AssistantMessage(content='ok'))

            async def aclose(self):
                pass

        runtime = ProviderRuntimeConfig(
            model='test', protocol='openai_chat_completions',
            env={'TAU_WORKSTEP_API_KEY': 'fake', 'TAU_WORKSTEP_BASE_URL': 'https://example.invalid/v1'},
        )

        async def turn(prompt, instruction, session_id=None, *, refresh=False):
            engine = adapter.TauEngine()
            with patch.object(engine, 'resolve_provider_runtime', return_value=runtime):
                events = [event async for event in engine.spawn_with_retry(
                    prompt=prompt, cwd=root, session_id=session_id, system_prompt=instruction,
                    system_prompt_each_turn=refresh, capture_prompt_input=True,
                )]
            self.assertFalse([event.data for event in events if event.type == 'error'])
            capture, = [event.data for event in events if event.type == 'prompt_input']
            self.assertEqual(capture['prompt'], prompt)
            sid = next(event.data['session_id'] for event in events if event.type == 'session_started')
            return sid, capture['system_prompt']

        with tempfile.TemporaryDirectory() as root, patch('tau_ai.openai_compatible.OpenAICompatibleProvider', Provider):
            storage = JsonlSessionStorage(adapter.TauEngine().session_path('existing'))
            await adapter.TauEngine.append_entry(storage, SessionInfoEntry(cwd=str(Path(root).resolve())))
            self.assertEqual(await turn('legacy', 'Stable rules', 'existing'), ('existing', 'Stable rules'))

            started, release = threading.Event(), threading.Event()
            original_read = JsonlSessionStorage.read_all

            async def slow_read(storage):
                started.set()
                self.assertTrue(release.wait(2))
                return await original_read(storage)

            with patch.object(JsonlSessionStorage, 'read_all', slow_read):
                resumed = asyncio.create_task(turn('resume', 'Stable rules', 'existing'))
                try:
                    self.assertTrue(await asyncio.wait_for(asyncio.to_thread(started.wait, 1), .5))
                finally:
                    release.set()
                self.assertEqual(await resumed, ('existing', None))
            self.assertEqual(requests[-1], ('Stable rules', ['legacy', 'ok', 'resume']))

            self.assertEqual(await turn('refresh', 'Stable rules', 'existing', refresh=True), ('existing', 'Stable rules'))
            self.assertEqual(await turn('notice', 'Stable rules plus notice', 'existing'), ('existing', 'Stable rules plus notice'))
            self.assertEqual(requests[-1][0], 'Stable rules plus notice')
            self.assertEqual(await turn('next', 'Stable rules', 'existing'), ('existing', 'Stable rules'))
            self.assertEqual(requests[-1][0], 'Stable rules')
            self.assertEqual(await turn('clear', None, 'existing'), ('existing', ''))
            fallback = requests[-1][0]
            self.assertIn('You are a coding agent', fallback)
            self.assertEqual(await turn('resume cleared', None, 'existing'), ('existing', None))
            self.assertEqual(requests[-1][0], fallback)
            self.assertEqual(await turn('restore rules', 'Stable rules', 'existing'), ('existing', 'Stable rules'))
            entries = await JsonlSessionStorage(storage.path).read_all()
            self.assertEqual(
                [entry.data['system_prompt'] for entry in entries if entry.type == 'custom'],
                ['Stable rules', 'Stable rules plus notice', 'Stable rules', '', 'Stable rules'],
            )
            new_id, capture = await turn('reset', 'Stable rules')
            self.assertNotEqual(new_id, 'existing')
            self.assertEqual(capture, 'Stable rules')
            self.assertEqual(requests[-1], ('Stable rules', ['reset']))

    async def test_idle_stop(self):
        engine = adapter.TauEngine()
        await engine.stop()
        await engine.stop()

    async def test_native_jsonl_large_delayed_read(self):
        from tau_agent.session import JsonlSessionStorage, MessageEntry, SessionState
        from tau_agent.messages import UserMessage
        with tempfile.TemporaryDirectory() as root:
            storage = JsonlSessionStorage(Path(root)/'session.jsonl')
            text = '中文' * 100000
            await storage.append(MessageEntry(message=UserMessage(content=text)))
            await asyncio.sleep(.01)
            state = SessionState.from_entries(await storage.read_all())
            self.assertEqual(state.messages[0].text, text)

    async def test_denied_tool_is_not_executed(self):
        from tau_agent.harness import AgentHarness, AgentHarnessConfig
        from tau_agent.messages import AssistantMessage, ToolCall
        from tau_agent.provider_events import AssistantDoneEvent
        from tau_coding.tools import create_coding_tools
        class Provider:
            count = 0
            async def stream_response(self, **kwargs):
                self.count += 1
                message = AssistantMessage(content=[ToolCall(id='deny',name='write',arguments={'path':'blocked.txt','content':'bad'})]) if self.count == 1 else AssistantMessage(content='denied')
                yield AssistantDoneEvent(reason='toolUse' if self.count == 1 else 'stop',message=message)
        async def deny(call):
            return True, 'Denied'
        with tempfile.TemporaryDirectory() as root:
            harness = AgentHarness(AgentHarnessConfig(provider=Provider(),model='test',system='',tools=create_coding_tools(cwd=root),before_tool_call=deny))
            events = [event async for event in harness.prompt('write')]
            self.assertFalse((Path(root)/'blocked.txt').exists())
            self.assertTrue(any(getattr(event,'is_error',False) for event in events))

    async def test_adapter_cancel_and_resume(self):
        import os
        from tau_agent.messages import AssistantMessage
        from tau_agent.provider_events import TextDeltaEvent, AssistantDoneEvent
        from engines.core.base import ProviderRuntimeConfig
        started = asyncio.Event()
        class Provider:
            mode = 'reply'
            seen = []
            def __init__(self, config, **kwargs):
                pass
            async def stream_response(self, **kwargs):
                Provider.seen = kwargs['messages']
                started.set()
                if Provider.mode == 'wait':
                    await asyncio.sleep(60)
                message = AssistantMessage(content='ok')
                yield TextDeltaEvent(content_index=0,delta='ok',partial=message)
                yield AssistantDoneEvent(reason='stop',message=message)
            async def aclose(self):
                pass
        runtime = ProviderRuntimeConfig(model='test',protocol='openai_chat_completions',env={'TAU_WORKSTEP_API_KEY':'fake','TAU_WORKSTEP_BASE_URL':'https://example.invalid/v1'})
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {'WORKSTEP_CUSTOM_ENGINE_DIR':str(Path(root)/'engine')}), patch('tau_ai.openai_compatible.OpenAICompatibleProvider',Provider):
            engine = adapter.TauEngine()
            with patch.object(engine,'resolve_provider_runtime',return_value=runtime):
                events = [e async for e in engine.spawn('Remember first',root)]
                sid = next(e.data['session_id'] for e in events if e.type=='session_started')
                self.assertTrue(await engine.resume_session(sid,root))
                self.assertFalse(await engine.resume_session(sid,root + '/other'))
                self.assertFalse(await engine.resume_session('missing',root))
                events = [e async for e in engine.spawn('second',root,session_id=sid)]
                self.assertTrue(any(getattr(m,'text','')=='Remember first' for m in Provider.seen))
                Provider.mode='wait'
                started.clear()
                events = []
                async def consume():
                    async for event in engine.spawn('wait',root):
                        events.append(event)
                task = asyncio.create_task(consume())
                await asyncio.wait_for(started.wait(),2)
                await asyncio.wait_for(engine.stop(),2)
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task,2)
                self.assertTrue(any(e.data.get('status')=='cancelled' for e in events))
                self.assertFalse(any(e.data.get('status')=='done' for e in events))
                await engine.stop()

    async def test_workstep_approval_bridge(self):
        engine = adapter.TauEngine()
        queue = asyncio.Queue()
        task = asyncio.create_task(engine.handle_tool_permission(queue.put,tool_name='write',tool_input={'path':'blocked.txt'},tool_use_id='reject-1',session_id='session'))
        event = await asyncio.wait_for(queue.get(),2)
        self.assertEqual(event.type,'interaction_request')
        await engine.approve_tool_option('reject-1','reject_once')
        approved, _ = await asyncio.wait_for(task,2)
        self.assertFalse(approved)
