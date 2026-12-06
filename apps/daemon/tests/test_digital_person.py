import asyncio
import base64
import json
import math
import struct
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.test_chat_session import chat_module
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


@pytest.fixture
def setup(tmp_path, monkeypatch):
    from api import digital_person
    from services import config, digital_person as service
    from services.speech_output import SpeechOutputService
    from services.wake_audio import WakeAudioCache
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config.config_store, "_cache", None)
    monkeypatch.setattr(service, "config_store", config.config_store)
    monkeypatch.setattr(digital_person, "wake_audio", WakeAudioCache(tmp_path / 'wake-audio.json', SpeechOutputService(tmp_path)))
    app = FastAPI()
    app.include_router(digital_person.router)
    @app.get("/health")
    async def health():
        return {"ok": True}
    return app, service


def test_bound_role_xml_wrapping_does_not_reduce_the_profile_budget(setup, tmp_path, monkeypatch):
    from schemas.role_center import RoleWrite
    from services import customization_workspace
    from services.role_center import RoleCenter

    _, service = setup
    library = RoleCenter(tmp_path / 'roles')
    monkeypatch.setattr('agent_assistants.chat_roles.role_center', library)
    monkeypatch.setattr(customization_workspace, 'is_default_workspace', lambda project: project.id == 'home')
    role = library.save_role(RoleWrite(name='R', category='engineering', prompt='x' * 7988))
    profile = service.DigitalPersonProfile(enabled=True, role_binding={'kind': 'role', 'id': role['id']})
    assert service.save_profile(profile).role_binding.id == role['id']
    assert role['prompt'] in service.prompt_parts_for_project(SimpleNamespace(id='home'))['identity']
    # Saving another setting on a previously valid profile remains possible.
    assert service.save_profile(profile.model_copy(update={'name': 'Updated'})).name == 'Updated'
    library.save_role(RoleWrite(name='R', category='engineering', prompt='x' * 7989,
                               expected_revision=role['revision']), role['id'])
    with pytest.raises(ValueError, match='budget'):
        service.save_profile(profile)
    with pytest.raises(ValueError, match='budget'):
        service.prompt_parts_for_project(SimpleNamespace(id='home'))


async def test_profile_roundtrip_validation_and_restart(setup):
    app, service = setup
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        original = (await client.get("/api/digital-person")).json()
        assert original["enabled"] is False
        assert original["proactive_shared_context"] is True
        assert original['reflection_enabled'] is True
        assert original['memory_batch_size'] == 100
        payload = {**original, "enabled": True, "reflection_enabled":False, "name": "小研", "duties": "跟进研发", "personality": "直接", "proactive_shared_context": False}
        response = await client.put("/api/digital-person", json=payload)
        assert response.status_code == 200
        service.config_store._cache = None
        saved = (await client.get("/api/digital-person")).json()
        assert saved["duties"] == "跟进研发"
        assert saved["proactive_shared_context"] is False
        assert saved['reflection_enabled'] is False and saved['enabled'] is True
        assert (await client.put("/api/digital-person", json={**payload, "name": "   "})).status_code == 422
        assert (await client.put("/api/digital-person", json={**payload, "workspace": "/tmp"})).status_code == 422
        assert (await client.put('/api/digital-person', json={**payload, 'memory_batch_size': 60})).status_code == 200
        service.config_store._cache = None
        assert (await client.get('/api/digital-person')).json()['memory_batch_size'] == 60
        for size in (0, 1001, 1.5):
            assert (await client.put('/api/digital-person', json={**payload, 'memory_batch_size': size})).status_code == 422


async def test_legacy_standing_agreements_migrate_without_losing_content(setup, monkeypatch):
    from services import customization_workspace
    from services.digital_person_assessment import instruction
    app, service = setup
    monkeypatch.setattr(customization_workspace, 'is_default_workspace', lambda _: True)
    legacy = {'enabled': True, 'conversation_rules': '## 长期约定\n- 简洁回复'}
    service.config_store.set('digital_person', legacy)
    async with AsyncClient(transport=ASGITransport(app), base_url='http://test') as client:
        saved = (await client.get('/api/digital-person')).json()
        assert saved['standing_agreements'] == legacy['conversation_rules']
        assert 'conversation_rules' not in saved
        for prompt in (service.prompt_for_project(SimpleNamespace()), instruction(service.get_profile())):
            assert '<standing_agreements>\n' + legacy['conversation_rules'] in prompt
            assert '<conversation_rules>' not in prompt
        assert (await client.post('/api/digital-person/standing-memory', json={'rule': '先看原型'})).status_code == 200
        stored = service.config_store.get('digital_person')
        assert stored['standing_agreements'].startswith(legacy['conversation_rules'])
        assert 'conversation_rules' not in stored
        # Older clients can still submit the previous field name.
        assert (await client.put('/api/digital-person', json=legacy)).status_code == 200
        stored = service.config_store.get('digital_person')
        assert stored['standing_agreements'] == legacy['conversation_rules']
        assert 'conversation_rules' not in stored
        # The canonical field wins when both names are supplied, including clearing it.
        for agreements in ('先说结论', ''):
            response = await client.put('/api/digital-person', json={**legacy, 'standing_agreements': agreements})
            assert response.status_code == 200
            assert response.json()['standing_agreements'] == agreements


