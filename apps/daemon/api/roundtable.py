"""Project roundtable API."""

from agent_assistants.roundtable_avatars import AvatarShape, AvatarColor

import asyncio
from typing import Literal

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query
from pydantic import Field, field_validator, model_validator

from schemas.base import BaseSchema
from api.workspace_access import require_host_workspace
from services.remote_access import UserIdentityRequired, has_project_edit_scope, require_user_actor

router = APIRouter(
    prefix="/api/chat-sessions/{session_id}/roundtable",
    tags=["圆桌会话"],
)


class ProjectRequest(BaseSchema):
    project_id: str


class MessageRequest(ProjectRequest):
    content: str | None = Field(default=None, max_length=4096)
    target_agent_id: str | None = None
    draft_id: str | None = None
    draft_ids: list[str] | None = Field(default=None, min_length=1, max_length=32)
    pending_for_message_id: str | None = Field(default=None, min_length=1, max_length=128)
    immediate: bool = False
    reset_session: bool = False

    @model_validator(mode="after")
    def require_content_or_draft(self):
        if self.reset_session and (not self.immediate or not self.content or self.draft_id or self.draft_ids or self.pending_for_message_id):
            raise ValueError("Reset requires a new roundtable message")
        if self.immediate and (not self.content or self.draft_id or self.draft_ids or self.pending_for_message_id):
            raise ValueError("Immediate delivery requires a new message")
        if self.draft_ids and (self.content or self.draft_id or self.pending_for_message_id or not self.target_agent_id):
            raise ValueError("Choose drafts and their recipient")
        if self.pending_for_message_id and self.draft_id:
            raise ValueError("Choose a pending insert or an existing draft")
        if not self.content and not self.draft_id and not self.draft_ids:
            raise ValueError("Roundtable message content or draft is required")
        return self


class StopRequest(ProjectRequest):
    message_id: str | None = Field(default=None, min_length=1, max_length=128)


class ResumeRequest(ProjectRequest):
    from_round_id: str | None = Field(default=None, min_length=1, max_length=128)


class DraftRequest(ProjectRequest):
    content: str = Field(min_length=1, max_length=4096)
    target_agent_id: str | None = None


class DraftBatchRequest(ProjectRequest):
    action: Literal["clear", "reorder"]
    target_agent_id: str
    ids: list[str] = Field(min_length=1, max_length=32)


class MemberSettings(ProjectRequest):
    avatar_shape: AvatarShape | None = None
    avatar_color: AvatarColor | None = None
    enabled: bool = True
    engine: str = Field(default="", min_length=1, max_length=128)
    role: str | None = Field(default=None, min_length=1, max_length=80)
    prompt: str | None = Field(default=None, max_length=200_000)
    model: str | None = Field(default=None, max_length=200)
    fast_model: str | None = Field(default=None, max_length=200)
    vision_model: str | None = Field(default=None, max_length=200)
    thinking_effort: str | None = Field(default=None, max_length=64)
    service_tier: str | None = Field(default=None, max_length=64)
    provider_id: str | None = Field(default=None, max_length=100)
    permission_mode: str | None = Field(default=None, max_length=2000)

    @field_validator("role")
    @classmethod
    def nonblank_role(cls, value):
        if value is None:
            return None
        if not value.strip():
            raise ValueError("Member role is required")
        return value.strip()


class MemberRequest(MemberSettings):
    version: int = Field(ge=0)
    name: str | None = Field(default=None, min_length=1, max_length=40)

    @field_validator("name")
    @classmethod
    def nonblank_name(cls, value):
        if not value or not value.strip():
            raise ValueError("Member name is required")
        return value.strip()


class CreateMemberRequest(MemberSettings):
    name: str = Field(min_length=1, max_length=40)

    @field_validator("name")
    @classmethod
    def nonblank_name(cls, value):
        if not value.strip():
            raise ValueError("Member name is required")
        return value.strip()


class ResetRequest(ProjectRequest):
    agent_id: str | None = None
    version: int | None = Field(default=None, ge=0)


class ImportTeamRequest(ProjectRequest):
    team_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


class HandoffRequest(ProjectRequest):
    workflow_id: str = Field(min_length=1, max_length=100)


