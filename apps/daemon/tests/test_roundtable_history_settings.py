"""The global history setting controls roundtable snapshots and older-page access."""
import asyncio
import threading

import pytest

from tests.test_roundtable_integration import create, route, roundtable_api, snapshot, successful  # noqa: F401


@pytest.mark.anyio
@pytest.mark.parametrize("page_size", [1, 20, 40, 300])
async def test_roundtable_snapshot_uses_shared_history_setting(roundtable_api, monkeypatch, page_size):
    import main
    from agent_assistants import roundtable_store as store
    from services.config import config_store

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")

    def seed(_project):
        def add(row, state):
            member = store.member('old-member', 'Old member', 'reviewer')
            state['members'][member['id']] = member
            store.add_message(row, 'assistant', 'Older member reply', actor=member)
            for i in range(41):
                store.add_message(row, 'user', f'Message {i}')
        store.update(project.id, session, add)
    await main.project_manager.run_db(project.id, seed)
    monkeypatch.setattr(config_store, 'get_message_history_page_size', lambda: page_size)
    state = await snapshot(client, project, session)
    assert len(state['messages']) == min(43, page_size)
    assert state['history_page_size'] == page_size
    assert state['has_older_messages'] == (page_size < 43)
    assert state['messages'][-1]['content'] == 'Message 40'
    assert state['latest_message_by_member']['old-member']
    assert next(member for member in state['members'] if member['id'] == 'old-member')['has_spoken']
    if page_size < 43:
        page = successful(await client.get(f'/api/chat-sessions/{session}', params={
            'project_id': project.id, 'limit': page_size, 'offset': page_size,
        }))
        assert len(page['messages']) == min(page_size, 43 - page_size)
        assert not ({message['id'] for message in page['messages']} & {message['id'] for message in state['messages']})
    monkeypatch.setattr(config_store, 'get_message_history_page_size', lambda: 3)
    assert len((await snapshot(client, project, session))['messages']) == 3


@pytest.mark.anyio
async def test_roundtable_history_setting_read_does_not_block_health(roundtable_api, monkeypatch):
    from services.config import config_store

    client, project, _ = roundtable_api
    session = await create(client, project, kind="roundtable")
    entered, release = threading.Event(), threading.Event()
    def slow():
        entered.set()
        release.wait(2)
        return 20
    monkeypatch.setattr(config_store, 'get_message_history_page_size', slow)
    pending = asyncio.create_task(client.get(route(session), params={'project_id': project.id}))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        assert (await asyncio.wait_for(client.get('/api/health'), .25)).status_code == 200
        assert not pending.done()
    finally:
        release.set()
        successful(await pending)
