"""Save digital-person defaults together with their registered conversation."""
import json

from models.chat_session import ChatMessage, ChatSession, ProjectSetting
from models.fields import utc_now
from services.business_ids import new_id
from services.digital_person_runtime import read_state
from services.project_settings import get_project_setting

PENDING_REFLECTION_CONFIG = 'pending_reflection_config'


def _registered_session(project_id, reflection):
    state = read_state(project_id)
    if reflection:
        legacy = list((state.get('check_sessions_by_scope') or {}).values())
        known = list(dict.fromkeys(state.get('check_sessions', []) + legacy))
        session_id = state.get('check_session_id') or (known[-1] if known else None)
        if session_id == state.get('main_session_id'):
            return None
    else:
        session_id = state.get('main_session_id')
    if session_id:
        return ChatSession.get_or_none(
            ChatSession.id == session_id, ChatSession.archived == False,
            ChatSession.project_id == project_id,
        )
    return None


def _reflection_busy(runtime, row):
    return runtime._active_check is not None or any(
        state.get('session_id') == row.id and state.get('status') in {'queued', 'running', 'stopping'}
        for state in runtime.chats._turn_states.values()
    ) or ChatMessage.select().where(
        ChatMessage.session == row, ChatMessage.status.in_(['queued', 'running', 'stopping']),
    ).exists()


def _sync_session(runtime, row, selection, finish):
    project_id = row.project_id
    endpoint_changed = (row.engine != selection['engine']
                        or (row.provider_id or '') != selection['provider_id'])
    session = runtime.chats._sessions.get(runtime.chats._session_identity(project_id, row.id)[0])
    previous = {key: getattr(session, key) for key in (
        'engine', 'model', 'fast_model', 'vision_model', 'resolved_session_id',
        'engine_state', 'session_provider',
    )} if session is not None else {}
    if session is not None:
        previous['extra'] = dict(session.extra)
    try:
        with ChatSession._meta.database.atomic():
            if endpoint_changed:
                runtime.chats.handoff_session(
                    project_id, row.id, engine=selection['engine'],
                    provider_id=selection['provider_id'], context_mode='smart',
                    **{key: selection[key] for key in ('model', 'fast_model', 'vision_model')},
                )
            snapshot = runtime.chats.update_execution_config(project_id, row.id, {
                key: selection[key] for key in ('model', 'fast_model', 'vision_model', 'thinking_effort')
            })
            saved = finish()
    except Exception:
        # Handoff also updates an idle in-memory session; roll it back with SQLite.
        for key, value in previous.items():
            setattr(session, key, value)
        raise
    return saved, snapshot, endpoint_changed


def sync_pending_reflection_config(runtime, project_id):
    """Apply the latest deferred save inside the project DB executor once idle."""
    pending = get_project_setting(project_id, PENDING_REFLECTION_CONFIG)
    if pending is None:
        return None
    deferred = json.loads(pending.value_json)
    row = _registered_session(project_id, reflection=True)
    if row is None or row.id != deferred['session_id']:
        pending.delete_instance()
        return None
    if _reflection_busy(runtime, row):
        return None
    _, snapshot, _ = _sync_session(runtime, row, deferred['selection'], pending.delete_instance)
    return snapshot


async def save_execution_config(runtime, name: str, selection: dict, save_defaults):
    home = await runtime.home()
    reflection = name == 'digital_person_reflection'

    def operation(_):
        row = _registered_session(home.id, reflection)
        if row is None:
            return save_defaults(), None, False
        pending = get_project_setting(home.id, PENDING_REFLECTION_CONFIG) if reflection else None
        if reflection and _reflection_busy(runtime, row):
            # Keep the active round and its retries on their original endpoint.
            with ProjectSetting._meta.database.atomic():
                value = json.dumps({'session_id': row.id, 'selection': selection})
                if pending is None:
                    ProjectSetting.create(id=new_id(home.id), project_id=home.id,
                                          key=PENDING_REFLECTION_CONFIG, value_json=value, updated_at=utc_now())
                else:
                    pending.value_json = value
                    pending.updated_at = utc_now()
                    pending.save()
                return save_defaults(), None, False

        def finish():
            if pending is not None:
                pending.delete_instance()
            return save_defaults()

        return _sync_session(runtime, row, selection, finish)

    saved, snapshot, endpoint_changed = await runtime.projects.run_db(home.id, operation)
    if snapshot is not None:
        if endpoint_changed and not reflection:
            from services.chat_session_retention import release_main_session_retention
            await release_main_session_retention(home.id, snapshot['id'])
        await runtime.chats.publish_execution_config(snapshot)
    return saved