async def test_standing_memory_can_be_read_and_replaced(setup, monkeypatch):
    import main
    from unittest.mock import AsyncMock

    app, service = setup
    published = AsyncMock()
    monkeypatch.setattr(main, 'event_bus', SimpleNamespace(publish=published))
    old = {'enabled': True, 'name': '小研', 'conversation_rules': '旧画像和约定'}
    service.config_store.set('digital_person', old)
    path = '/api/digital-person/standing-memory'
    async with AsyncClient(transport=ASGITransport(app), base_url='http://test') as client:
        response = await client.get(path)
        assert response.json() == {'standing_agreements': old['conversation_rules']}
        assert response.headers['Cache-Control'] == 'no-store'
        for invalid in ({}, {'standing_agreements': None}, {'standing_agreements': 'x' * 8001}):
            assert (await client.put(path, json=invalid)).status_code == 422
        published.assert_not_awaited()

        for content in ('  ## 修订后的画像\n\n- 新约定\n', ''):
            response = await client.put(path, json={'standing_agreements': content})
            assert response.status_code == 200
            assert response.json() == {'saved': True, 'standing_agreements': content}
            service.config_store.invalidate()
            assert (await client.get(path)).json() == {'standing_agreements': content}
            assert service.config_store.get('digital_person') == {
                'enabled': True, 'name': '小研', 'standing_agreements': content,
            }

        assert published.await_count == 2
        for call in published.await_args_list:
            assert call.args == ({'type': 'CUSTOM', 'name': 'workstep.digital_person_changed', 'value': {}},)


async def test_personal_check_interval_and_standing_agreements(setup, monkeypatch):
    from services import customization_workspace
    app, service = setup
    monkeypatch.setattr(customization_workspace, 'is_default_workspace', lambda p: p.id == 'home')
    async with AsyncClient(transport=ASGITransport(app), base_url='http://test') as client:
        payload = (await client.get('/api/digital-person')).json()
        payload.update(enabled=True, reflection_enabled=False, proactive_interval_minutes=15, standing_agreements='先给结论，再解释依据')
        assert (await client.put('/api/digital-person', json=payload)).status_code == 200
        service.config_store._cache = None
        assert (await client.get('/api/digital-person')).json()['proactive_interval_minutes'] == 15
        assert '先给结论，再解释依据' in service.prompt_for_project(SimpleNamespace(id='home'))
        assert service.prompt_for_project(SimpleNamespace(id='other')) == ''
        for interval in (0, 1441, 1.5):
            assert (await client.put('/api/digital-person', json={**payload, 'proactive_interval_minutes': interval})).status_code == 422


async def test_standing_memory_append_preserves_profile_and_deduplicates(setup, monkeypatch):
    from services import customization_workspace
    app, service = setup
    monkeypatch.setattr(customization_workspace, 'is_default_workspace', lambda _: True)
    async with AsyncClient(transport=ASGITransport(app), base_url='http://test') as client:
        profile = {'enabled': True, 'name': '小研', 'standing_agreements': '## 长期约定\n- 简洁回复'}
        assert (await client.put('/api/digital-person', json=profile)).status_code == 200
        path = '/api/digital-person/standing-memory'
        rules = ['以后给方案，先给我看原型', '先说结论']
        responses = await asyncio.gather(*(client.post(path, json={'rule': rule}) for rule in rules))
        assert all(r.status_code == 200 and r.json() == {'saved': True, 'added': True} for r in responses)
        assert (await client.post(path, json={'rule': rules[0]})).json() == {'saved': True, 'added': False}
        for invalid in ('  ', '两条\n规则', '过' * 8001):
            assert (await client.post(path, json={'rule': invalid})).status_code == 422
        service.config_store.invalidate()
        saved = (await client.get('/api/digital-person')).json()
        assert saved['name'] == '小研'
        assert saved['standing_agreements'].startswith(profile['standing_agreements'])
        for rule in rules:
            assert saved['standing_agreements'].count(rule) == 1
            assert rule in service.prompt_for_project(SimpleNamespace())
        assert (await client.post(path, json={'rule': '长' * 8000})).status_code == 409
        assert (await client.get('/api/digital-person')).json() == saved


@pytest.mark.parametrize(('method', 'body'), [
    ('POST', {'rule': '先看原型'}),
    ('PUT', {'standing_agreements': '新约定'}),
])
async def test_standing_memory_slow_save_and_failed_write(setup, monkeypatch, method, body):
    app, service = setup
    import main
    from unittest.mock import AsyncMock

    published = AsyncMock()
    monkeypatch.setattr(main, 'event_bus', SimpleNamespace(publish=published))
    service.save_profile(service.DigitalPersonProfile(enabled=True, standing_agreements='旧约定'))
    entered, release = threading.Event(), threading.Event()
    def fail_write():
        entered.set()
        assert release.wait(3)
        raise OSError('disk full')
    monkeypatch.setattr(service.config_store, '_save', fail_write)
    async with AsyncClient(transport=ASGITransport(app), base_url='http://test') as client:
        pending = asyncio.create_task(client.request(method, '/api/digital-person/standing-memory', json=body))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            assert (await asyncio.wait_for(client.get('/health'), .5)).status_code == 200
        finally:
            release.set()
        assert (await pending).status_code == 503
        assert (await client.get('/api/digital-person')).json()['standing_agreements'] == '旧约定'
        published.assert_not_awaited()


@pytest.mark.parametrize('endpoint', ['/api/digital-person', '/api/digital-person/voice-wake'])
async def test_slow_save_does_not_block_health(setup, monkeypatch, endpoint):
    app, service = setup
    entered, release = threading.Event(), threading.Event()
    original = service.config_store.set
    def slow(*args):
        entered.set()
        assert release.wait(3)
        return original(*args)
    monkeypatch.setattr(service.config_store, "set", slow)
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        payload = (await client.get(endpoint)).json()
        payload.pop('available', None); payload.pop('listening', None)
        pending = asyncio.create_task(client.put(endpoint, json=payload))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            assert (await asyncio.wait_for(client.get("/health"), .5)).status_code == 200
        finally:
            release.set()
        assert (await pending).status_code == 200


