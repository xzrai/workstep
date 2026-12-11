"""Project API routes."""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from schemas.project import CloneCancelRequest, InitRequest, ReorderProjectsRequest, RegisterRequest, RenameRequest, SaveStepsRequest
from services.project import DEFAULT_STEPS, project_manager
from services.workflow_definition import (
    WorkflowDefinition,
    WorkflowValidationError,
)

from api.workspace_access import require_host_workspace

router = APIRouter(prefix="/api/project")


class ProjectPublicationRequest(BaseModel):
    published: bool


async def _run_db(project_id, operation):
    run_db = getattr(project_manager, "run_db", None)
    if run_db is not None:
        return await run_db(project_id, operation)
    def execute():
        with project_manager.activate_project_by_id(project_id) as project:
            return operation(project)

    return await asyncio.to_thread(execute)

@router.post("/init")
async def init_project(req: InitRequest, request: Request):
    """Initialize a new WorkStep project."""
    if req.git_url and req.git_url.strip():
        from api.workspace_access import require_host_workspace
        await require_host_workspace(request)
    from api.fs_paths import _assert_preview_path
    from pathlib import Path
    await asyncio.to_thread(_assert_preview_path, Path(req.path).expanduser())
    from services.project_clone import project_creation, initialize_cloned_project
    from services.git.command import GitError
    try:
        async with project_creation(req.path, req.git_url, str(req.clone_id) if req.clone_id else None) as target:
            operation = asyncio.create_task(asyncio.to_thread(
                initialize_cloned_project if req.git_url and req.git_url.strip() else project_manager.init_project,
                *([project_manager, target] if req.git_url and req.git_url.strip() else [target]),
                name=req.name, follow_project=req.follow_project
            ))
            try:
                proj = await asyncio.shield(operation)
            except asyncio.CancelledError:
                await operation
                raise
            return await _run_db(proj.id, project_manager.project_summary)
    except GitError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from None
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/clone-cancel", dependencies=[Depends(require_host_workspace)])
async def cancel_project_clone(req: CloneCancelRequest):
    from services.project_clone import cancel_clone
    from services.git.command import GitError
    try:
        return {"cancelled": await cancel_clone(str(req.clone_id))}
    except GitError as exc:
        raise HTTPException(exc.status, str(exc)) from None


@router.post("/register")
async def register_project(req: RegisterRequest):
    """Register an existing project path."""
    from api.fs_paths import _assert_preview_path
    from pathlib import Path
    await asyncio.to_thread(_assert_preview_path, Path(req.path).expanduser())
    try:
        from services.project_clone import project_creation
        from services.git.command import GitError
        async with project_creation(req.path, None) as target:
            proj = await asyncio.to_thread(
                project_manager.register_and_save, target, name=req.name
            )
            return await _run_db(proj.id, project_manager.project_summary)
    except GitError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from None
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/rename")
async def rename_project(req: RenameRequest):
    """Rename a registered project."""
    proj = await asyncio.to_thread(project_manager.rename, req.path, req.name)
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    return {"path": str(proj.path), "name": proj.name}


@router.post("/reorder")
async def reorder_projects(req: ReorderProjectsRequest):
    """Persist the combined local and remote sidebar order."""
    await asyncio.to_thread(project_manager.reorder_projects, req.ordered_ids)
    return {"reordered": True}


@router.get("/list")
async def list_projects():
    """List all registered projects."""
    from api.remote_project import remote_project_registry
    from services.remote_access import get_current_actor

    actor = get_current_actor()
    if actor is not None and actor.project_id is not None:
        raise HTTPException(status_code=403, detail="Project scope denied")

    local_projects = await asyncio.to_thread(project_manager.list_projects)
    local = [
        {**project, "type": "local", "connection_status": "local"}
        for project in local_projects
    ]
    remote = await asyncio.to_thread(remote_project_registry.list_public)
    from services import project as project_service

    ordered_ids = await asyncio.to_thread(project_service.config_store.get, "project_order", [])
    order = {project_id: index for index, project_id in enumerate(ordered_ids)}
    projects = sorted([*local, *remote], key=lambda project: order.get(project["id"], len(order)))
    # Catalog consumers load workflow definitions from /api/workflow/{id}.
    return {"projects": [{key: value for key, value in project.items() if key != "steps"}
                         for project in projects]}


