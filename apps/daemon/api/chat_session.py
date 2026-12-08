"""HTTP API for Codex-style session chats (per project, multiple sessions).

Sessions are created explicitly and survive daemon restarts through the
``chat_sessions`` / ``chat_messages`` tables. Live events stream over the
global WebSocket keyed by ``session_id`` on the ``session_chat`` channel.
"""

from typing import Literal

from fastapi import APIRouter, Body, Header, HTTPException, Query
from pydantic import ConfigDict, Field

from schemas.base import BaseSchema

router = APIRouter(prefix="/api/chat-sessions", tags=["会话聊天"])


class ChatSessionCreateRequest(BaseSchema):
    project_id: str
    kind: Literal["ordinary", "roundtable"] = "ordinary"
    group_id: str | None = None
    workflow_id: str | None = None
    title: str | None = None
    engine: str | None = None
    model: str | None = None
    fast_model: str | None = None
    vision_model: str | None = None
    provider_id: str | None = None
    permission_mode: str | None = None


class ChatSessionRenameRequest(BaseSchema):
    project_id: str
    title: str


class ChatSessionArchiveRequest(BaseSchema):
    project_id: str
    archived: bool
    ordinary_only: bool = False


class ChatSessionPermissionRequest(BaseSchema):
    project_id: str
    permission_mode: str


class ChatSessionForkRequest(BaseSchema):
    project_id: str
    title: str
    engine: str
    context_mode: str
    model: str | None = None
    fast_model: str | None = None
    vision_model: str | None = None
    provider_id: str | None = None
    permission_mode: str | None = None
    fork_message_id: str | None = None


class ChatSessionHandoffRequest(BaseSchema):
    project_id: str
    engine: str
    context_mode: str
    model: str | None = None
    fast_model: str | None = None
    vision_model: str | None = None
    provider_id: str | None = None
    permission_mode: str | None = None


class ChatMessageRequest(BaseSchema):
    """Execution fields remain wire-compatible; sends use the shared stored config.

    Explicit endpoint changes use /handoff; model/options changes use /execution-config.
    """
    project_id: str
    content: str
    face_person_ids: list[str] = Field(default_factory=list, max_length=8)
    face_context_recent: bool = False
    response_review: bool = Field(default=False, strict=True)
    engine: str | None = None
    model: str | None = None
    fast_model: str | None = None
    vision_model: str | None = None
    provider_id: str | None = None
    thinking_effort: str | None = None
    service_tier: str | None = None
    permission_mode: str | None = None
    plan_mode: bool | None = None
    goal_mode: bool | None = None


class ChatResponseReviewRequest(BaseSchema):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = Field(strict=True)
    requirements: str = Field(max_length=20000)
    fallback_requirements: str = Field(default="", max_length=20000)
    engine: str = Field(max_length=128)
    provider_id: str = Field(max_length=128)
    model: str = Field(max_length=256)
    thinking_effort: str = Field(max_length=64)
    rounds: int = Field(strict=True, ge=0, le=9007199254740991)
    revision: int = Field(strict=True, ge=0)


class ChatExecutionConfigRequest(BaseSchema):
    model_config = ConfigDict(extra="forbid")
    project_id: str
    model: str | None = None
    fast_model: str | None = None
    vision_model: str | None = None
    thinking_effort: str | None = None
    service_tier: str | None = None
    response_review: ChatResponseReviewRequest | None = None


class ChatLiveMessageRequest(BaseSchema):
    project_id: str
    content: str
    pending_insert_ids: list[str] = Field(default_factory=list)


class SystemPromptRequest(BaseSchema):
    project_id: str
    prompt: str | None = None
    review_prompt: str | None = None


class EnhancePromptRequest(BaseSchema):
    project_id: str
    prompt: str


class QuickButtonItem(BaseSchema):
    id: str | None = None
    enabled: bool = True
    label: str
    prompt: str
    content: str = ""
    kind: str = "prompt"
    immediate_send: bool = False
    action_id: str | None = None
    script_path: str | None = None
    cwd_mode: str | None = None
    require_confirmation: bool | None = None
    confirmation_input_prompt: str | None = None


class QuickButtonsRequest(BaseSchema):
    project_id: str
    buttons: list[QuickButtonItem]


