"""Browser panel and private connector calls share the same authenticated session."""
import asyncio
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from services import digital_person_browser
from services.digital_browser_panel import browser_panel
from services.local_cli import local_cli_authenticated
from models.chat_session import ChatSession

router = APIRouter(prefix='/browser/panel')


class PanelAction(BaseModel):
    model_config = ConfigDict(extra='forbid')
    operation: Literal['frame', 'take', 'release', 'clear', 'new_tab', 'close_tab', 'navigate', 'back', 'forward', 'click', 'scroll', 'text', 'key']
    project: str = Field(default='', max_length=128)
    session: str = Field(default='', max_length=256)
    tab_id: str = Field(default='', pattern=r'^(?:[a-f0-9]{32})?$')
    viewport_width: int | None = Field(default=None, ge=240, le=1920)
    viewport_height: int | None = Field(default=None, ge=160, le=1800)
    frame_version: str = Field(default='', max_length=64)
    viewer: str = Field(pattern=r'^[a-zA-Z0-9-]{16,64}$')
    url: str = Field(default='', max_length=4096)
    x: float = Field(default=.5, ge=0, le=1)
    y: float = Field(default=.5, ge=0, le=1)
    dx: float = Field(default=0, ge=-1200, le=1200)
    dy: float = Field(default=0, ge=-1200, le=1200)
    text: str = Field(default='', max_length=4096)
    key: Literal['Enter', 'Tab', 'Shift+Tab', 'Backspace', 'Delete', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'] = 'Enter'


class AgentAction(BaseModel):
    model_config = ConfigDict(extra='forbid')
    project: str = Field(min_length=1, max_length=128)
    session: str = Field(min_length=1, max_length=256)
    operation: Literal['identify', 'navigate', 'snapshot', 'click', 'fill', 'key']
    url: str = Field(default='', max_length=4096)
    selector: str = Field(default='', max_length=1024)
    text: str = Field(default='', max_length=4096)
    key: Literal['Enter', 'Tab', 'Backspace', 'Escape', 'ArrowUp', 'ArrowDown'] = 'Enter'


async def _session_scope(project_id, session_id):
    from main import project_manager
    from services.customization_workspace import is_default_workspace
    from services.digital_person_runtime import read_state

    def resolve(project):
        if not ChatSession.select().where(
            ChatSession.id == session_id, ChatSession.project_id == project_id,
        ).exists():
            raise HTTPException(404, 'Chat session not found')
        if is_default_workspace(project) and read_state(project_id).get('main_session_id') == session_id:
            return None
        return project_id, session_id

    try:
        return await project_manager.run_db(project_id, resolve)
    except ValueError as exc:
        raise HTTPException(404, 'Chat project unavailable') from exc


def _selected_browser(project_id, session_id):
    state = digital_person_browser.config_store.get(digital_person_browser.KEY, {})
    if not state.get('enabled'):
        return False
    return any(item['id'] == state.get('connector_id')
               for item in digital_person_browser.connector_store.selected(project_id, session_id))


@router.post('')
async def panel_action(body: PanelAction, request: Request, response: Response):
    from api.desktop_security import browser_origin_allowed
    if request.headers.get('origin') and not browser_origin_allowed(request):
        raise HTTPException(403, 'Same-origin browser panel required')
    if bool(body.project) != bool(body.session):
        raise HTTPException(422, 'Provide both project and session')
    scope = (body.project, body.session) if body.session else None
    if body.session and body.operation != 'release':
        scope = await _session_scope(body.project, body.session)
    elif body.session and body.operation == 'release':
        # Digital hub uses the default tab. A deleted session can still release its own viewer.
        try:
            scope = await _session_scope(body.project, body.session)
        except HTTPException:
            pass
    response.headers['Cache-Control'] = 'no-store'
    try:
        return await browser_panel.view(
            body.operation, body.model_dump(exclude={'operation', 'viewer', 'project', 'session', 'tab_id'}),
            body.viewer, scope=scope, tab_id=body.tab_id,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except (OSError, TimeoutError) as exc:
        raise HTTPException(503, 'Browser unavailable') from exc


@router.post('/agent')
async def agent_action(body: AgentAction, request: Request):
    if not local_cli_authenticated(request):
        raise HTTPException(403, 'Local connector required')
    allowed = await asyncio.to_thread(_selected_browser, body.project, body.session)
    if not allowed:
        if body.operation == 'identify':
            return {'shared': False}
        raise HTTPException(403, 'Browser connector is not enabled for this session')
    scope = await _session_scope(body.project, body.session)
    if body.operation == 'identify':
        return {'shared': True}
    if body.operation in ('click', 'fill') and not body.selector.strip():
        raise HTTPException(422, 'A page selector is required')
    async def check_access():
        if not await asyncio.to_thread(_selected_browser, body.project, body.session):
            raise HTTPException(403, 'Browser connector is not enabled for this session')
        if await _session_scope(body.project, body.session) != scope:
            raise HTTPException(409, 'Browser session changed')

    try:
        return await browser_panel.agent(
            body.operation, body.model_dump(exclude={'project', 'session', 'operation'}),
            scope=scope, check_access=check_access,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except (OSError, TimeoutError) as exc:
        raise HTTPException(503, 'Browser unavailable') from exc
