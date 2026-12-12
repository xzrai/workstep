"""Task API routes — all endpoints require project_id."""

import asyncio
from pathlib import Path

from fastapi import APIRouter, Body, Header, HTTPException, Query

from schemas.base import BaseSchema
from schemas.task import (
    CreateTaskRequest,
    CoordinatorChatRequest,
    CoordinatorConfigRequest,
    FailedStepCompletionRequest,
    RunTaskRequest,
    ScheduledStartRequest,
    StepMessageRequest,
    StepExecutionConfigRequest,
    StepResumeRequest,
    StepRetryRequest,
    UpdateTaskRequest,
)
from services import config as config_service
from services.config import DEFAULT_EXECUTION_ENGINE, config_store
from services.workflow_definition import WorkflowValidationError
from services.task_creation import create_project_task
from services.messages import current_actor_task_fields
from services.task_read_model import project_relative_task_cwd
from services.artifacts import (
    list_task_artifact_input_snapshots,
    list_task_artifacts,
    project_relative_artifact_listing,
)
from api.task_context import _project, _require_scoped_task, _run_db

router = APIRouter(prefix="/api/task")


def _project_task_response(pid: str, task: dict) -> dict:
    """Keep host working directories out of project-ticket task responses."""
    from services.remote_access import get_current_actor

    actor = get_current_actor()
    if actor is None or actor.project_id is None:
        return task
    return {**task, "cwd": project_relative_task_cwd(task["cwd"], _project(pid).path)}


@router.post("/create")
async def create_task(req: CreateTaskRequest, pid: str = Query(..., alias="project_id")):
    """Create a new task."""
    from main import event_bus, task_service
    if not task_service:
        raise HTTPException(status_code=503, detail="Service not initialized")
    try:
        from main import project_manager, workflow_runtime
        mode = (
            "immediate" if req.auto_start is True
            else "manual" if req.auto_start is False
            else "workflow"
        )
        if req.scheduled_start_at is not None and req.auto_start is True:
            raise HTTPException(status_code=422, detail="scheduled_start_at conflicts with auto_start")
        if req.scheduled_start_at is not None:
            mode = "manual"
        title = (
            req.title
            if req.title.strip()
            else f"{(req.description or '').strip()[:10]}..."
        )
        default_engine = await asyncio.to_thread(
            config_store.get_execution_default_engine
        )
        if req.workflow_id:
            source = _project(pid).workflow_by_id(req.workflow_id)
            if source and source.get("debug_source_id"):
                raise HTTPException(404, "Workflow not found")
        creator_fields = current_actor_task_fields()
        result = await create_project_task(
            project_manager=project_manager,
            task_service=task_service,
            workflow_runtime=workflow_runtime,
            project_id=pid,
            title=title,
            cwd=req.cwd,
            description=req.description,
            engine=(
                req.engine
                or default_engine
                or DEFAULT_EXECUTION_ENGINE
            ),
            execution_engine_override=req.execution_engine_override,
            start_step_key=req.start_step_key,
            review_overrides=req.review_overrides,
            workflow_id=req.workflow_id,
            execution_mode=mode,
            scheduled_start_at=req.scheduled_start_at,
            creator_fields=creator_fields,
        )
        # Project subscribers receive a list snapshot without the host cwd.
        snapshot = {key: value for key, value in result.task.items() if key != "cwd"}
        await event_bus.publish({
            "type": "CUSTOM",
            "name": "workstep.task_created",
            "channel": "task_board",
            "project_id": pid,
            "value": {"task": snapshot},
        })
        return _project_task_response(pid, result.task)
    except WorkflowValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        status = 422 if "scheduled_start_at" in str(exc) else 404
        raise HTTPException(status_code=status, detail=str(exc)) from exc