def _module():
    from main import chat_session_module

    if not chat_session_module:
        raise HTTPException(
            status_code=503,
            detail="Chat sessions are not initialized",
        )
    return chat_session_module


def _error_status(exc: ValueError) -> int:
    message = str(exc)
    if "not found" in message:
        return 404
    if "running" in message or "changed in another window" in message:
        return 409
    return 400


def _enforce_project_scope(project_id: str | None) -> None:
    from services.remote_access import get_current_actor

    actor = get_current_actor()
    if actor is not None and actor.project_id is not None and actor.project_id != project_id:
        raise HTTPException(status_code=403, detail="Project scope denied")


async def _enforce_roundtable_edit(project_id: str, session_ids: list[str]):
    from agent_assistants.roundtable_store import contains_roundtable_session

    try:
        is_roundtable = await _run_db(project_id, lambda: contains_roundtable_session(project_id, session_ids))
    except ValueError as exc:
        raise HTTPException(status_code=_error_status(exc), detail=str(exc)) from exc
    if is_roundtable:
        from api.roundtable import check_project
        await check_project(project_id, edit=True)


async def _run_db(project_id: str, operation):
    from main import project_manager

    _enforce_project_scope(project_id)
    return await project_manager.run_db(
        project_id,
        lambda _project: operation(),
    )


class ChatSessionGroupRequest(BaseSchema):
    target_group_id: str | None = None
    parent_id: str | None = None
    before: bool = True
    delete_sessions: bool = False
    action: Literal["create", "move", "move_group", "archive", "delete", "dissolve", "reorder"]
    name: str = ""
    source: Literal["chat", "channel"] = "chat"
    group_id: str | None = None
    session_id: str | None = None


@router.get("/groups")
async def get_session_groups(project_id: str = Query(...)):
    from services.chat_session_groups import list_groups
    return {"groups": await _run_db(project_id, list_groups)}


@router.post("/groups")
async def update_session_groups(req: ChatSessionGroupRequest, project_id: str = Query(...)):
    from services.chat_session_groups import mutate_group
    try:
        return await _run_db(project_id, lambda: mutate_group(project_id, req, _module()))
    except ValueError as exc:
        raise HTTPException(status_code=_error_status(exc), detail=str(exc)) from exc


@router.get("/quick-buttons")
async def get_quick_buttons(project_id: str = Query(..., alias="project_id")):
    """Return the per-project chat quick buttons (defaults when unset)."""
    return {
        "buttons": await _run_db(
            project_id, lambda: _module().get_quick_buttons(project_id)
        )
    }


@router.put("/quick-buttons")
async def set_quick_buttons(req: QuickButtonsRequest):
    """Persist the per-project chat quick buttons."""
    _enforce_project_scope(req.project_id)
    try:
        buttons = await _run_db(
            req.project_id,
            lambda: _module().set_quick_buttons(
                req.project_id,
                [item.model_dump() for item in req.buttons],
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"buttons": buttons}


@router.get("/system-prompt")
async def get_system_prompt(project_id: str = Query(..., alias="project_id")):
    """Return the configured chat system prompt ("" if none) and the built-in default."""
    from agent_assistants.chat_session import SYSTEM_PROMPT

    def load():
        module = _module()
        return {
            "prompt": module.get_system_prompt(project_id),
            "review_prompt": module.get_review_prompt(project_id),
        }

    return {
        **await _run_db(project_id, load),
        "default_prompt": SYSTEM_PROMPT,
        "review_prompt_inherits": True,
    }


@router.put("/system-prompt")
async def set_system_prompt(req: SystemPromptRequest):
    """Update supplied project prompts; an empty string clears that prompt."""
    from models.chat_session import ProjectSetting

    _enforce_project_scope(req.project_id)
    if req.prompt is None and req.review_prompt is None:
        raise HTTPException(status_code=422, detail="At least one prompt is required")

    def save():
        module = _module()
        saved = {}
        with ProjectSetting._meta.database.atomic():
            if req.prompt is not None:
                saved["prompt"] = module.set_system_prompt(req.project_id, req.prompt)
            if req.review_prompt is not None:
                saved["review_prompt"] = module.set_review_prompt(req.project_id, req.review_prompt)
        return saved

    try:
        return await _run_db(req.project_id, save)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/enhance-prompt")
async def enhance_prompt(req: EnhancePromptRequest):
    """Rewrite a draft prompt into a clearer version (default chat engine)."""
    _enforce_project_scope(req.project_id)
    try:
        prompt = await _module().enhance_prompt(req.project_id, req.prompt)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"prompt": prompt}


