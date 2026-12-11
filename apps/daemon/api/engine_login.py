"""Host-only interactive engine login endpoints."""
import asyncio

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from api.project_scope import require_catalog_project
from api.workspace_access import require_local_device
from engines.core.registry import create_engine
from engines.core.provider_accounts import auth_method
from services.config import config_store
from services.engine_login import login_manager

router = APIRouter()


class LoginSessionRequest(BaseModel):
    id: str = Field(min_length=1, max_length=100)


class LoginCodeRequest(LoginSessionRequest):
    code: str = Field(min_length=1, max_length=8192)


def response(state):
    return JSONResponse(state, headers={'Cache-Control': 'no-store'})


def _login_target(engine_id, provider_id):
    engine = create_engine(engine_id)
    if not provider_id:
        return engine, None
    provider = config_store.get_provider(provider_id)
    if provider is None or not provider.get("enabled", True):
        raise HTTPException(404, 'Provider unavailable')
    method = auth_method(engine, provider)
    if method is None or method.credential != 'login':
        raise HTTPException(400, 'Provider does not support interactive login with this engine')
    return engine, provider


def _session_key(engine_id, provider_id, provider=None):
    return (provider["auth_kind"], provider_id) if provider is not None else engine_id


def _quota_login_key(engine_id):
    return f'quota:{engine_id}'


@router.get('/{engine_id}/quota/login', dependencies=[Depends(require_local_device)])
async def quota_login_status(engine_id: str):
    state = await login_manager.poll(_quota_login_key(engine_id))
    if state and state['phase'] in ('starting', 'waiting_code', 'waiting_browser', 'submitting'):
        return response(state)
    engine = await asyncio.to_thread(create_engine, engine_id)
    if engine is not None and engine.SUPPORTS_QUOTA_LOGIN:
        try:
            session = await asyncio.to_thread(engine.create_quota_login_session)
            authenticated = await asyncio.to_thread(session.is_authenticated)
        except Exception:
            raise HTTPException(503, 'Quota login status unavailable') from None
        if authenticated is not None:
            state = {**(state or {'id': '', 'phase': 'idle', 'authorization_url': None, 'error': None}),
                     'authenticated': authenticated}
    return response(state)


@router.post('/{engine_id}/quota/login', dependencies=[Depends(require_local_device)])
async def start_quota_login(engine_id: str):
    engine = await asyncio.to_thread(create_engine, engine_id)
    if engine is None:
        raise HTTPException(404, 'Engine is not installed')
    if not engine.SUPPORTS_QUOTA_LOGIN:
        raise HTTPException(400, 'This engine does not support separate quota login')
    return response(await login_manager.start(_quota_login_key(engine_id), engine, quota=True))


@router.post('/{engine_id}/quota/login/cancel', dependencies=[Depends(require_local_device)])
async def cancel_quota_login(engine_id: str, request: LoginSessionRequest):
    try:
        return response(await login_manager.cancel(_quota_login_key(engine_id), request.id))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get('/{engine_id}/login')
async def login_status(engine_id: str, provider_id: str = ""):
    require_catalog_project('')
    engine, provider = await asyncio.to_thread(_login_target, engine_id, provider_id)
    state = await login_manager.poll(_session_key(engine_id, provider_id, provider))
    if state and state['phase'] in ('starting', 'waiting_code', 'waiting_browser', 'submitting'):
        return response(state)
    if engine is not None and (engine.SUPPORTS_LOGIN or provider is not None):
        try:
            args = (provider,) if provider is not None else ()
            session = await asyncio.to_thread(engine.create_login_session, *args)
            refresh = getattr(session, 'refresh_status', None)
            if refresh:
                await refresh()
                return response(session.snapshot())
            authenticated = await asyncio.to_thread(session.is_authenticated)
        except Exception:
            raise HTTPException(503, 'Native login status unavailable') from None
        if authenticated is not None:
            state = {**(state or {'id': '', 'phase': 'idle', 'authorization_url': None, 'error': None}),
                     'authenticated': authenticated, 'login_method': session.LOGIN_METHOD}
    return response(state)


class LoginStartRequest(BaseModel):
    method_id: str | None = Field(default=None, max_length=100)


@router.post('/{engine_id}/login')
async def start_login(engine_id: str, provider_id: str = "", req: LoginStartRequest | None = None):
    require_catalog_project('')
    engine, provider = await asyncio.to_thread(_login_target, engine_id, provider_id)
    if engine is None:
        raise HTTPException(404, 'Engine is not installed')
    if not engine.SUPPORTS_LOGIN and provider is None:
        raise HTTPException(400, 'This engine does not support interactive login')
    try:
        key = _session_key(engine_id, provider_id, provider)
        return response(await login_manager.start(key, engine, provider, method_id=req.method_id if req else None))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post('/{engine_id}/login/code')
async def submit_login_code(engine_id: str, request: LoginCodeRequest, provider_id: str = ""):
    require_catalog_project('')
    try:
        provider = None
        if provider_id:
            _, provider = await asyncio.to_thread(_login_target, engine_id, provider_id)
        return response(await login_manager.submit(_session_key(engine_id, provider_id, provider), request.id, request.code))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post('/{engine_id}/login/cancel')
async def cancel_login(engine_id: str, request: LoginSessionRequest, provider_id: str = ""):
    require_catalog_project('')
    try:
        provider = None
        if provider_id:
            _, provider = await asyncio.to_thread(_login_target, engine_id, provider_id)
        return response(await login_manager.cancel(_session_key(engine_id, provider_id, provider), request.id))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
