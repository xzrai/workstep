"""Roundtable shared composer capabilities reach the public conversation."""
import json
import pytest

from tests.test_roundtable_integration import CHAT, direct_answer, roundtable_api, successful
from tests.test_roundtable_prompts import _send_and_wait


@pytest.mark.anyio
async def test_roundtable_preserves_interactive_events_and_public_connector_scope(roundtable_api, monkeypatch):
    from agent_assistants import roundtable_model
    from engines.core.events import InternalEvent
    from services.conversation_context import current_conversation

    client, project, _ = roundtable_api
    session = successful(await client.post(CHAT, json={
        "project_id": project.id, "kind": "roundtable", "engine": "tau",
    }))["id"]
    identities = []
    event_data = {
        "async_question": {"source_item_id": "parity-question", "questions": [{"title": "Choose", "options": ["A", "B"]}]},
        "a2ui": {"payload": {"version": "v0.9.1", "deleteSurface": {"surfaceId": "parity"}}},
        "available_commands_update": {"available_commands": [{"name": "native-parity"}]},
    }

    async def invoke(engine_id, model, cwd, prompt, session_id, on_event, **kwargs):
        identities.append(current_conversation())
        events = [{"type": kind, "data": data} for kind, data in event_data.items()]
        for event in events:
            await on_event(InternalEvent(**event))
        return '<json>\n' + json.dumps(direct_answer('检查能力', '已检查')) + '\n</json>', events, 'native-parity'

    monkeypatch.setattr(roundtable_model, 'invoke_engine', invoke)
    state = await _send_and_wait(client, project, session, '检查能力', 'parity')
    assert identities and all(item['project_id'] == project.id and item['session_id'] == session for item in identities)
    reply = next(item for item in state['messages'] if item['role'] == 'assistant' and item['content'] == '已检查')
    names = {event.get('name') for event in reply['events']}
    assert {'workstep.async_question', 'a2ui.surface', 'workstep.available_commands_update'} <= names
    # Both individual-message and paginated history reads keep actionable UI.
    for endpoint in (f'{CHAT}/{session}/messages/{reply["id"]}', f'{CHAT}/{session}'):
        result = successful(await client.get(endpoint, params={"project_id": project.id}))
        message = result if 'messages' not in result else next(item for item in result['messages'] if item['id'] == reply['id'])
        assert names <= {event.get('name') for event in message['events']}