@pytest.mark.parametrize("source", ["share", "remote_project"])
async def test_project_identity_cannot_manage_host(setup, source):
    from services.remote_access import ActorSnapshot, actor_context
    app, _ = setup
    actor = ActorSnapshot(actor_id="u", user_name="u", device_id="d", device_name="d", source=source, project_id="p", access_level="edit")
    with actor_context(actor):
        async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
            assert (await client.get("/api/digital-person")).status_code == 403
            assert (await client.put("/api/digital-person", json={})).status_code == 403
            assert (await client.post("/api/digital-person/standing-memory", json={'rule': '先看原型'})).status_code == 403
            assert (await client.get('/api/digital-person/standing-memory')).status_code == 403
            assert (await client.put('/api/digital-person/standing-memory',
                                     json={'standing_agreements': ''})).status_code == 403
            assert (await client.get("/api/digital-person/voice-wake")).status_code == 403
            assert (await client.get("/api/digital-person/voice-wake/audio")).status_code == 403
            assert (await client.put("/api/digital-person/voice-wake", json={})).status_code == 403


def test_hub_prompt_delegates_diagnostics_and_announces_each_tool(setup, monkeypatch):
    from services import customization_workspace

    _, service = setup
    monkeypatch.setattr(customization_workspace, 'is_default_workspace', lambda p: True)
    service.save_profile(service.DigitalPersonProfile(enabled=True))
    parts = service.prompt_parts_for_project(SimpleNamespace(id='home'))
    boundary = parts['project_delegation']
    assert 'Computer Use (computer_use), desktop/app control' in boundary
    assert 'log inspection, debugging, and ad hoc scripts' in boundary
    assert 'Read-only does not exempt these activities from delegation' in boundary
    assert 'Do not investigate the root cause here before delegating' in boundary
    assert 'discovering context' not in boundary
    assert 'even if persona/duties allow simple work' in boundary
    progress = parts['identity']
    assert '<operation_progress>\n' in progress
    assert 'Before EVERY command or tool call' in progress
    assert 'visible commentary/body text' in progress
    assert 'tool titles and hidden reasoning do not count' in progress
    assert 'Do not silently chain commands' in progress
    assert '30 seconds' in progress
    assert 'Do not poll delegated work' in progress
    assert 'even if persona/style rules discourage process narration' in progress
    assert "Speak as a familiar collaborator" in progress
    assert "Avoid tool names, commands, internal labels, and log-like status phrases" in progress
    assert "Do not repeat greetings, the user's request, or previous announcements" in progress
    for example in ("Let me check what you've asked me to keep in mind.", "I'll look back at what we discussed.",
                    "I'll check how those changes are coming along.", "I'll pass these changes along."):
        assert example in progress
    assert "Always express them naturally in the user's language and configured persona" in progress
    assert 'do not default to English or copy them mechanically' in progress
    assert 'Good / avoid pairs' in progress
    assert 'Running memory_search' in progress
    assert 'Step 1 complete; proceeding to step 2' in progress
    assert 'Hello again, dear user' in progress


def test_delegation_instructions_use_markdown_bullets(setup, monkeypatch):
    from services import customization_workspace

    _, service = setup
    monkeypatch.setattr(customization_workspace, 'is_default_workspace', lambda p: True)
    service.save_profile(service.DigitalPersonProfile(enabled=True))
    prompt = service.prompt_parts_for_project(SimpleNamespace(id='home'))['project_delegation']
    reference = (Path(__file__).parent.parent / 'data/skills/workstep-cli/references/digital-person.md').read_text()
    for text in (prompt, reference):
        assert 'Markdown bullet list' in text
        assert 'one `- ` item per line' in text
        assert 'real newlines' in text
        assert 'goal, requirements, constraints, and acceptance criteria' in text


def test_person_prompt_only_in_fixed_workspace_and_when_enabled(setup, monkeypatch):
    from services import customization_workspace
    from services.digital_person import DigitalPersonProfile
    _, service = setup
    monkeypatch.setattr(customization_workspace, "is_default_workspace", lambda p: p.id == "home")
    home, other = SimpleNamespace(id="home"), SimpleNamespace(id="other")
    profile = DigitalPersonProfile(enabled=True, name="小研", duties="复查证据", personality="直接")
    service.save_profile(profile)
    prompt = service.prompt_for_project(home)
    assert "复查证据" in prompt
    assert "<memory_retrieval>\nBefore answering or acting" in prompt
    assert "<everyday_conversation>\nAnswer everyday requests directly" in prompt
    assert "<project_delegation>\nHARD BOUNDARY: Never modify code" in prompt
    assert "workstep-cli skill" in prompt
    assert 'historical recall or stored knowledge missing from context' in prompt
    assert 'references/memory.md' in prompt and 'references/transport.md' in prompt
    assert "read the workstep-cli skill's SKILL.md" in prompt
    assert 'documented invocation for this runtime' in prompt
    assert prompt.count('documented invocation for this runtime for all CLI operations') == 1
    assert 'through the same documented invocation' not in prompt
    assert 'through that invocation' not in prompt
    assert 'through the documented CLI invocation' not in prompt
    assert 'skill name, not an executable' in prompt
    assert 'workstep-cli memory' not in prompt
    assert 'workstep-cli digital-person' not in prompt
    assert 'workstep-cli schedule' not in prompt
    assert 'digital-hub info' in prompt
    assert '<digital_hub_identity>' in prompt
    assert 'digital-hub remember' in prompt and 'schedule create' in prompt
    assert 'For overviews, omit --with-sources' in prompt
    assert "first list the current message sender's saved preferences" in prompt
    assert "The response owner identifies the sender for every entry" in prompt
    assert "memory preferences --self --json" in prompt and "next_cursor" in prompt
    assert 'memory preferences --sender-name' in prompt
    assert 'memory search --person' in prompt
    assert 'Name matches are candidates' in prompt
    assert "HARD BOUNDARY" in prompt
    assert "Answer everyday requests directly" in prompt
    assert "checking the time or weather, casual conversation, and writing poems" in prompt
    assert "Prefer short sentences or a simple list" in prompt
    assert "Use Markdown tables only when the user requests one or a side-by-side comparison materially improves clarity" in prompt
    assert "read-only lookups" in prompt
    assert "Never modify code or create, edit, or delete files in this conversation" in prompt
    assert "MUST run in a separate execution session" in prompt
    assert "For one-off project work without a suitable existing workflow, delegate directly to an execution conversation" in prompt
    assert 'tracked delegation with --workflow' in prompt
    assert 'The word task alone, in any language, does not select a workflow task' in prompt
    assert 'workflow list --project' in prompt and 'workflow get --project' in prompt
    assert 'Match the goal, step responsibilities, inputs and deliverables' in prompt
    assert 'Do not ask the user to choose between a conversation and a task' in prompt
    assert '--target-task together with --continue-from' in prompt
    assert 'finished step or coordinator reply does not mean the task is complete' in prompt
    assert "Create a workflow only when the user explicitly asks for one" in prompt
    assert "Before delegating, determine which project should own the work" in prompt
    assert "Honor the user's explicit project choice" in prompt
    assert "ask the user which project to use and wait before creating the execution session" in prompt
    assert "continue it in the existing execution conversation" in prompt
    assert "tracked delegation with --target-session" in prompt
    assert "queue the new instruction without interrupting the current turn" in prompt
    assert "If unsure whether to continue a prior task or start a new one, ask the user and wait" in prompt
    assert "If delegation fails, report the blocker" in prompt
    assert "workstep digital-person delegate" not in prompt
    assert "workstep project list" not in prompt
    assert "workstep context get" not in prompt
    assert "workstep_delegate_digital_person" not in prompt
    assert service.prompt_for_project(other) == ""
    service.save_profile(profile.model_copy(update={"enabled": False}))
    assert service.prompt_for_project(home) == ""


