"""Authenticated hook configuration and token-authenticated public ingress."""
import asyncio
import hmac
import re
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import Field, field_validator

from schemas.base import BaseSchema
from api.hook_errors import invoke_hook
from services.config import config_store, DEFAULT_EXECUTION_ENGINE
from services.project import project_manager
from services.remote_access import get_current_actor, get_effective_actor, native_workspace_active, replayed_actor_context
from services.task_creation import create_project_task
from services.workflow_definition import WorkflowDefinition, WorkflowValidationError
from services.workflow_hooks import WorkflowHookService
from workstep_gateway_protocol.hooks import HOOK_PATH, MAX_HOOK_BODY

MAX_BODY = MAX_HOOK_BODY
router = APIRouter(prefix='/api/workflow', tags=['流程钩子'])
public_router = APIRouter(tags=['流程钩子'])
hook_service = WorkflowHookService(project_manager)


class HookDraft(BaseSchema):
    id: str | None = None
    name: str = Field(min_length=1, max_length=128)
    enabled: bool = True
    step_key: str = Field(default='', max_length=128)
    default_title: str = Field(min_length=1, max_length=500)
    default_creator: str = Field(default='钩子触发', max_length=256)
    execution_mode: Literal['manual', 'immediate'] = 'manual'
    rotate_token: bool = False

    @field_validator('name', 'default_title')
    @classmethod
    def required_text(cls, value):
        if not value.strip():
            raise ValueError('Cannot be empty')
        return value.strip()


class SaveHooks(BaseSchema):
    hooks: list[HookDraft] = Field(max_length=100)


def check_edit(project_id):
    actor = get_current_actor()
    if actor and actor.project_id is not None and (actor.project_id != project_id or actor.access_level != 'edit'):
        raise HTTPException(403, 'Project editing permissions are required')


async def configuration(project_id, workflow_id):
    from main import remote_access_service, gateway_client
    def addresses():
        settings = remote_access_service.settings()
        gateway = config_store.get('gateway_platform', {})
        return config_store.get_device_identity()['device_id'], [
            {'kind': kind, 'base_url': base.rstrip('/')}
            for kind, base in (
                ('gateway', gateway.get('url', '')),
                ('internal', settings.get('internal_base_url', '')),
                ('external', settings.get('external_base_url', '')),
            ) if base
        ]
    device_id, bases = await asyncio.to_thread(addresses)
    hooks = await invoke_hook(hook_service.list(project_id, workflow_id))
    workflow = await hook_service.manager.run_db(project_id, lambda p: p.workflow_by_id(workflow_id))
    steps = WorkflowDefinition.load(workflow['steps']).compile().steps
    return {'hooks': hooks, 'device_id': device_id, 'addresses': bases,
            'steps': [{'key': s['key'], 'name': s.get('name') or s['key']} for s in steps],
            'gateway_online': bool(gateway_client.control_client and gateway_client.control_client.online)}


@router.get('/{workflow_id}/hooks')
async def list_hooks(workflow_id: str, project_id: str = Query(...)):
    check_edit(project_id)
    return await configuration(project_id, workflow_id)


@router.put('/{workflow_id}/hooks')
async def save_hooks(workflow_id: str, body: SaveHooks, project_id: str = Query(...)):
    check_edit(project_id)
    ids = [d.id for d in body.hooks if d.id]
    if len(ids) != len(set(ids)):
        raise HTTPException(422, 'Duplicate hook ID')
    actor = get_current_actor()
    owner_id = None
    if actor is not None:
        if actor.source == 'managed':
            owner_id = actor.actor_id
        elif native_workspace_active():
            attributed = get_effective_actor()
            if attributed is not None and attributed.identity_source == 'gateway':
                owner_id = attributed.actor_id
    await invoke_hook(hook_service.save(project_id, workflow_id, body.hooks, owner_id))
    return await configuration(project_id, workflow_id)


@public_router.post('/api/hook/{device_id}/{hook_id}', status_code=201)
async def trigger_hook(device_id: str, hook_id: str, request: Request):
    from main import task_service, workflow_runtime, gateway_client
    if not HOOK_PATH.fullmatch(request.url.path):
        raise HTTPException(404, 'Entry does not exist')
    identity = await asyncio.to_thread(config_store.get_device_identity)
    if device_id != identity['device_id']:
        raise HTTPException(404, 'Device does not exist')
    items = list(request.query_params.multi_items())
    if any(k not in {'token', 'step_key', 'title', 'creator'} for k, _ in items) or len({k for k, _ in items}) != len(items):
        raise HTTPException(422, 'Unsupported or duplicate parameter')
    project_id, hook, workflow = await invoke_hook(hook_service.resolve(hook_id))
    token = request.query_params.get('token', '')
    if not token or not hmac.compare_digest(token.encode(), hook['token'].encode()):
        raise HTTPException(401, 'Invalid token')
    if not hook['enabled']:
        raise HTTPException(403, 'Hook disabled')
    title = request.query_params.get('title', '').strip() or hook['default_title']
    creator = request.query_params.get('creator', '').strip() or hook['default_creator'].strip() or '钩子触发'
    if len(title) > 500 or len(creator) > 256:
        raise HTTPException(422, 'Title or creator is too long')
    step_key = request.query_params.get('step_key', '').strip() or None
    steps = WorkflowDefinition.load(workflow['steps']).compile().steps
    if not steps or (step_key and step_key not in {s['key'] for s in steps}):
        raise HTTPException(422, 'The process is empty or the starting stage does not exist')
    media = request.headers.get('content-type', 'text/plain').split(';')[0].strip().lower()
    if media not in {'application/json', 'text/plain', 'text/markdown'}:
        raise HTTPException(415, 'Only JSON or UTF-8 text is supported')
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY:
            raise HTTPException(413, 'Body exceeds 1 MiB')
        chunks.append(chunk)
    try:
        content = b''.join(chunks).decode('utf-8')
    except UnicodeDecodeError as exc:
        raise HTTPException(422, 'The main text must be UTF-8') from exc
    if media == 'application/json':
        fence = '`' * max(3, max((len(m[0]) for m in re.finditer(r'`+', content)), default=0) + 1)
        content = f'{fence}json\n{content}\n{fence}'
    if task_service is None:
        raise HTTPException(503, 'Task service is not ready')
    fields = {'creator_name': creator, 'creator_device_id': device_id,
              'creator_device_name': identity['device_name']}
    # Hook ownership is authenticated at configuration time. The URL display
    # name can never impersonate a platform principal or grant permissions.
    if gateway_client.managed_config is not None:
        fields['creator_id'] = hook['owner_id']
    try:
        with replayed_actor_context(None):
            result = await create_project_task(
                project_manager=hook_service.manager, task_service=task_service,
                workflow_runtime=workflow_runtime, project_id=project_id,
                title=title, description=content, workflow_id=hook['workflow_id'],
                start_step_key=step_key or steps[0]['key'], execution_mode='manual', source='hook',
                engine=await asyncio.to_thread(config_store.get_execution_default_engine) or DEFAULT_EXECUTION_ENGINE,
                creator_fields=fields,
            )
            run_error = None
            if hook['execution_mode'] == 'immediate':
                try:
                    if workflow_runtime is None:
                        raise RuntimeError('Execution service is not yet ready')
                    await workflow_runtime.start(project_id, result.task['id'], '', source='hook')
                except Exception:
                    run_error = '任务已创建，但自动运行失败，请在任务详情重试'
        return {'task_id': result.task['id'], 'run_error': run_error}
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except (ValueError, WorkflowValidationError) as exc:
        raise HTTPException(422, str(exc)) from exc
