"""Browser panel and private connector calls share the same authenticated session."""
import asyncio
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from services import digital_person_browser
from services.digital_browser_panel import browser_panel
from services.local_cli import local_cli_authenticated

router = APIRouter(prefix='/browser/panel')


class PanelAction(BaseModel):
    model_config = ConfigDict(extra='forbid')
    operation: Literal['frame', 'take', 'release', 'clear', 'navigate', 'click', 'scroll', 'text', 'key']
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
    project: str
    session: str
    operation: Literal['identify', 'navigate', 'snapshot', 'click', 'fill', 'key']
    url: str = Field(default='', max_length=4096)
    selector: str = Field(default='', max_length=1024)
    text: str = Field(default='', max_length=4096)
    key: Literal['Enter', 'Tab', 'Backspace', 'Escape', 'ArrowUp', 'ArrowDown'] = 'Enter'


async def _identity():
    from api.digital_person import runtime
    session = await runtime().main_session()
    return session['project_id'], session['id']


@router.post('')
async def panel_action(body: PanelAction, request: Request, response: Response):
    from api.desktop_security import browser_origin_allowed
    if request.headers.get('origin') and not browser_origin_allowed(request):
        raise HTTPException(403, 'Same-origin browser panel required')
    response.headers['Cache-Control'] = 'no-store'
    try:
        return await browser_panel.view(body.operation, body.model_dump(exclude={'operation', 'viewer'}),
                                        body.viewer)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except (OSError, TimeoutError) as exc:
        raise HTTPException(503, 'Browser unavailable') from exc


@router.post('/agent')
async def agent_action(body: AgentAction, request: Request):
    if not local_cli_authenticated(request):
        raise HTTPException(403, 'Local connector required')
    identity = await _identity()
    matches = (body.project, body.session) == identity
    if body.operation == 'identify':
        return {'shared': matches}
    if not matches:
        raise HTTPException(403, 'Browser session scope mismatch')
    state = await asyncio.to_thread(digital_person_browser.config_store.get, digital_person_browser.KEY, {})
    if not state.get('enabled'):
        raise HTTPException(403, 'Browser operation is disabled')
    if body.operation in ('click', 'fill') and not body.selector.strip():
        raise HTTPException(422, 'A page selector is required')
    try:
        return await browser_panel.agent(body.operation, body.model_dump(exclude={'project', 'session', 'operation'}))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except (OSError, TimeoutError) as exc:
        raise HTTPException(503, 'Browser unavailable') from exc