@router.get("/{project_id}/summary")
async def get_project_summary(project_id: str):
    """Expose one project's metadata without its host filesystem path."""
    from services.remote_access import get_current_actor

    actor = get_current_actor()
    if actor is not None and actor.project_id is not None and actor.project_id != project_id:
        raise HTTPException(status_code=403, detail="Project scope denied")

    def summarize(project):
        summary = project_manager.project_summary(project)
        summary.pop("path", None)
        summary.pop("data_path", None)
        return summary

    try:
        return await project_manager.run_db(project_id, summarize)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Project not found") from exc


@router.post("/{project_id}/publication")
async def set_project_publication(project_id: str, req: ProjectPublicationRequest):
    from main import gateway_client

    try:
        return await gateway_client.publish_project(project_id, published=req.published)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc).strip("'")) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ConnectionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{project_id}/publication")
async def get_project_publication(project_id: str):
    from main import gateway_client

    try:
        return await gateway_client.project_publication_status(project_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc).strip("'")) from exc
    except ConnectionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.delete("/{project_id}")
async def delete_project(project_id: str):
    """Unregister a project without deleting its files."""
    from api.remote_project import client_manager, remote_project_registry

    if await asyncio.to_thread(remote_project_registry.get, project_id) is not None:
        removed = (
            await client_manager.remove(project_id)
            if client_manager is not None
            else await asyncio.to_thread(remote_project_registry.remove, project_id)
        )
        return {"deleted": removed}
    try:
        removed = await asyncio.to_thread(project_manager.unregister, project_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if removed is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return {"deleted": True}


@router.post("/save-steps")
async def save_steps(req: SaveStepsRequest, pid: str = Query(..., alias="project_id"),
                     workflow_id: str | None = Query(None)):
    """Save workflow steps for a project. Defaults to the default workflow."""
    try:
        WorkflowDefinition.load(req.steps).validate()
    except WorkflowValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    def save(proj):
        if workflow_id:
            wf = project_manager.update_workflow(proj, workflow_id, steps=req.steps)
            if wf is None:
                raise HTTPException(status_code=404, detail="Workflow not found")
        else:
            default = proj.default_workflow()
            if default is None:
                raise HTTPException(status_code=400, detail="No workflow exists")
            project_manager.update_workflow(proj, default["id"], steps=req.steps)

        return {"saved": True}

    return await _run_db(pid, save)


@router.get("/default-steps")
async def get_default_steps():
    """Return the built-in default workflow definition."""
    return DEFAULT_STEPS


class ProjectStorageRequest(BaseModel):
    follow_project: bool


@router.get("/{project_id}/storage")
async def get_project_storage(project_id: str, request: Request):
    from api.workspace_access import require_workspace_access
    await require_workspace_access(request, 'local', detail='The data storage location can only be managed by the local machine')
    project = project_manager.get_project_by_id(project_id)
    if project is None:
        raise HTTPException(404, "Project not found")
    return {"follow_project": project.follow_project, "data_path": str(project.workstep_dir)}


@router.put("/{project_id}/storage")
async def set_project_storage(project_id: str, req: ProjectStorageRequest, request: Request):
    from api.workspace_access import require_workspace_access
    await require_workspace_access(request, 'local', detail='The data storage location can only be managed by the local machine')
    try:
        return await project_manager.set_storage(project_id, req.follow_project)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(500, "Migration incomplete. Please check disk space and directory permissions, then retry.") from exc