async def test_identity_reaches_engine_changes_on_resume_and_does_not_pollute_settings(chat_module, monkeypatch):
    from tests.test_chat_role_binding import install_engine, send
    from services.digital_person import DigitalPersonProfile, StandingMemoryDraft, append_standing_memory, save_profile
    from services import customization_workspace
    module, _, _, project, store = chat_module
    monkeypatch.setattr('services.digital_person.config_store', store)
    monkeypatch.setattr(customization_workspace, "is_default_workspace", lambda p: p.id == project.id)
    save_profile(DigitalPersonProfile(enabled=True, name="小研", duties="IDENTITY ORIGINAL"))
    sid = module.create_session(project.id)['id']
    monkeypatch.setattr(module, '_digital_person_session_kind', lambda *_: 'main')
    calls, _ = install_engine(module, monkeypatch)
    assert await send(module, project, sid, 'first') == 'completed'
    assert 'IDENTITY ORIGINAL' in calls[-1]
    assert module.get_system_prompt(project.id) == ''
    save_profile(DigitalPersonProfile(enabled=True, duties="IDENTITY UPDATED"))
    assert await asyncio.to_thread(append_standing_memory, StandingMemoryDraft(rule="RULE UPDATED"))
    assert await send(module, project, sid, 'changed') == 'completed'
    assert 'IDENTITY UPDATED' in calls[-1] and 'IDENTITY ORIGINAL' not in calls[-1]
    assert 'RULE UPDATED' in calls[-1]
    save_profile(DigitalPersonProfile(enabled=False))
    assert await send(module, project, sid, 'off') == 'completed'
    assert 'Digital hub mode is disabled' in calls[-1] and 'IDENTITY UPDATED' not in calls[-1]