@router.get("")
async def list_sessions(
    project_id: str = Query(..., alias="project_id"),
    workflow_id: str | None = Query(None, alias="workflow_id"),
    archived: bool = Query(False),
    include_roundtable: bool = Query(False),
):
    """List all chat sessions of a project (newest first)."""
    try:
        sessions = await _run_db(
            project_id,
            lambda: _module().list_sessions(
                project_id, workflow_id, archived, **({"include_roundtable": True} if include_roundtable else {}),
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"sessions": sessions}


@router.patch("/{session_id}/archive")
async def archive_session(session_id: str, req: ChatSessionArchiveRequest):
    from services.remote_access import has_project_edit_scope

    if not has_project_edit_scope(req.project_id):
        raise HTTPException(status_code=403, detail="Project scope denied")
    await _enforce_roundtable_edit(req.project_id, [session_id])
    try:
        result = await _run_db(
            req.project_id,
            lambda: _module().set_archived(
                req.project_id, session_id, req.archived, ordinary_only=req.ordinary_only,
            ),
        )
        if req.archived:
            from services.chat_session_retention import release_main_session_retention
            await release_main_session_retention(req.project_id, session_id)
        return result
    except ValueError as exc:
        raise HTTPException(status_code=_error_status(exc), detail=str(exc)) from exc


@router.post("")
async def create_session(req: ChatSessionCreateRequest):
    """Create one chat session for a project."""
    from services.chat_session_groups import create_group_session

    _enforce_project_scope(req.project_id)
    if req.kind == "roundtable":
        from api.roundtable import check_project
        await check_project(req.project_id, edit=True)
    try:
        session = await _run_db(
            req.project_id,
            lambda: create_group_session(req.project_id, req.group_id, lambda: _module().create_session(
                req.project_id,
                req.workflow_id,
                title=req.title,
                engine=req.engine,
                model=req.model,
                fast_model=req.fast_model,
                vision_model=req.vision_model,
                provider_id=req.provider_id,
                permission_mode=None if req.kind == "roundtable" else req.permission_mode,
                **({"kind": req.kind} if req.kind == "roundtable" else {}),
            )),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return session


@router.get("/{session_id}")
async def get_session(
    session_id: str,
    project_id: str = Query(..., alias="project_id"),
    limit: int = Query(300, ge=1, le=300),
    offset: int = Query(0, ge=0),
):
    """Return one chat session with a page of recent messages."""
    session = await _run_db(
        project_id, lambda: _module().get_session(project_id, session_id, limit=limit, offset=offset)
    )
    if session is None:
        raise HTTPException(status_code=404, detail="Chat session not found")
    return session


@router.get("/{session_id}/messages/{message_id}")
async def get_message(
    session_id: str, message_id: str, project_id: str | None = Query(None),
):
    """Read one original message; new session IDs directly address its project."""
    from main import project_manager
    from services.chat_message_read import read_message

    try:
        message = await read_message(project_manager, session_id, message_id, project_id, allow_roundtable=True)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if message is None:
        raise HTTPException(status_code=404, detail="Chat message not found")
    return message


class ChatMessageReadRequest(BaseSchema):
    message_id: str = Field(min_length=1, max_length=128)


@router.post('/{session_id}/read')
async def mark_session_read(session_id: str, request: ChatMessageReadRequest, project_id: str = Query(...)):
    from services.chat_read_state import mark_read
    try:
        return await _run_db(project_id, lambda: mark_read(project_id, session_id, request.message_id))
    except ValueError as exc:
        raise HTTPException(_error_status(exc), str(exc)) from exc


@router.get("/{session_id}/messages/{message_id}/events")
async def get_message_events(
    session_id: str,
    message_id: str,
    project_id: str = Query(..., alias="project_id"),
    cursor: int = Query(0, ge=0),
    limit: int = Query(30000, ge=1, le=30000),
    file_changes: bool = Query(False),
    preview: bool = Query(False),
    file_path: str | None = Query(None),
):
    """Return a bounded detail page from the host-side JSONL journal."""
    try:
        return await _run_db(
            project_id,
            lambda: _module().message_events(
                project_id,
                session_id,
                message_id,
                cursor=cursor,
                limit=limit,
                file_changes=file_changes,
                preview=preview,
                file_path=file_path,
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=_error_status(exc), detail=str(exc)) from exc


@router.patch("/{session_id}")
async def rename_session(
    session_id: str,
    req: ChatSessionRenameRequest,
):
    """Rename one chat session."""
    _enforce_project_scope(req.project_id)
    await _enforce_roundtable_edit(req.project_id, [session_id])
    try:
        session = await _run_db(
            req.project_id,
            lambda: _module().rename_session(req.project_id, session_id, req.title),
        )
    except ValueError as exc:
        raise HTTPException(status_code=_error_status(exc), detail=str(exc)) from exc
    if session is None:
        raise HTTPException(status_code=404, detail="Chat session not found")
    return session


@router.patch("/{session_id}/permission-mode")
async def update_permission_mode(
    session_id: str,
    req: ChatSessionPermissionRequest,
):
    """Apply a permission mode to the current run and future turns."""
    _enforce_project_scope(req.project_id)
    try:
        return await _module().update_permission_mode(
            req.project_id,
            session_id,
            req.permission_mode,
        )
    except ValueError as exc:
        raise HTTPException(status_code=_error_status(exc), detail=str(exc)) from exc


@router.post("/{session_id}/fork")
async def fork_session(session_id: str, req: ChatSessionForkRequest):
    """Create an independent native or history-backed chat-session fork."""
    _enforce_project_scope(req.project_id)
    try:
        return await _module().fork_session(
            req.project_id,
            session_id,
            title=req.title,
            engine=req.engine,
            context_mode=req.context_mode,
            model=req.model,
            fast_model=req.fast_model,
            vision_model=req.vision_model,
            provider_id=req.provider_id,
            permission_mode=req.permission_mode,
            fork_message_id=req.fork_message_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=_error_status(exc), detail=str(exc)) from exc


@router.post("/{session_id}/handoff")
async def handoff_session(session_id: str, req: ChatSessionHandoffRequest):
    """Switch engines without creating another visible chat session."""
    _enforce_project_scope(req.project_id)
    try:
        detail = await _run_db(
            req.project_id,
            lambda: _module().handoff_session(
                req.project_id,
                session_id,
                engine=req.engine,
                context_mode=req.context_mode,
                model=req.model,
                fast_model=req.fast_model,
                vision_model=req.vision_model,
                provider_id=req.provider_id,
                permission_mode=req.permission_mode,
            ),
        )
        from services.chat_session_retention import release_main_session_retention
        await release_main_session_retention(req.project_id, session_id)
        await _module().publish_execution_config({
            key: detail.get(key) for key in (
                "id", "project_id", "engine", "provider_id", "model", "fast_model", "vision_model",
                "thinking_effort", "service_tier", "execution_config_revision", "pending_handoff",
            )
        })
        return detail
    except ValueError as exc:
        raise HTTPException(status_code=_error_status(exc), detail=str(exc)) from exc


@router.get("/{session_id}/execution-config")
async def get_execution_config(session_id: str, project_id: str = Query(...)):
    try:
        return await _run_db(project_id, lambda: _module().get_execution_config(project_id, session_id))
    except ValueError as exc:
        raise HTTPException(status_code=_error_status(exc), detail=str(exc)) from exc


@router.patch("/{session_id}/execution-config")
async def update_execution_config(session_id: str, req: ChatExecutionConfigRequest):
    if "response_review" in req.model_fields_set:
        from services.remote_access import has_project_edit_scope
        if not has_project_edit_scope(req.project_id):
            raise HTTPException(status_code=403, detail="Project scope denied")
    try:
        config = await _run_db(req.project_id, lambda: _module().update_execution_config(
            req.project_id, session_id, req.model_dump(exclude_unset=True, exclude={"project_id"}),
        ))
        await _module().publish_execution_config(config)
        return config
    except ValueError as exc:
        raise HTTPException(status_code=_error_status(exc), detail=str(exc)) from exc


class WorktreeCreateRequest(BaseSchema):
    branch_name: str | None = Field(default=None, min_length=1, max_length=255)
    base_branch: str | None = Field(default=None, min_length=1, max_length=255)


class WorktreeDeleteRequest(BaseSchema):
    mode: Literal["keep", "merge"]
    snapshot: str
    target_branch: str | None = None


class SessionWorktreeDeleteRequest(WorktreeDeleteRequest):
    mode: Literal["keep", "merge", "force"]


def _worktree_manager(project_id, *, edit=False):
    from main import project_manager
    from services.remote_access import has_project_edit_scope
    _enforce_project_scope(project_id)
    if edit and not has_project_edit_scope(project_id):
        raise HTTPException(403, "Project scope denied")
    return project_manager


async def _worktree_result(operation):
    from api.git import result
    try:
        return await result(operation)
    except ValueError as exc:
        raise HTTPException(_error_status(exc), detail=str(exc)) from exc


@router.get("/{session_id}/worktree")
async def get_session_worktree(session_id: str, project_id: str = Query(...)):
    from services import chat_worktree
    return await _worktree_result(chat_worktree.status(_worktree_manager(project_id), project_id, session_id))


@router.post("/{session_id}/worktree")
async def create_session_worktree(session_id: str, body: WorktreeCreateRequest, project_id: str = Query(...)):
    from services import chat_worktree
    manager = _worktree_manager(project_id, edit=True)
    await _enforce_roundtable_edit(project_id, [session_id])
    return await _worktree_result(chat_worktree.create(
        manager, _module(), project_id, session_id, body.branch_name, body.base_branch,
    ))


@router.post("/{session_id}/worktree/remove")
async def remove_session_worktree(session_id: str, body: WorktreeDeleteRequest, project_id: str = Query(...)):
    from services import chat_worktree
    manager = _worktree_manager(project_id, edit=True)
    await _enforce_roundtable_edit(project_id, [session_id])
    await _worktree_result(chat_worktree.remove(
        manager, _module(), project_id, session_id, body.mode, body.snapshot, body.target_branch,
    ))
    return {"deleted": True}


@router.delete("/{session_id}")
async def delete_session(
    session_id: str,
    project_id: str = Query(..., alias="project_id"),
    worktree: SessionWorktreeDeleteRequest | None = Body(None),
):
    """Delete one chat session and all of its messages."""
    _enforce_project_scope(project_id)
    await _enforce_roundtable_edit(project_id, [session_id])
    try:
        if worktree:
            from services import chat_worktree
            manager = _worktree_manager(project_id, edit=True)
            deleted = await _worktree_result(chat_worktree.remove(
                manager, _module(), project_id, session_id, worktree.mode, worktree.snapshot, worktree.target_branch,
                finalize=lambda: _module().delete_session(project_id, session_id),
            ))
        else:
            deleted = await _run_db(project_id, lambda: _module().delete_session(project_id, session_id))
    except ValueError as exc:
        raise HTTPException(status_code=_error_status(exc), detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Chat session not found")
    from services.chat_session_retention import release_main_session_retention
    await release_main_session_retention(project_id, session_id)
    return {"deleted": True}


@router.post("/{session_id}/chat")
async def chat_message(
    session_id: str,
    req: ChatMessageRequest,
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
):
    """Queue one chat turn for a session; events stream over WebSocket."""
    from services.remote_access import has_project_edit_scope

    if not has_project_edit_scope(req.project_id):
        raise HTTPException(status_code=403, detail="Project scope denied")
    if req.face_person_ids:
        from api.project_scope import require_catalog_project
        require_catalog_project('')
    try:
        from services.chat_submission import submit_turn
        accepted, config, actual = await _run_db(req.project_id, lambda: submit_turn(
            _module(), req.project_id, session_id, req.content, idempotency_key,
            permission_mode=req.permission_mode,
            plan_mode=req.plan_mode,
            goal_mode=req.goal_mode,
            face_person_ids=req.face_person_ids,
            face_context_recent=req.face_context_recent,
            review_requested=req.response_review,
        ))
    except ValueError as exc:
        raise HTTPException(status_code=_error_status(exc), detail=str(exc)) from exc
    response = accepted.to_dict()
    if response.get("status") == "queued":
        await _module().stop_review_before_new_turn(req.project_id, session_id, accepted.turn_id)
    _module().start_queued_turn(accepted.turn_id)
    return {**response, "execution_config": config, **actual}


@router.post("/reorder")
async def reorder_sessions(
    pid: str = Query(..., alias="project_id"),
    ordered_ids: list[str] = Body(..., embed=True),
):
    """Persist a new display order for a project's chat sessions."""
    _enforce_project_scope(pid)
    try:
        await _run_db(pid, lambda: _module().reorder_sessions(pid, ordered_ids))
    except ValueError as exc:
        raise HTTPException(status_code=_error_status(exc), detail=str(exc)) from exc
    return {"ok": True}


@router.post("/bulk-delete")
async def bulk_delete_sessions(
    pid: str = Query(..., alias="project_id"),
    session_ids: list[str] = Body(..., embed=True),
    worktree_mode: Literal["force"] | None = Body(None),
    worktree_snapshots: dict[str, str] | None = Body(None),
):
    """Delete multiple chat sessions; running sessions are skipped."""
    _enforce_project_scope(pid)
    await _enforce_roundtable_edit(pid, session_ids)
    try:
        if worktree_mode == "force":
            from services import chat_worktree
            from services.git.command import GitError
            manager = _worktree_manager(pid, edit=True)
            result = {"deleted": [], "skipped": [], "failures": {}}
            for session_id in dict.fromkeys(session_ids):
                try:
                    removed = await chat_worktree.remove(
                        manager, _module(), pid, session_id, "force", (worktree_snapshots or {}).get(session_id),
                        finalize=lambda: _module().delete_session(pid, session_id),
                    )
                    if not removed:
                        raise GitError("Chat session not found.", 404)
                    result["deleted"].append(session_id)
                except (GitError, ValueError, OSError) as exc:
                    result["skipped"].append(session_id)
                    result["failures"][session_id] = str(exc)
        else:
            result = await _run_db(pid, lambda: _module().bulk_delete_sessions(pid, session_ids))
    except ValueError as exc:
        raise HTTPException(status_code=_error_status(exc), detail=str(exc)) from exc
    from services.chat_session_retention import release_main_session_retention
    for session_id in result['deleted']:
        await release_main_session_retention(pid, session_id)
    return result


@router.post("/{session_id}/messages/{message_id}/restart-review", status_code=202)
async def restart_response_review(session_id: str, message_id: str, project_id: str = Query(...)):
    from services.remote_access import has_project_edit_scope

    if not has_project_edit_scope(project_id):
        raise HTTPException(status_code=403, detail="Project scope denied")
    module = _module()
    try:
        turn_id = await _run_db(project_id, lambda: module.prepare_response_review_retry(project_id, session_id, message_id))
    except ValueError as exc:
        raise HTTPException(status_code=_error_status(exc), detail=str(exc)) from exc
    module.start_queued_turn(turn_id)
    return {"turn_id": turn_id}


@router.post("/{session_id}/stop")
async def stop_session(session_id: str, project_id: str | None = Query(None)):
    """Stop the running turn of one chat session."""
    _enforce_project_scope(project_id)
    if project_id is not None:

        from services.task_queries import chat_session_exists
        exists = await _run_db(project_id, lambda: chat_session_exists(session_id))
        if not exists:
            raise HTTPException(status_code=404, detail="Chat session not found")
    return {"stopped": await _module().stop_current(session_id, project_id=project_id)}


@router.post("/{session_id}/live-message")
async def send_live_message(session_id: str, req: ChatLiveMessageRequest):
    """Insert a user message into the session's currently running turn."""
    _enforce_project_scope(req.project_id)
    try:
        return await _module().send_live_message(
            session_id,
            req.content,
            project_id=req.project_id,
            pending_insert_ids=req.pending_insert_ids,
        )
    except ValueError as exc:
        raise HTTPException(status_code=_error_status(exc), detail=str(exc)) from exc