class BoardHandoffRequest(HandoffRequest):
    board: str = Field(min_length=1)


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
            or message in {"Roundtable member has spoken", "Roundtable member is in use", "Roundtable coordinator cannot be deleted",
                           "Roundtable expert team already imported"}
            or message in {"Roundtable active message changed", "Roundtable draft selection changed", "Roundtable insert is being processed",
                           "Roundtable engine does not support live insertion", "Roundtable must be idle to reset before sending"}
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
        req.draft_id, actor.user_name, req.pending_for_message_id, draft_ids=req.draft_ids, edit=True,
        immediate=req.immediate, reset_session=req.reset_session,
    )


@router.post("/messages/text")
async def send_text_message(
    session_id: str, project_id: str, content: str = Body(..., media_type="text/plain", min_length=1, max_length=4096),
    target_agent_id: str | None = None, reset_session: bool = False,
    idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=1, max_length=128),
):
    return await send_message(session_id, MessageRequest(
        project_id=project_id, content=content, target_agent_id=target_agent_id,
        immediate=True, reset_session=reset_session,
    ), idempotency_key)


@router.post("/drafts")
async def create_draft(session_id: str, req: DraftRequest):
    return await _do("add_draft", req.project_id, session_id, req.content, req.target_agent_id, edit=True)


@router.post("/drafts/batch")
async def change_drafts(session_id: str, req: DraftBatchRequest):
    return await _do("change_drafts", req.project_id, session_id, req.action, req.target_agent_id, req.ids, edit=True)


@router.patch("/drafts/{draft_id}")
async def edit_draft(session_id: str, draft_id: str, req: DraftRequest):
    return await _do("edit_draft", req.project_id, session_id, draft_id, req.content, edit=True)


@router.delete("/drafts/{draft_id}")
async def delete_draft(session_id: str, draft_id: str, project_id: str = Query(...)):
    return await _do("delete_draft", project_id, session_id, draft_id, edit=True)


@router.post("/stop")
async def stop(session_id: str, req: StopRequest):
    return await _do("stop", req.project_id, session_id, req.message_id, edit=True)


@router.post("/resume")
async def resume(session_id: str, req: ResumeRequest):
    return await _do("resume", req.project_id, session_id, req.from_round_id, edit=True)


@router.patch("/members/{agent_id}")
async def configure(session_id: str, agent_id: str, req: MemberRequest):
    changes = req.model_dump(exclude={"version", "project_id"}, exclude_unset=True)
    if "prompt" in changes:
        changes["prompt"] = changes["prompt"] or ""
    return await _do("configure", req.project_id, session_id, agent_id, req.version, changes, edit=True)


@router.post("/members")
async def create_member(session_id: str, req: CreateMemberRequest):
    changes = req.model_dump(exclude={"name", "project_id"}, exclude_unset=True)
    return await _do("create_member", req.project_id, session_id, req.name, changes, edit=True)


@router.delete("/members/{agent_id}")
async def delete_member(session_id: str, agent_id: str, project_id: str = Query(...)):
    return await _do("delete_member", project_id, session_id, agent_id, edit=True)


@router.post("/members/from-team", dependencies=[Depends(require_host_workspace)])
async def import_team(session_id: str, req: ImportTeamRequest):
    try:
        return await _do("import_team", req.project_id, session_id, req.team_id, edit=True)
    except OSError as exc:
        raise HTTPException(503, "Role center file read/write failed, please try again later") from exc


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
    return await _handoff(session_id, plan_id, req)


@router.post("/board/{topic_id}/handoff")
async def handoff_board(session_id: str, topic_id: str, req: BoardHandoffRequest):
    return await _handoff(session_id, topic_id, req, board=req.board)


async def _handoff(session_id: str, source_id: str, req: HandoffRequest, *, board: str | None = None):
    from agent_assistants.roundtable_handoff import PlanUnavailable, handoff
    from main import event_bus, project_manager, task_service
    from services.workflow_definition import WorkflowValidationError

    await check_project(req.project_id, edit=True)
    if task_service is None:
        raise HTTPException(503, "Task service is unavailable")
    try:
        return await handoff(project_manager, task_service, event_bus, req.project_id, session_id, source_id, req.workflow_id, board=board)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except PlanUnavailable as exc:
        raise HTTPException(409, str(exc)) from exc
    except WorkflowValidationError as exc:
        raise HTTPException(422, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