@pytest.mark.parametrize('engine', ['codex_sdk', 'codex'])
async def test_main_session_refreshes_standing_memory_on_resume(chat_module, monkeypatch, engine):
    import main
    from api.digital_person import router
    from engines.codex import CodexEngine
    from engines.codex_sdk import CodexSDKEngine
    from engines.core.events import compacted_event, usage_update_event
    from services import customization_workspace, digital_person
    from services.digital_person_runtime import read_state, write_state
    from tests.test_chat_role_binding import send
    from tests.test_chat_session import FakeEngine, _wait_turn

    module, bus, manager, project, store = chat_module
    monkeypatch.setattr(digital_person, 'config_store', store)
    monkeypatch.setattr(main, 'event_bus', bus)
    monkeypatch.setattr(customization_workspace, 'is_default_workspace', lambda p: p.id == project.id)
    monkeypatch.setattr(FakeEngine, 'supports_resume', True)
    digital_person.save_profile(digital_person.DigitalPersonProfile(enabled=True, standing_agreements='INITIAL MEMORY'))
    sid = module.create_session(project.id, engine=engine)['id']

    def register_main(_project):
        state = read_state(project.id)
        state['main_session_id'] = sid
        write_state(project.id, state)

    await manager.run_db(project.id, register_main)
    notices = bus.subscribe(lambda event: event.get('name') == 'workstep.digital_person_changed')
    calls = []
    reported_events = []
    initial_sent, finish_initial = asyncio.Event(), asyncio.Event()
    adapter = CodexSDKEngine() if engine == 'codex_sdk' else CodexEngine()

    async def invoke(session, turn, callback, engine, model, cwd, prompt, session_id, **kwargs):
        each_turn = kwargs.get('system_prompt_each_turn', False)
        prepared = await adapter._prepare_prompt_input(
            {'prompt': prompt, 'session_id': session_id}, kwargs.get('system_prompt'), each_turn=each_turn,
        )
        actual_input = adapter._prompt_input_event(prepared)
        calls.append((session_id, prepared.get('system_prompt') or prepared['prompt'], each_turn))
        await callback(actual_input)
        if len(calls) == 1:
            initial_sent.set()
            await asyncio.wait_for(finish_initial.wait(), 3)
        for event in reported_events:
            await callback(event)
        return '完成', [event.to_dict() for event in reported_events], session_id or f'native-{len(calls)}'

    monkeypatch.setattr(module, '_invoke_with_idle_watchdog', invoke)
    app = FastAPI()
    app.include_router(router)
    path = '/api/digital-person/standing-memory'

    active_thread = None

    async def turn(key, *events, refresh=False, rebuild=False):
        nonlocal active_thread
        reported_events[:] = events
        assert await send(module, project, sid, key) == 'completed'
        native_thread, prompt, each_turn = calls[-1]
        assert native_thread == (None if rebuild else active_thread)
        active_thread = native_thread or f'native-{len(calls)}'
        assert each_turn is refresh
        if not refresh:
            assert '<standing_agreements>' not in prompt
        return prompt

    def usage(used, size=None, *, exact=True):
        return usage_update_event({}, used=used, size=size, context_snapshot=exact)

    async with AsyncClient(transport=ASGITransport(app), base_url='http://test') as client:
        initial = asyncio.create_task(turn('initial', refresh=True))
        try:
            await asyncio.wait_for(initial_sent.wait(), 2)
            assert (await client.post(path, json={'rule': 'APPENDED MEMORY'})).json()['added']
            assert notices.get_nowait()['value'] == {}
        finally:
            finish_initial.set()
            initial_prompt = await initial
        assert 'INITIAL MEMORY' in initial_prompt and 'APPENDED MEMORY' not in initial_prompt
        appended = await turn('append', refresh=True, rebuild=engine == 'codex_sdk')
        assert 'INITIAL MEMORY' in appended and 'APPENDED MEMORY' in appended

        assert (await client.put(path, json={'standing_agreements': 'NEW MEMORY'})).status_code == 200
        assert notices.get_nowait()['value'] == {}
        updated = await turn('replace', refresh=True, rebuild=engine == 'codex_sdk')
        assert 'NEW MEMORY' in updated
        assert 'INITIAL MEMORY' not in updated and 'APPENDED MEMORY' not in updated

        await turn('below', usage(59, 100))
        await turn('untrusted', usage(900), usage(90, 100, exact=False), usage(101, 100))
        if engine == 'codex_sdk':
            await turn('hit', usage(60, 100))
            assert 'NEW MEMORY' in await turn('refresh', usage(80, 100), refresh=True)
            await turn('still-high', usage(70, 100))
        reported_events[:] = [compacted_event()]
        compact = await manager.run_db(project.id, lambda _: module.submit_message(
            project.id, sid, '/compact', 'compact-1', schedule=False,
        ))
        module.start_queued_turn(compact.turn_id)
        assert await _wait_turn(module, compact.turn_id) == 'completed'
        assert calls[-1][:2] == (active_thread, '/compact')
        assert 'NEW MEMORY' in await turn('after-compaction', usage(20, 100), refresh=True)
        if engine == 'codex_sdk':
            await turn('hit-again', usage(60, 100))
            assert 'NEW MEMORY' in await turn('refresh-again', refresh=True)
            await turn('no-repeat')

        assert (await client.put(path, json={'standing_agreements': ''})).status_code == 200
        assert notices.get_nowait()['value'] == {}
        cleared = await turn('clear', refresh=True, rebuild=engine == 'codex_sdk')
        assert 'NEW MEMORY' not in cleared
        assert '<standing_agreements>' not in cleared


async def test_host_config_is_independent_of_retired_install_capability(setup, monkeypatch):
    import main
    from services.gateway_client.policy import ManagedPolicyCache
    from services.remote_access import ActorSnapshot, actor_context
    app, _ = setup
    monkeypatch.setattr(main, 'gateway_client', SimpleNamespace(managed_config=object(), policy_cache=ManagedPolicyCache()))
    with actor_context(ActorSnapshot('u', 'user', 'd', 'device', 'managed')):
        async with AsyncClient(transport=ASGITransport(app), base_url='http://test') as client:
            response = await client.get('/api/digital-person')
            assert response.status_code == 200
            assert (await client.put('/api/digital-person', json=response.json())).status_code == 200
            path = '/api/digital-person/standing-memory'
            assert (await client.put(path, json={'standing_agreements': '新约定'})).status_code == 200
            assert (await client.get(path)).json() == {'standing_agreements': '新约定'}


async def test_voice_wake_draft_persists_without_claiming_listener(setup):
    app, service = setup
    async with AsyncClient(transport=ASGITransport(app), base_url='http://test') as client:
        response = await client.get('/api/digital-person/voice-wake')
        assert response.status_code == 200
        assert response.json()['listening'] is False
        response = await client.put('/api/digital-person/voice-wake', json={'keyword':'你好小舟','sensitivity':'high'})
        assert response.status_code == 200
        service.config_store._cache = None
        result = (await client.get('/api/digital-person/voice-wake')).json()
        assert result['keyword'] == '你好小舟'
        assert result['available'] is False and result['listening'] is False
        for payload in ({'keyword':' '}, {'sensitivity':'invalid'}, {'enabled':True}):
            assert (await client.put('/api/digital-person/voice-wake', json=payload)).status_code == 422


