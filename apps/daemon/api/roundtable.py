"""Local project roundtable API."""

import asyncio

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import Field, model_validator

from api.workspace_access import require_local_device
from schemas.base import BaseSchema
from services.remote_access import UserIdentityRequired, has_project_edit_scope, require_user_actor

router = APIRouter(
    prefix="/api/chat-sessions/{session_id}/roundtable",
    tags=["圆桌会话"],
    dependencies=[Depends(require_local_device)],
)


class ProjectRequest(BaseSchema):
    project_id: str


class MessageRequest(ProjectRequest):
    content: str | None = Field(default=None, max_length=4096)
    target_agent_id: str | None = None
    draft_id: str | None = None

    @model_validator(mode="after")
    def require_content_or_draft(self):
        if not self.content and not self.draft_id:
            raise ValueError("Roundtable message content or draft is required")
        return self


class DraftRequest(ProjectRequest):
    content: str = Field(min_length=1, max_length=4096)
    target_agent_id: str | None = None


class MemberRequest(ProjectRequest):
    version: int = Field(ge=0)
    prompt: str | None = Field(default=None, max_length=1000)
    model: str | None = Field(default=None, max_length=200)
    provider_id: str | None = Field(default=None, max_length=100)


class ResetRequest(ProjectRequest):
    agent_id: str | None = None
    version: int | None = Field(default=None, ge=0)


class HandoffRequest(ProjectRequest):
    workflow_id: str = Field(min_length=1, max_length=100)


def _module():
    from main import roundtable_module
    if roundtable_module is None:
        raise HTTPException(503, "Roundtable is unavailable")
    return roundtable_module


async def check_project(project_id, *, edit=False):
    from services.remote_access import get_current_actor

    actor = get_current_actor()
    if (actor and actor.project_id and actor.project_id != project_id) or (
        edit and not has_project_edit_scope(project_id)
    ):
        raise HTTPException(403, "Project scope denied")
    if edit:
        try:
            return await asyncio.to_thread(require_user_actor)
        except UserIdentityRequired as exc:
            raise HTTPException(401, str(exc)) from exc
    return actor


async def _do(method, project_id, session_id, *args, edit=False, **kwargs):
    await check_project(project_id, edit=edit)
    try:
        return await getattr(_module(), method)(project_id, session_id, *args, **kwargs)
    except ValueError as exc:
        message = str(exc)
        code = 404 if "not found" in message else 409 if (
            "version changed" in message or "archived" in message
        ) else 400
        raise HTTPException(code, message) from exc


@router.get("")
async def snapshot(session_id: str, project_id: str = Query(...)):
    return await _do("snapshot", project_id, session_id)


@router.post("/messages")
async def send_message(session_id: str, req: MessageRequest,
                       idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=1, max_length=128)):
    actor = await check_project(req.project_id, edit=True)
    return await _do(
        "submit", req.project_id, session_id, idempotency_key, req.content, req.target_agent_id,
        req.draft_id, actor.user_name, edit=True,
    )


@router.post("/drafts")
async def create_draft(session_id: str, req: DraftRequest):
    return await _do("add_draft", req.project_id, session_id, req.content, req.target_agent_id, edit=True)


@router.delete("/drafts/{draft_id}")
async def delete_draft(session_id: str, draft_id: str, project_id: str = Query(...)):
    return await _do("delete_draft", project_id, session_id, draft_id, edit=True)


@router.post("/stop")
async def stop(session_id: str, req: ProjectRequest):
    return await _do("stop", req.project_id, session_id, edit=True)


@router.post("/resume")
async def resume(session_id: str, req: ProjectRequest):
    return await _do("resume", req.project_id, session_id, edit=True)


@router.patch("/members/{agent_id}")
async def configure(session_id: str, agent_id: str, req: MemberRequest):
    changes = req.model_dump(exclude={"version", "project_id"}, exclude_unset=True)
    if "prompt" in changes:
        changes["prompt"] = changes["prompt"] or ""
    return await _do("configure", req.project_id, session_id, agent_id, req.version, changes, edit=True)


@router.post("/reset")
async def reset(session_id: str, req: ResetRequest):
    return await _do("reset", req.project_id, session_id, req.agent_id, req.version, edit=True)


@router.get("/plans/{plan_id}")
async def get_plan(session_id: str, plan_id: str, project_id: str = Query(...)):
    from agent_assistants.roundtable_handoff import plan_view
    from main import project_manager

    await check_project(project_id)
    try:
        return await project_manager.run_db(project_id, lambda project: plan_view(project, project_id, session_id, plan_id))
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/plans/{plan_id}/handoff")
async def handoff_plan(session_id: str, plan_id: str, req: HandoffRequest):
    from agent_assistants.roundtable_handoff import PlanUnavailable, handoff
    from main import event_bus, project_manager, task_service
    from services.workflow_definition import WorkflowValidationError

    await check_project(req.project_id, edit=True)
    if task_service is None:
        raise HTTPException(503, "Task service is unavailable")
    try:
        return await handoff(project_manager, task_service, event_bus, req.project_id, session_id, plan_id, req.workflow_id)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except PlanUnavailable as exc:
        raise HTTPException(409, str(exc)) from exc
    except WorkflowValidationError as exc:
        raise HTTPException(422, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