@router.patch("/{task_id}/scheduled-start")
async def update_scheduled_start(
    task_id: str,
    req: ScheduledStartRequest,
    pid: str = Query(..., alias="project_id"),
):
    from main import task_service, event_bus
    if not task_service:
        raise HTTPException(status_code=503, detail="Service not initialized")
    await _require_scoped_task(pid, task_id)
    try:
        task = await _run_db(
            pid,
            lambda: task_service.update_scheduled_start(
                task_id,
                req.scheduled_start_at,
            ),
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    await event_bus.publish({
        "type": "CUSTOM",
        "project_id": pid,
        "name": "workstep.scheduled_start",
        "value": {
            "task_id": task_id,
            "scheduled_start_at": task["scheduled_start_at"].isoformat() if task["scheduled_start_at"] else None,
            "scheduled_start_state": task["scheduled_start_state"],
            "scheduled_start_error": task["scheduled_start_error"],
        },
        "task_id": task_id,
    })
    return _project_task_response(pid, task)


@router.get("/list")
async def list_tasks(
    pid: str = Query(..., alias="project_id"),
    wf: str | None = Query(None, alias="workflow_id"),
    archived: bool = Query(False, description="True lists only archived tasks; default hides them"),
):
    """List tasks for a project, optionally filtered by workflow/archive state."""
    from main import task_service
    if not task_service:
        raise HTTPException(status_code=503, detail="Service not initialized")
    tasks = await _run_db(
        pid,
        lambda: task_service.list_tasks(workflow_id=wf, archived=archived),
    )
    return {"tasks": [_project_task_response(pid, task) for task in tasks]}


@router.get("/{task_id}")
async def get_task(task_id: str, pid: str = Query(..., alias="project_id")):
    """Get a single task."""
    from main import task_service
    if not task_service:
        raise HTTPException(status_code=503, detail="Service not initialized")
    task = await _run_db(pid, lambda: task_service.get_task(task_id))
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    return _project_task_response(pid, task)


@router.get("/{task_id}/execution-report")
async def get_task_execution_report(
    task_id: str,
    pid: str = Query(..., alias="project_id"),
):
    """Return one task's execution rounds, timeline, usage, and milestones."""
    from services.task_execution_report import build_task_execution_report

    project = _project(pid)
    pricing = await asyncio.to_thread(config_service.config_store.get_model_pricing)
    report = await _run_db(
        pid,
        lambda: build_task_execution_report(
            task_id,
            pricing=pricing,
            project=project,
        ),
    )
    if report is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return report


@router.patch("/{task_id}")
async def update_task(
    task_id: str,
    req: UpdateTaskRequest,
    pid: str = Query(..., alias="project_id"),
):
    """Update editable task metadata while preserving its execution state."""
    from main import task_service, event_bus
    if not task_service:
        raise HTTPException(status_code=503, detail="Service not initialized")
    await _require_scoped_task(pid, task_id)
    try:
        task = await _run_db(
            pid,
            lambda: task_service.update_task_description(
                task_id,
                req.description,
                req.review_overrides,
                title=req.title,
            ),
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    await event_bus.publish({
        "type": "CUSTOM", "name": "workstep.task_updated",
        "task_id": task_id, "project_id": pid, "value": {},
    })
    return _project_task_response(pid, task)


@router.get("/{task_id}/history")
async def get_task_history(
    task_id: str,
    pid: str = Query(..., alias="project_id"),
    limit: int = Query(50, ge=1, le=300),
    offset: int = Query(0, ge=0),
):
    """Get chat history (messages) for a task with pagination."""
    from main import task_service
    from main import project_manager
    if not task_service:
        raise HTTPException(status_code=503, detail="Service not initialized")
    project = project_manager.get_project_by_id(pid) if project_manager else None
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    history = await _run_db(
        pid,
        lambda: task_service.get_task_history(
            task_id,
            limit=limit,
            offset=offset,
            workstep_dir=str(project.workstep_dir),
        ),
    )
    return {"messages": history, "limit": limit, "offset": offset}


@router.post("/{task_id}/chat")
async def chat_with_coordinator(
    task_id: str,
    req: CoordinatorChatRequest,
    pid: str = Query(..., alias="project_id"),
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
):
    """Queue one engine-backed coordinator turn without starting a workflow."""
    from agent_assistants.coordinator import PendingInsertBatchChanged
    from main import coordinator_module
    if not coordinator_module:
        raise HTTPException(status_code=503, detail="Coordinator is not initialized")
    await _require_scoped_task(pid, task_id)
    try:
        accepted = await coordinator_module.submit_message(
            pid,
            task_id,
            req.content,
            idempotency_key,
            pending_insert_ids=req.pending_insert_ids,
            reset_session=req.reset_session,
        )
    except PendingInsertBatchChanged as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return accepted.to_dict()


@router.post("/{task_id}/coordinator/stop")
async def stop_coordinator(
    task_id: str,
    pid: str = Query(..., alias="project_id"),
    message_id: str | None = Query(None),
):
    """Stop the currently running coordinator turn for a task."""
    from main import coordinator_module
    if not coordinator_module:
        raise HTTPException(status_code=503, detail="Coordinator is not initialized")
    await _require_scoped_task(pid, task_id)
    try:
        stopped = await coordinator_module.stop_current(pid, task_id, expected_message_id=message_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"stopped": stopped}


@router.get("/{task_id}/coordinator-config")
async def get_coordinator_config(
    task_id: str,
    pid: str = Query(..., alias="project_id"),
):
    from main import coordinator_module
    if not coordinator_module:
        raise HTTPException(status_code=503, detail="Coordinator is not initialized")
    try:
        return await coordinator_module.get_config(pid, task_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{task_id}/step/{step_key}/message")
async def send_step_message(
    task_id: str,
    step_key: str,
    req: StepMessageRequest,
    pid: str = Query(..., alias="project_id"),
    coordinator_turn_id: str | None = Header(None, alias="X-WorkStep-Coordinator-Turn"),
):
    """Inject a user message into a running step or automatic review."""
    from main import workflow_runtime
    if not workflow_runtime:
        raise HTTPException(status_code=503, detail="Workflow runtime not initialized")
    await _require_scoped_task(pid, task_id)
    _project(pid)
    try:
        accepted = await workflow_runtime.send_step_message(
            pid,
            task_id,
            step_key,
            req.content,
            as_guidance=req.as_guidance,
            **({"coordinator_turn_id": coordinator_turn_id} if coordinator_turn_id else {}),
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return accepted


@router.get("/{task_id}/step/{step_key}/config")
async def get_step_execution_config(
    task_id: str,
    step_key: str,
    pid: str = Query(..., alias="project_id"),
):
    from main import workflow_runtime
    if not workflow_runtime:
        raise HTTPException(status_code=503, detail="Workflow runtime not initialized")
    try:
        return await workflow_runtime.get_step_execution_config(pid, task_id, step_key)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.patch("/{task_id}/step/{step_key}/config")
async def update_step_execution_config(
    task_id: str,
    step_key: str,
    req: StepExecutionConfigRequest,
    pid: str = Query(..., alias="project_id"),
):
    from main import workflow_runtime, event_bus
    if not workflow_runtime:
        raise HTTPException(status_code=503, detail="Workflow runtime not initialized")
    await _require_scoped_task(pid, task_id)
    try:
        result = await workflow_runtime.update_step_execution_config(
            pid, task_id, step_key,
            engine=req.engine,
            model=req.model,
            config=req.config,
            context_mode=req.context_mode,
        )
        await event_bus.publish({"type": "CUSTOM", "name": "workstep.task_updated",
                                 "task_id": task_id, "project_id": pid, "value": {}})
        return result
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/{task_id}/step/{step_key}/config")
async def reset_step_execution_config(
    task_id: str,
    step_key: str,
    pid: str = Query(..., alias="project_id"),
):
    from main import workflow_runtime, event_bus
    if not workflow_runtime:
        raise HTTPException(status_code=503, detail="Workflow runtime not initialized")
    await _require_scoped_task(pid, task_id)
    try:
        result = await workflow_runtime.reset_step_execution_config(pid, task_id, step_key)
        await event_bus.publish({"type": "CUSTOM", "name": "workstep.task_updated",
                                 "task_id": task_id, "project_id": pid, "value": {}})
        return result
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{task_id}/step/{step_key}/start")
async def start_waiting_step(task_id: str, step_key: str, pid: str = Query(..., alias="project_id")):
    from main import workflow_runtime
    from services.remote_access import has_project_edit_scope
    if not has_project_edit_scope(pid):
        raise HTTPException(status_code=403, detail="Project edit access required")
    await _require_scoped_task(pid, task_id)
    _project(pid)
    if not workflow_runtime:
        raise HTTPException(status_code=503, detail="Workflow runtime not initialized")
    try:
        return await workflow_runtime.start_waiting_step(pid, task_id, step_key)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{task_id}/step/{step_key}/cancel")
async def cancel_step(
    task_id: str,
    step_key: str,
    pid: str = Query(..., alias="project_id"),
):
    """Stop a running step engine."""
    from main import workflow_runtime
    if not workflow_runtime:
        raise HTTPException(status_code=503, detail="Workflow runtime not initialized")
    await _require_scoped_task(pid, task_id)
    _project(pid)
    try:
        cancelled = await workflow_runtime.cancel_step(pid, task_id, step_key)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"cancelled": cancelled}


@router.post("/{task_id}/step/{step_key}/handoff")
async def handoff_step(task_id: str, step_key: str, pid: str = Query(..., alias="project_id")):
    from main import workflow_runtime
    if not workflow_runtime:
        raise HTTPException(status_code=503, detail="Service not initialized")
    from services.remote_access import has_project_edit_scope
    if not has_project_edit_scope(pid):
        raise HTTPException(status_code=403, detail="Project scope denied")
    await _require_scoped_task(pid, task_id)
    _project(pid)
    try:
        return await workflow_runtime.handoff_step(pid, task_id, step_key)
    except (ValueError, RuntimeError, OSError) as exc:
        return {"ok": False, "status": "failed" if isinstance(exc, OSError) else "blocked", "error": str(exc),
                "next_actions": ["task get", "task history"]}


@router.post("/{task_id}/step/{step_key}/resume")
async def resume_step(
    task_id: str,
    step_key: str,
    req: StepResumeRequest,
    pid: str = Query(..., alias="project_id"),
    coordinator_turn_id: str | None = Header(None, alias="X-WorkStep-Coordinator-Turn"),
):
    """Persist a user message and re-run a stopped or completed step."""
    from main import workflow_runtime
    if not workflow_runtime:
        raise HTTPException(status_code=503, detail="Service not initialized")
    await _require_scoped_task(pid, task_id)
    _project(pid)
    try:
        accepted = await workflow_runtime.resume_step_with_message(
            pid,
            task_id,
            step_key,
            req.content,
            reset_session=req.reset_step,
            **({"handoff": req.handoff} if req.handoff else {}),
            **({"request_id": req.request_id} if req.request_id else {}),
            **({"allow_pending": True} if req.allow_pending else {}),
            **({"coordinator_turn_id": coordinator_turn_id} if coordinator_turn_id else {}),
        )
    except (ValueError, RuntimeError, OSError) as exc:
        from services.task_step_start import StepProviderHandoffRequired
        if isinstance(exc, StepProviderHandoffRequired):
            return {"ok": False, "status": "needs_confirmation", "handoff": "required", "error": str(exc),
                    "next_actions": ["task step-handoff", "task step-start --handoff smart --request-id <key>"]}
        if not req.handoff and not req.request_id and not isinstance(exc, OSError):
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"ok": False, "status": "failed" if isinstance(exc, OSError) else "blocked", "error": str(exc),
                "next_actions": ["task get", "task step-handoff", "task step-start --handoff smart --request-id <key>"]}
    return accepted


@router.post("/{task_id}/step/{step_key}/restart")
async def restart_step_with_fresh_session(
    task_id: str,
    step_key: str,
    pid: str = Query(..., alias="project_id"),
):
    """Rebuild a lost engine session and re-run the step from scratch."""
    from main import workflow_runtime
    if not workflow_runtime:
        raise HTTPException(status_code=503, detail="Service not initialized")
    await _require_scoped_task(pid, task_id)
    _project(pid)
    try:
        accepted = await workflow_runtime.restart_step_with_fresh_session(
            pid,
            task_id,
            step_key,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return accepted


@router.post("/{task_id}/messages/{message_id}/retry")
async def retry_failed_message(
    task_id: str,
    message_id: str,
    req: StepRetryRequest | None = Body(None),
    pid: str = Query(..., alias="project_id"),
):
    """Restart the failed execution represented by this message."""
    from main import workflow_runtime
    if not workflow_runtime:
        raise HTTPException(status_code=503, detail="Service not initialized")
    await _require_scoped_task(pid, task_id)
    _project(pid)
    try:
        return await workflow_runtime.retry_failed_message(
            pid, task_id, message_id, **({"handoff": req.handoff} if req and req.handoff else {}),
        )
    except (ValueError, RuntimeError, OSError) as exc:
        if req and req.handoff:
            return {"ok": False, "status": "failed" if isinstance(exc, OSError) else "blocked", "error": str(exc),
                    "next_actions": ["task get", "task history"]}
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{task_id}/messages/{message_id}/set-complete")
async def set_failed_execution_complete(
    task_id: str,
    message_id: str,
    req: FailedStepCompletionRequest,
    pid: str = Query(..., alias="project_id"),
):
    """Accept an existing artifact after a failed step execution."""
    from main import workflow_runtime
    if not workflow_runtime:
        raise HTTPException(status_code=503, detail="Service not initialized")
    await _require_scoped_task(pid, task_id)
    _project(pid)
    try:
        handle = await workflow_runtime.complete_failed_step(
            pid, task_id, message_id, req.artifact_round,
            schedule_downstream=req.schedule_downstream,
        )
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "completed": True,
        "resumed": handle is not None,
        "run_id": handle.id if handle else None,
    }


@router.patch("/{task_id}/coordinator-config")
async def update_coordinator_config(
    task_id: str,
    req: CoordinatorConfigRequest,
    pid: str = Query(..., alias="project_id"),
):
    from main import coordinator_module
    if not coordinator_module:
        raise HTTPException(status_code=503, detail="Coordinator is not initialized")
    await _require_scoped_task(pid, task_id)
    try:
        return await coordinator_module.update_config(
            pid,
            task_id,
            req.engine,
            req.model,
            req.fast_model,
            req.vision_model,
            req.thinking_effort,
            req.provider_id,
            req.model_source,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{task_id}/actions/{proposal_id}/confirm")
async def confirm_coordinator_action(
    task_id: str,
    proposal_id: str,
    pid: str = Query(..., alias="project_id"),
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
    overwrite: bool = Body(False, embed=True),
):
    from main import coordinator_module
    if not coordinator_module:
        raise HTTPException(status_code=503, detail="Coordinator is not initialized")
    await _require_scoped_task(pid, task_id)
    try:
        return await coordinator_module.confirm_action(
            pid,
            task_id,
            proposal_id,
            idempotency_key,
            overwrite=overwrite,
        )
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{task_id}/actions/{proposal_id}/cancel")
async def cancel_coordinator_action(
    task_id: str,
    proposal_id: str,
    pid: str = Query(..., alias="project_id"),
):
    from main import coordinator_module
    if not coordinator_module:
        raise HTTPException(status_code=503, detail="Coordinator is not initialized")
    await _require_scoped_task(pid, task_id)
    try:
        return await coordinator_module.cancel_action(pid, task_id, proposal_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/{task_id}/artifacts")
async def get_task_artifacts(
    task_id: str,
    pid: str = Query(..., alias="project_id"),
):
    """List files produced for a task, enriched by step manifests."""
    from main import task_service
    from services.remote_access import get_current_actor
    if not task_service:
        raise HTTPException(status_code=503, detail="Service not initialized")
    project = _project(pid)
    exists = await _run_db(pid, lambda: task_service.get_task(task_id))
    if not exists:
        raise HTTPException(status_code=404, detail="Task not found")
    project_scoped = (actor := get_current_actor()) is not None and actor.project_id is not None

    # Recursive disk scans must not occupy the project's single DB worker:
    # task reads and execution writes would otherwise queue behind slow disks.
    artifacts = await asyncio.to_thread(list_task_artifacts, project, task_id)
    input_snapshots = await _run_db(pid, lambda: list_task_artifact_input_snapshots(task_id))
    if project_scoped:
        artifacts, input_snapshots = await asyncio.to_thread(
            project_relative_artifact_listing, project, artifacts, input_snapshots,
        )
    artifact_directory = Path(project.workstep_dir) / "artifacts" / (exists["workflow_id"] or "default") / task_id
    if project_scoped:
        artifact_directory = Path(".workstep") / artifact_directory.relative_to(project.workstep_dir)
    return {
        "artifacts": artifacts,
        "input_snapshots": input_snapshots,
        "artifact_directory": str(artifact_directory),
    }


@router.post("/run")
async def run_task(req: RunTaskRequest, pid: str = Query(..., alias="project_id")):
    """Run a task (fire-and-forget, events come via WebSocket)."""
    from main import workflow_runtime, task_service, event_bus, project_manager
    from services.remote_access import UserIdentityRequired, get_effective_actor
    if not workflow_runtime:
        raise HTTPException(status_code=503, detail="Service not initialized")
    await _require_scoped_task(pid, req.task_id)

    async def audit_outcome(
        reason_code: str, *, result: str = "denied", system_actor: bool = False,
    ) -> None:
        if await asyncio.to_thread(project_manager.get_project_by_id, pid) is None:
            return
        from services.project_audit import record_project_audit

        actor = get_effective_actor()
        await project_manager.run_db(
            pid,
            lambda _project: record_project_audit(
                project_id=pid, task_id=req.task_id,
                action="task.start", result=result,
                mode="managed" if actor is not None and actor.source == "managed" else "local",
                actor_type="system" if system_actor else None,
                metadata={"reason_code": reason_code},
            ),
        )

    try:
        handle = await workflow_runtime.start(pid, req.task_id, req.prompt)
    except UserIdentityRequired as exc:
        await audit_outcome("identity_required", system_actor=True)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except WorkflowValidationError as exc:
        await audit_outcome("workflow_invalid")
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        if str(exc) == f"Task is already queued or running: {req.task_id}":
            await audit_outcome("already_active")
        else:
            await audit_outcome("run_error", result="failed")
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if task_service:
        await event_bus.publish({
            "type": "CUSTOM",
            "project_id": pid,
            "name": "workstep.scheduled_start",
            "value": {
                "task_id": req.task_id,
                "scheduled_start_at": None,
                "scheduled_start_state": None,
                "scheduled_start_error": None,
            },
            "task_id": req.task_id,
        })
    return {
        "status": "started",
        "task_id": req.task_id,
        "run_id": handle.id,
    }


class CancelTaskRequest(BaseSchema):
    task_id: str


@router.post("/cancel")
async def cancel_task(req: CancelTaskRequest, pid: str | None = Query(None, alias="project_id")):
    """Cancel a running task."""
    from main import workflow_runtime
    if not workflow_runtime:
        raise HTTPException(status_code=503, detail="Service not initialized")
    await _require_scoped_task(pid, req.task_id)
    if pid:
        _project(pid)
    cancelled = await workflow_runtime.cancel(req.task_id)
    if not cancelled and pid:
        from services.remote_access import get_effective_actor

        actor = get_effective_actor()
        from services.task_queries import audit_idle_cancel

        await _run_db(pid, lambda: audit_idle_cancel(pid, req.task_id, actor))
    return {"cancelled": cancelled}


class PauseTaskRequest(BaseSchema):
    task_id: str


@router.post("/pause")
async def pause_task(req: PauseTaskRequest, pid: str = Query(..., alias="project_id")):
    """Pause a running task."""
    from main import task_service, workflow_runtime
    await _require_scoped_task(pid, req.task_id)
    if workflow_runtime and await workflow_runtime.cancel(req.task_id, action="task.pause"):
        return {"paused": True}
    if not task_service:
        raise HTTPException(status_code=503, detail="Service not initialized")
    paused = await _run_db(
        pid, lambda: task_service._pause_task_sync(req.task_id, pid)
    )
    if not paused:
        raise HTTPException(status_code=404, detail="Task not found")
    return {"paused": paused}


class DeleteTaskRequest(BaseSchema):
    task_id: str
    delete_workspace: bool | None = None


@router.delete("/delete")
async def delete_task(req: DeleteTaskRequest, pid: str = Query(..., alias="project_id")):
    """Delete a task."""
    from main import task_service
    if not task_service:
        raise HTTPException(status_code=503, detail="Service not initialized")
    await _require_scoped_task(pid, req.task_id)
    project = _project(pid)
    from api.task_workspace_cleanup import clean_task_workspaces

    await clean_task_workspaces(pid, req.task_id, req.delete_workspace, force=True)
    try:
        deleted = await _run_db(
            pid,
            lambda: task_service.delete_task(
                req.task_id, pid, workstep_dir=project.workstep_dir,
                keep_worktrees=req.delete_workspace is False,
            ),
        )
    except (RuntimeError, OSError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Task not found")
    from api.task_context import _release_task_channel_bindings
    await _release_task_channel_bindings(pid, req.task_id)
    return {"deleted": deleted}


class CopyTaskRequest(BaseSchema):
    task_id: str
    newTitle: str


@router.post("/copy")
async def copy_task(req: CopyTaskRequest, pid: str = Query(..., alias="project_id")):
    """Copy a task with a new title."""
    from main import task_service
    from services.gateway_client.policy import require_managed_capability
    from services.remote_access import get_current_actor

    if not task_service:
        raise HTTPException(status_code=503, detail="Service not initialized")
    creator_fields = await asyncio.to_thread(current_actor_task_fields)
    try:
        require_managed_capability("task.create", creator_fields=creator_fields,
                                   project_id=pid)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    await _require_scoped_task(pid, req.task_id)
    actor = get_current_actor()
    cwd_override = str(_project(pid).path) if actor is not None and actor.project_id is not None else None
    copied = await _run_db(
        pid,
        lambda: task_service.copy_task(
            req.task_id,
            req.newTitle,
            pid,
            creator_fields=creator_fields,
            cwd_override=cwd_override,
        ),
    )
    if not copied:
        raise HTTPException(status_code=404, detail="Task not found")
    return _project_task_response(pid, copied)