async def test_wake_audio_is_generated_on_save_and_reused_by_another_client(setup, tmp_path, monkeypatch):
    from api import digital_person
    from services.wake_audio import WakeAudioCache

    app, service = setup
    release = asyncio.Event()
    generated = []
    quiet = [800, -800] * 1000 + [13000]
    quiet_audio = base64.b64encode(struct.pack(f'<{len(quiet)}h', *quiet)).decode()

    def assert_normalized(chunks):
        raw = base64.b64decode(chunks[0]['audio'])
        samples = struct.unpack(f'<{len(quiet)}h', raw)
        rms = math.sqrt(sum(value * value for value in samples) / len(samples)) / 32768
        assert .15 <= rms <= .17
        assert max(map(abs, samples)) <= .9 * 32768

    class Speech:
        async def settings(self):
            return {'mode': 'cloud', 'voice': 'sample', 'rate': 1, 'volume': 1}

        async def start(self, project, owner, text, *, settings_snapshot):
            generated.append(text)
            return {'id': 'wake'}

        async def next(self, sid, project, owner):
            await release.wait()
            return {'done': True, 'audio': quiet_audio, 'format': 'pcm', 'sample_rate': 24000}

        async def cancel(self, sid, project, owner):
            pass

    speech = Speech()
    cache = WakeAudioCache(tmp_path / 'wake-audio.json', speech)
    monkeypatch.setattr(digital_person, 'wake_audio', cache)
    async with AsyncClient(transport=ASGITransport(app), base_url='http://desktop') as desktop:
        response = await desktop.put('/api/digital-person/voice-wake', json={
            'keyword': '你好小研', 'sound_enabled': True, 'greeting': '我在，您说',
        })
        assert response.status_code == 200
        assert (await desktop.get('/api/digital-person/voice-wake/audio')).json()['status'] == 'pending'
        assert generated == ['我在，您说']
        release.set()
        await cache.task
        assert (await desktop.put('/api/digital-person/voice-wake', json={'keyword': '小研你好'})).status_code == 200

    legacy = json.loads(cache.path.read_text())
    legacy.pop('normalized')
    legacy['chunks'][0]['audio'] = quiet_audio
    cache.path.write_text(json.dumps(legacy))
    service.config_store.invalidate()
    monkeypatch.setattr(digital_person, 'wake_audio', WakeAudioCache(tmp_path / 'wake-audio.json', speech))
    async with AsyncClient(transport=ASGITransport(app), base_url='http://phone') as phone:
        config = (await phone.get('/api/digital-person/voice-wake')).json()
        assert config['greeting'] == '我在，您说' and config['sound_enabled']
        audio = (await phone.get('/api/digital-person/voice-wake/audio')).json()
        assert audio['status'] == 'ready'
        assert audio['normalized'] is True
        assert_normalized(audio['chunks'])
        assert generated == ['我在，您说']
        release.clear()
        greeting = '您好 |  | 有何贵干｜您好'
        assert (await phone.put('/api/digital-person/voice-wake', json={'greeting': greeting})).status_code == 200
        pending = (await phone.get('/api/digital-person/voice-wake/audio')).json()
        assert pending == {'status': 'pending', 'text': greeting}
        entered, allow_write = threading.Event(), threading.Event()
        write = digital_person.wake_audio._write

        def slow_write(*args):
            entered.set()
            if not allow_write.wait(timeout=2):
                raise TimeoutError('cache write blocked the event loop')
            write(*args)

        monkeypatch.setattr(digital_person.wake_audio, '_write', slow_write)
        release.set()
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            config = await asyncio.wait_for(phone.get('/api/digital-person/voice-wake'), timeout=1)
            assert config.json()['greeting'] == greeting
        finally:
            allow_write.set()
        await digital_person.wake_audio.task
        ready = (await phone.get('/api/digital-person/voice-wake/audio')).json()
        assert ready['text'] == greeting
        assert ready['normalized'] is True
        assert [(item['text'], item['chunks']) for item in ready['alternatives']] == [
            (text, audio['chunks']) for text in ('您好', '有何贵干')
        ]
        assert generated == ['我在，您说', '您好', '有何贵干']
        assert (await phone.put('/api/digital-person/voice-wake', json={'sound_enabled': False})).status_code == 200
        assert (await phone.get('/api/digital-person/voice-wake/audio')).json()['status'] == 'none'
        assert not (tmp_path / 'wake-audio.json').exists()


@pytest.mark.parametrize('endpoint,changes', [
    ('/api/digital-person', {'name': '新名字'}),
    ('/api/digital-person', {'enabled': False}),
    ('/api/digital-person', {'duties': '未保存的新职责'}),
    ('/api/digital-person/voice-wake', {'keyword': '你好小舟', 'sensitivity': 'high'}),
])
@pytest.mark.parametrize('existing', [False, True])
async def test_failed_disk_write_preserves_active_config_and_allows_retry(setup, monkeypatch, endpoint, changes, existing):
    from services import config, customization_workspace
    app, service = setup
    monkeypatch.setattr(customization_workspace, 'is_default_workspace', lambda p: True)
    async with AsyncClient(transport=ASGITransport(app), base_url='http://test') as client:
        before = (await client.get(endpoint)).json()
        if existing:
            seed = {k: v for k, v in before.items() if k not in {'available', 'listening'}}
            if endpoint == '/api/digital-person':
                seed['enabled'] = True
            assert (await client.put(endpoint, json=seed)).status_code == 200
            before = (await client.get(endpoint)).json()
        payload = {k: v for k, v in before.items() if k not in {'available', 'listening'}}
        payload.update(changes)
        if not existing and changes == {'enabled': False}:
            payload['enabled'] = True
        prompt_before = service.prompt_for_project(SimpleNamespace(id='home'))
        def fail_replace(*args):
            raise OSError('synthetic disk replacement failure')
        with monkeypatch.context() as failure:
            failure.setattr(config.os, 'replace', fail_replace)
            assert (await client.put(endpoint, json=payload)).status_code == 503
            assert (await client.get(endpoint)).json() == before
            assert service.prompt_for_project(SimpleNamespace(id='home')) == prompt_before
        service.config_store._cache = None
        assert (await client.get(endpoint)).json() == before
        assert not list(config.CONFIG_DIR.glob('*.tmp'))
        assert (await client.put(endpoint, json=payload)).status_code == 200
        service.config_store._cache = None
        after = (await client.get(endpoint)).json()
        assert all(after[k] == v for k, v in payload.items() if k != 'identity_setup')


@pytest.mark.parametrize("channel", [False, True])
def test_digital_person_engine_defaults_are_independent(chat_module, monkeypatch, channel):
    from services import digital_person, customization_workspace
    from agent_assistants.channel_chat import ChannelChatModule
    module, bus, projects, project, store = chat_module
    if channel:
        module = ChannelChatModule(bus, projects)
    monkeypatch.setattr(customization_workspace, "is_default_workspace", lambda p: p.id == project.id)
    store.set("digital_person", {"enabled": True})
    store.set("assistant_defaults", {
        "digital_person": {"engine": "fake-chat", "model": "digital-model", "fast_model": "digital-fast", "vision_model": "digital-vision"},
        module._config.name: {"engine": "fake-chat", "model": "ordinary-model"},
    })
    session = module.create_session(project.id)
    assert session["model"] == ("digital-model" if channel else "ordinary-model")
    assert session["fast_model"] == ("digital-fast" if channel else "ordinary-model")
    assert session["vision_model"] == ("digital-vision" if channel else None)
    store.set("digital_person", {"enabled": False})
    assert module.create_session(project.id)["model"] == "ordinary-model"


@pytest.mark.parametrize("channel", [False, True])
async def test_digital_engine_parameters_reach_runtime(chat_module, monkeypatch, channel):
    from services import customization_workspace
    from agent_assistants.channel_chat import ChannelChatModule
    from tests.test_chat_role_binding import send
    module, bus, projects, project, store = chat_module
    if channel:
        module = ChannelChatModule(bus, projects)
    monkeypatch.setattr('services.digital_person.config_store', store)
    monkeypatch.setattr(customization_workspace, 'is_default_workspace', lambda p: p.id == project.id)
    store.set('digital_person', {'enabled': True})
    store.set('assistant_defaults', {
        'digital_person': {'engine': 'claude', 'model': 'digital', 'thinking_effort': 'high'},
        module._config.name: {'engine': 'codex', 'model': 'ordinary', 'thinking_effort': 'low'},
    })
    calls = []
    async def invoke(engine, model, *args, **kwargs):
        calls.append((engine, model, kwargs.get('thinking_effort'), kwargs.get('workstep_tools')))
        return 'done', [], 'thread'
    monkeypatch.setattr('agent_assistants.base.invoke_engine', invoke)
    row = await projects.run_db(project.id, lambda _: module.create_session(project.id))
    assert await send(module, project, row['id'], 'engine-check') == 'completed'
    assert calls == ([('claude', 'digital', 'high', True)] if channel else [('codex', 'ordinary', 'low', True)])

async def test_live_role_reference_updates_without_copying_profile(chat_module,monkeypatch):
    from services import digital_person,customization_workspace
    _,_,_,project,store=chat_module
    monkeypatch.setattr(digital_person,'config_store',store)
    monkeypatch.setattr(customization_workspace,'is_default_workspace',lambda p:True)
    role={'name':'研发','prompt':'先确认需求'}
    monkeypatch.setattr('agent_assistants.chat_roles.resolve_binding',lambda _, **kwargs: (role['name'],role['prompt']))
    digital_person.save_profile(digital_person.DigitalPersonProfile(enabled=True,role_binding={'kind':'role','id':'rd'}))
    assert '先确认需求' in digital_person.prompt_for_project(project)
    role['prompt']='先核对验收标准'
    assert '先核对验收标准' in digital_person.prompt_for_project(project)


@pytest.mark.parametrize("enabled,home", [(True,True),(False,True),(True,False)])
def test_channel_digital_identity_replaces_legacy_assistant_prompt(chat_module, monkeypatch, enabled, home):
    from agent_assistants.channel_chat import ChannelChatModule
    from services import customization_workspace, digital_person
    ordinary, bus, projects, project, store = chat_module
    monkeypatch.setattr(digital_person, "config_store", store)
    monkeypatch.setattr(customization_workspace, "is_default_workspace", lambda p: home)
    store.set("digital_person", {"enabled":enabled,"name":"小研"})
    store.set('channel_bots', {'sessions': {'bot:single:peer': 'source-session'}})
    module=ChannelChatModule(bus, projects, register=False)
    monkeypatch.setattr(module, "get_system_prompt", lambda _: "项目自定义规则")
    monkeypatch.setattr(ordinary, "get_system_prompt", lambda _: "项目自定义规则")
    monkeypatch.setattr(module, "_role_system_prompt", lambda _: "会话角色规则")
    monkeypatch.setattr(ordinary, "_role_system_prompt", lambda _: "会话角色规则")
    source = "<current_channel_source>\n<sender_name>\nAlice\n</sender_name>\n</current_channel_source>\n"
    monkeypatch.setattr("agent_assistants.channel_chat.build_channel_background", lambda _: source)
    session=SimpleNamespace(project_id=project.id, session_id="source-session", engine="fake-chat",
        resolved_session_id="native", extra={}, messages=[{"role":"user","content":"你好"}])
    rules=module._engine_system_prompt(session)
    if enabled and home:
        assert "Name: 小研" in rules
        assert "WorkStep channel chat assistant" not in rules
        assert "Avoid complex formatting" not in rules
        assert "渠道交互" not in rules
        assert "workstep_bind_channel_group" not in rules
        assert rules == ordinary._engine_system_prompt(session).rstrip("\n") + "\n\n" + source
        assert module._session_system_prompt_each_turn(session) is True
    assert "WorkStep channel chat assistant" not in rules
    assert rules == ordinary._engine_system_prompt(session).rstrip("\n") + "\n\n" + source
    assert "项目自定义规则" in rules
    assert module._system_prompt_for_display(session)==rules
    for prompt in (module._build_prompt(session),module._build_rebuild_prompt(session)):
        assert source not in prompt
        assert "Name: 小研" not in prompt


async def test_identity_tone_persists_and_prompt_does_not_prescribe_reminders(setup,monkeypatch):
    from services import customization_workspace
    app,service=setup
    monkeypatch.setattr(customization_workspace,'is_default_workspace',lambda _:True)
    async with AsyncClient(transport=ASGITransport(app),base_url='http://test') as client:
        profile=(await client.get('/api/digital-person')).json()
        profile.update(enabled=True,role='研发伙伴、项目管家',personality='严谨、耐心、自定义性格',tone='专业克制、自定义语气')
        result=await client.put('/api/digital-person',json=profile)
        assert result.status_code==200
        service.config_store._cache=None
        assert (await client.get('/api/digital-person')).json()['tone']=='专业克制、自定义语气'
        prompt=service.prompt_for_project(SimpleNamespace(id='home'))
        assert 'Role: 研发伙伴、项目管家' in prompt
        assert 'Personality: 严谨、耐心、自定义性格' in prompt
        assert 'Tone: 专业克制、自定义语气' in prompt
        assert '需要提醒时使用现有定时任务工具' not in prompt
        assert '结果核验完成后再回复来源会话' not in prompt
        assert (await client.put('/api/digital-person',json={**profile,'tone':'超'*1001})).status_code==422


async def test_delegation_poll_interval_persists_and_validates_seconds(setup):
    app,service=setup
    async with AsyncClient(transport=ASGITransport(app),base_url='http://test') as client:
        profile=(await client.get('/api/digital-person')).json()
        assert profile['delegation_interval_seconds']==60
        response=await client.put('/api/digital-person',json={**profile,'delegation_interval_seconds':3})
        assert response.status_code==200
        service.config_store._cache=None
        saved=(await client.get('/api/digital-person')).json()
        assert saved['delegation_interval_seconds']==3
        assert saved['proactive_interval_minutes']==5
        for value in (0,301,1.5):
            assert (await client.put('/api/digital-person',json={**profile,'delegation_interval_seconds':value})).status_code==422


async def test_contact_interval_api_is_independent_bounded_and_persistent(setup):
    app,service=setup
    async with AsyncClient(transport=ASGITransport(app),base_url='http://test') as client:
        original=(await client.get('/api/digital-person')).json()
        assert original['proactive_contact_interval_minutes']==5
        payload={**original,'proactive_contact_interval_minutes':30}
        assert (await client.put('/api/digital-person',json=payload)).status_code==200
        service.config_store._cache=None
        saved=(await client.get('/api/digital-person')).json()
        assert saved['proactive_contact_interval_minutes']==30
        assert saved['proactive_interval_minutes']==5
        for invalid in (0,1441):
            assert (await client.put('/api/digital-person',json={**payload,'proactive_contact_interval_minutes':invalid})).status_code==422


async def test_markdown_identity_roundtrip_and_prompt_uses_documents(setup, monkeypatch):
    from services import customization_workspace
    app, service = setup
    monkeypatch.setattr(customization_workspace, 'is_default_workspace', lambda _: True)
    async with AsyncClient(transport=ASGITransport(app), base_url='http://test') as client:
        payload=(await client.get('/api/digital-person')).json()
        payload.update(enabled=True, persona_markdown='## 身份\n私人助理\n\n## 性格\n- 耐心',
                       duties='## 职责\n- 跟进事项',standing_agreements='## 长期约定\n- 先看原型')
        result=await client.put('/api/digital-person',json=payload)
        assert result.status_code==200
        service.config_store._cache=None
        saved=(await client.get('/api/digital-person')).json()
        assert saved['persona_markdown']==payload['persona_markdown']
        text=service.prompt_for_project(SimpleNamespace(id='home'))
        assert payload['persona_markdown'] in text and payload['duties'] in text
        assert payload['standing_agreements'] in text and 'HARD BOUNDARY' in text
        assert 'Duties: ##' not in text and 'Conversation rules: ##' not in text
        assert '<duties>\n'+payload['duties']+'\n</duties>\n' in text
        from services.digital_person_assessment import instruction
        background=instruction(service.get_profile())
        assert payload['persona_markdown'] in background and payload['standing_agreements'] in background
        assert 'Personality: '+payload['personality'] not in text
        assert (await client.put('/api/digital-person',json={**payload,'persona_markdown':'x'*16001})).status_code==422


@pytest.mark.parametrize('boundary', [
    '\n\n## 执行红线\n实际工作必须交给项目执行会话，绝不亲自执行。指派后立即返回，由后台跟进。',
    '\n\n## Execution boundary\nDelegate actual work to a project execution session; never execute it yourself. Return immediately after delegation; the background service follows up.',
])
def test_prompt_omits_only_previous_generated_boundary_and_preserves_custom_markdown(setup, monkeypatch, boundary):
    from services import customization_workspace
    from services.digital_person import DigitalPersonProfile
    _, service = setup
    monkeypatch.setattr(customization_workspace, 'is_default_workspace', lambda _: True)
    old='## 主要职责\n- 跟进事项'+boundary
    service.save_profile(DigitalPersonProfile(enabled=True,persona_markdown='## 身份\n助理',duties=old))
    text=service.prompt_for_project(SimpleNamespace(id='home'))
    assert '## 主要职责\n- 跟进事项' in text
    assert '## 执行红线' not in text
    assert boundary not in text
    assert text.count('HARD BOUNDARY')==1
    custom=old.replace(boundary.split('\n')[-1],'不得发布未经核验的结果。')
    service.save_profile(DigitalPersonProfile(enabled=True,persona_markdown='## 身份\n助理',duties=custom))
    assert custom in service.prompt_for_project(SimpleNamespace(id='home'))


def test_identity_xml_sections_preserve_user_markdown():
    from services.digital_person import DigitalPersonProfile, profile_documents
    from services.digital_person_assessment import instruction
    profile = DigitalPersonProfile(
        persona_markdown='## 身份\n讨论 <task> 标签',
        duties='## 职责\n跟进事项', standing_agreements='## 回复规则\n简短',
    )
    documents = profile_documents(profile)
    for tag, content in [('persona', profile.persona_markdown), ('duties', profile.duties),
                         ('standing_agreements', profile.standing_agreements)]:
        assert f'<{tag}>\n{content}\n</{tag}>\n' in documents
    assessment = instruction(profile)
    assert assessment.startswith('<digital_hub_identity>\n')
    assert '</digital_hub_identity>\n' in assessment
    assert '<background_assessment>\n' in assessment
    assert assessment.endswith('</background_assessment>\n')
    assert '<json>{"decision":"silent","summary":"","source_ids":[]}</json>' in assessment
