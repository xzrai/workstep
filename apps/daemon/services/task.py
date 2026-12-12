"""Task service — create, run, and manage task execution."""

from services.business_ids import new_id
from services.project_storage import data_directory
import asyncio
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from agent_assistants.event_journal import TurnEventJournal
from models import (
    ActionProposal,
    Task,
    TaskStep,
    Message,
)
from models.base import db_proxy
from models.fields import utc_now
from engines.codex.visualize import convert_visualize_markers
from engines.core.registry import create_engine
from engines.core.events import InternalEvent, is_commentary
from services.workflow_definition import (
    WorkflowDefinition,
    WorkflowValidationError,
    with_step_engine_fallback,
)
from services.task_read_model import task_to_dict
from services.config import DEFAULT_EXECUTION_ENGINE, config_store
from services.messages import (
    create_task_message,
    current_actor_task_fields,
    extract_usage_json,
)
from services.history import (
    event_detail,
    message_artifact_projections,
    project_terminal_message_state,
    restore_running_projection,
    session_id_from_events,
    session_id_from_journal_path,
)
from streaming.bus import EventBus

logger = logging.getLogger(__name__)


class TaskService:
    """Core task execution logic. Callable from API or CLI."""

    def __init__(self, event_bus: EventBus):
        self._event_bus = event_bus
        self._running_engines: dict[str, object] = {}  # task_id → engine
        self._cancelled_tasks: set[str] = set()
        self._event_journal = TurnEventJournal()

    @staticmethod
    def _audit_change(project_id: str | None, task_id: str, action: str, object_name: str | None = None):
        if project_id is None:
            return
        from services.project_audit import record_project_audit, remote_audit_source
        from services.remote_access import get_effective_actor
        actor = get_effective_actor()
        record_project_audit(project_id=project_id, task_id=task_id, action=action,
            result="succeeded", mode="managed" if actor and actor.source == "managed" else "local",
            metadata={"object_name": object_name[:256]} if object_name and remote_audit_source() else None)

    def create_task(
        self,
        title: str,
        cwd: str,
        description: str | None = None,
        engine: str = DEFAULT_EXECUTION_ENGINE,
        workflow: dict | None = None,
        start_step_key: str | None = None,
        review_overrides: dict[str, object] | None = None,
        workflow_id: str | None = None,
        scheduled_start_at: datetime | None = None,
        source_dispatch_id: str | None = None,
        source_project_id: str | None = None,
        source_task_id: str | None = None,
        source_step_key: str | None = None,
        input_manifest: list[dict] | None = None,
        dispatch_lineage: list[str] | None = None,
        creator_fields: dict[str, str] | None = None,
        project_id: str | None = None,
        task_id: str | None = None,
        execution_engine_override: str | None = None,
    ) -> dict:
        """Create a task, optionally skipping steps before its start step."""
        steps = (
            WorkflowDefinition.load(with_step_engine_fallback(workflow, execution_engine_override))
            .compile().to_steps_config()["steps"]
            if workflow is not None
            else [{"key": "do", "engine": None}]
        )
        step_keys = [step["key"] for step in steps]
        if start_step_key is not None and start_step_key not in step_keys:
            raise WorkflowValidationError(
                f"start_step_key: step '{start_step_key}' does not exist"
            )
        if scheduled_start_at is not None:
            if scheduled_start_at.tzinfo is None:
                raise ValueError("scheduled_start_at must include a timezone")
            scheduled_start_at = scheduled_start_at.astimezone(timezone.utc)
            if scheduled_start_at <= utc_now():
                raise ValueError("scheduled_start_at must be in the future")
        execution_keys = set(step_keys)
        if start_step_key is not None:
            execution_keys = {start_step_key}
            changed = True
            while changed:
                changed = False
                for step in steps:
                    if any(dep in execution_keys for dep in step.get("dependsOn", [])) and step["key"] not in execution_keys:
                        execution_keys.add(step["key"])
                        changed = True
        now = utc_now()
        task_id = task_id or new_id(project_id)

        with Task._meta.database.atomic():
            task = Task.create(
                id=task_id,
                coordinator_model_source=config_store.get_assistant_defaults("task_coordinator").get("model_source", "fixed"),
                title=title,
                description=description,
                cwd=cwd,
                engine=engine,
                execution_engine_override=execution_engine_override,
                workflow_id=workflow_id,
                created_at=now,
                updated_at=now,
                scheduled_start_at=scheduled_start_at,
                scheduled_start_state="pending" if scheduled_start_at else None,
                source_dispatch_id=source_dispatch_id,
                source_project_id=source_project_id,
                source_task_id=source_task_id,
                source_step_key=source_step_key,
                input_manifest_json=(
                    json.dumps(input_manifest, ensure_ascii=False)
                    if input_manifest is not None else None
                ),
                dispatch_lineage_json=(
                    json.dumps(dispatch_lineage, ensure_ascii=False)
                    if dispatch_lineage is not None else None
                ),
                **(
                    creator_fields
                    if creator_fields is not None
                    else current_actor_task_fields()
                ),
            )
            if review_overrides:
                from services.task_workflow_config import set_review_override

                for key, review in review_overrides.items():
                    set_review_override(task, key, review, workflow_definition=workflow)
                task.save(only=[Task.workflow_overrides_json])

            for index, step in enumerate(steps):
                TaskStep.create(
                    task=task,
                    step_key=step["key"],
                    status="pending" if step["key"] in execution_keys else "skipped",
                    engine=step.get("engine"),
                )

            self._audit_change(project_id, task.id, "task.create", task.title)
            return task_to_dict(task)

    def update_scheduled_start(
        self, task_id: str, scheduled_start_at: datetime | None,
    ) -> dict | None:
        try:
            task = Task.get_by_id(task_id)
        except Task.DoesNotExist:
            return None
        if any(step.status != "pending" for step in TaskStep.select().where(TaskStep.task == task)):
            raise RuntimeError("Task has already started")
        if scheduled_start_at is not None:
            if scheduled_start_at.tzinfo is None:
                raise ValueError("scheduled_start_at must include a timezone")
            scheduled_start_at = scheduled_start_at.astimezone(timezone.utc)
            if scheduled_start_at <= utc_now():
                raise ValueError("scheduled_start_at must be in the future")
            task.scheduled_start_at = scheduled_start_at
            task.scheduled_start_state = "pending"
            task.scheduled_start_error = None
        else:
            task.scheduled_start_at = None
            task.scheduled_start_state = None
            task.scheduled_start_error = None
        task.updated_at = utc_now()
        task.save()
        return task_to_dict(task)

    def clear_scheduled_start(self, task_id: str) -> None:
        task = Task.get_or_none(Task.id == task_id)
        if task is None or task.scheduled_start_at is None:
            return
        task.scheduled_start_at = None
        task.scheduled_start_state = None
        task.scheduled_start_error = None
        task.updated_at = utc_now()
        task.save()

    def mark_scheduled_start(self, task_id: str, state: str, error: str | None = None) -> dict | None:
        task = Task.get_or_none(Task.id == task_id)
        if task is None:
            return None
        task.scheduled_start_state = state
        task.scheduled_start_error = error
        task.updated_at = utc_now()
        task.save()
        return task_to_dict(task)

    def list_tasks(
        self,
        workflow_id: str | None = None,
        archived: bool = False,
    ) -> list[dict]:
        """List tasks, optionally filtered by workflow and archive state.

        By default archived tasks are hidden from the active board; pass
        ``archived=True`` to list only archived tasks.
        """
        from services.task_queries import formal_tasks

        q = formal_tasks().order_by(Task.updated_at.desc())
        if workflow_id:
            q = q.where(Task.workflow_id == workflow_id)
        q = q.where(Task.archived == (1 if archived else 0))
        return [task_to_dict(t) for t in q]

    def get_task(self, task_id: str) -> dict | None:
        """Get a single task by ID."""
        try:
            task = Task.get_by_id(task_id)
            from services.task_queries import is_debug_task
            result = task_to_dict(task)
            if is_debug_task(task_id):
                result["is_debug"] = True
            return result
        except Task.DoesNotExist:
            return None

    def update_task_description(
        self,
        task_id: str,
        description: str | None,
        review_overrides: dict[str, object] | None = None,
        title: str | None = None,
    ) -> dict | None:
        """Update task context without interrupting an active engine run."""
        try:
            task = Task.get_by_id(task_id)
        except Task.DoesNotExist:
            return None
        if title is not None:
            task.title = title
        if description is not None:
            normalized = description.strip()
            if normalized:
                task.description = normalized
        task.updated_at = utc_now()
        if review_overrides is not None:
            from services.task_workflow_config import replace_review_overrides
            replace_review_overrides(task, review_overrides)
            task.review_overrides_json = None
            task.state_version += 1
        task.save()
        return task_to_dict(task)

    def get_task_history(
        self,
        task_id: str,
        limit: int = 50,
        offset: int = 0,
        workstep_dir: str | None = None,
    ) -> list[dict]:
        """Get chat history for a task with pagination."""
        try:
            Task.get_by_id(task_id)
        except Task.DoesNotExist:
            return []

        messages = list(
            Message.select()
            .where(Message.task == task_id)
            .order_by(Message.sequence.desc(), Message.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        result = []
        artifact_projections = message_artifact_projections(task_id, messages)
        import json as json_mod
        for msg in reversed(messages):
            step_run_id, artifact_round = artifact_projections[msg.id]
            entry = {
                "id": msg.id,
                "role": msg.role,
                "content": convert_visualize_markers(msg.content or ""),
                "author_id": msg.author_id,
                "author_username": msg.author_username,
                "author_name": msg.author_name,
                "schedule_run_id": msg.schedule_run_id,
                "author_type": msg.author_type,
                "reply_to_message_id": msg.reply_to_message_id,
                "initiated_by_user_id": msg.initiated_by_user_id,
                "initiated_by_username": msg.initiated_by_username,
                "initiated_by_name": msg.initiated_by_name,
                "identity_source": msg.identity_source,
                "access_source": msg.access_source,
                "author_device_id": msg.author_device_id,
                "author_device_name": msg.author_device_name,
                "step_key": msg.step_key,
                "context_step_key": msg.context_step_key,
                "channel": msg.channel,
                "sequence": msg.sequence,
                "run_status": msg.run_status,
                "step_run_id": step_run_id,
                "artifact_round": artifact_round,
                **({"orchestration": json.loads(msg.orchestration_json)} if msg.orchestration_json else {}),
                "engine": msg.engine,
                "model": msg.model,
                "started_at": msg.started_at,
                "ended_at": msg.ended_at,
                "created_at": msg.created_at,
                "events": [],
                "prompt": None,
                "usage": None,
                "session_id": session_id_from_journal_path(msg),
                "proposals": [],
            }
            if msg.events_json:
                try:
                    entry["events"] = json_mod.loads(msg.events_json)
                    entry["session_id"] = (
                        session_id_from_events(entry["events"])
                        or entry["session_id"]
                    )
                except Exception:
                    pass
            detail = event_detail(msg)
            if detail is not None:
                entry["event_detail"] = detail
            restore_running_projection(entry, msg, workstep_dir)
            project_terminal_message_state(entry, msg)
            if msg.prompt_json:
                try:
                    prompt_data = json_mod.loads(msg.prompt_json)
                    entry["prompt"] = prompt_data.get("prompt")
                except Exception:
                    pass
            if msg.usage_json:
                try:
                    entry["usage"] = json_mod.loads(msg.usage_json)
                except Exception:
                    pass
            if msg.channel in {"coordinator", "archive_experience"}:
                from agent_assistants.prompt_input import get_prompt_view
                entry["prompt"] = get_prompt_view(workstep_dir, msg.id) or entry["prompt"]
            entry["proposals"] = [
                {
                    "id": proposal.id,
                    "type": proposal.type,
                    "target_step_key": proposal.target_step_key,
                    "payload": json_mod.loads(proposal.payload_json),
                    "impact": (
                        json_mod.loads(proposal.impact_json)
                        if proposal.impact_json else None
                    ),
                    "status": proposal.status,
                    "result": (
                        json_mod.loads(proposal.result_json)
                        if proposal.result_json else None
                    ),
                    "error": proposal.error,
                }
                for proposal in ActionProposal.select().where(
                    ActionProposal.source_message == msg
                )
            ]
            result.append(entry)
        return result

    async def run_task(self, task_id: str, prompt: str) -> None:
        """Run a task: spawn engine, stream events to event bus.

        This is the core execution loop. Runs as an async task
        so the caller can await it or fire-and-forget.
        """
        prepared = await asyncio.to_thread(self._prepare_legacy_run, task_id)
        if prepared is None:
            logger.error("Task not found: %s", task_id)
            return
        engine_id, cwd, msg_id, journal_ref = prepared
        engine = await asyncio.to_thread(create_engine, engine_id)
        if not engine:
            await self._publish(task_id, "do", {
                "type": "error",
                "data": {"message": f"Unknown engine: {engine_id}"},
            })
            return

        await self._publish(task_id, "do", {
            "type": "status",
            "data": {"status": "running", "task_id": task_id},
        })

        # Store engine reference for cancellation
        self._cancelled_tasks.discard(task_id)
        self._running_engines[task_id] = engine

        events_collected = []
        content_parts = []
        reported_error: str | None = None

        try:
            spawn = getattr(engine, "spawn_with_retry", engine.spawn)
            async for event in spawn(prompt=prompt, cwd=cwd):
                normalize_event = getattr(engine, "normalize_event", None)
                if normalize_event is not None:
                    event = normalize_event(event)
                if event is None:
                    continue
                events_collected.append(event.to_dict())
                await self._event_journal.arecord(journal_ref, event.to_dict())

                # Collect text content
                if event.type == "agent_message_chunk" and not is_commentary(event):
                    content = event.data.get("content") or {}
                    content_parts.append(content.get("text", ""))
                elif event.type == "error" and reported_error is None:
                    reported_error = str(
                        event.data.get("message") or "Engine reported an error"
                    )

                # Broadcast to WebSocket
                await self._publish(task_id, "do", {
                    "type": event.type,
                    "data": {**event.data, "task_id": task_id},
                })

        except Exception as e:
            logger.exception("Engine spawn failed for task %s", task_id)
            await self._publish(task_id, "do", {
                "type": "error",
                "data": {"message": str(e)},
            })
            step_status = "failed"
            step_error = str(e)
            task_status = "failed"
        else:
            if task_id in self._cancelled_tasks:
                # 手动停止：与普通失败区分，前端显示「手动停止」。
                step_status = "cancelled"
                step_error = "Stopped manually"
                task_status = "stopped"
            elif reported_error is not None:
                step_status = "failed"
                step_error = reported_error
                task_status = "failed"
            else:
                step_status = "passed"
                step_error = None
                task_status = "completed"
        finally:
            try:
                await self._event_journal.afinish(
                    journal_ref,
                    {"type": "status", "data": {"status": step_status}},
                )
                journal_snapshot = await self._event_journal.asnapshot(journal_ref)
                await asyncio.to_thread(
                    self._finish_legacy_run,
                    task_id,
                    msg_id,
                    step_status,
                    step_error,
                    task_status,
                    events_collected,
                    content_parts,
                    journal_snapshot,
                )
            except Exception:
                logger.exception("Failed to update message %s", msg_id)

            # Clean up engine reference
            self._running_engines.pop(task_id, None)

            self._cancelled_tasks.discard(task_id)

            await self._publish(task_id, "do", {
                "type": "status",
                "data": {"status": step_status, "task_id": task_id},
            })
            if task_status == "completed":
                await self._publish(task_id, "", {
                    "type": "status",
                    "data": {"status": task_status, "task_id": task_id},
                })

    async def shutdown(self) -> None:
        await self._event_journal.aclose()

    def _prepare_legacy_run(self, task_id: str):
        try:
            task = Task.get_by_id(task_id)
        except Task.DoesNotExist:
            return None
        task.status = "running"
        task.status_reason = 'execution'
        task.updated_at = utc_now()
        task.save()
        step = TaskStep.get((TaskStep.task == task) & (TaskStep.step_key == "do"))
        step.status = "running"
        step.started_at = utc_now()
        step.save()
        msg_id = new_id()
        message_started_at = utc_now()
        journal_ref = self._event_journal.start(
            data_directory(task.cwd),
            f"task-{task.id}",
            msg_id,
        )
        create_task_message(
            id=msg_id,
            task=task,
            channel="execution",
            step_key="do",
            role="assistant",
            run_id=msg_id,
            run_status="running",
            event_log_path=journal_ref.relative_path,
            position=1,
            started_at=message_started_at,
            created_at=message_started_at,
        )
        return task.engine or DEFAULT_EXECUTION_ENGINE, task.cwd, msg_id, journal_ref

    @staticmethod
    def _finish_legacy_run(
        task_id, msg_id, step_status, step_error, task_status,
        events_collected, content_parts, journal_snapshot,
    ):
        task = Task.get_by_id(task_id)
        step = TaskStep.get((TaskStep.task == task) & (TaskStep.step_key == "do"))
        step.status = step_status
        step.error = step_error
        step.ended_at = utc_now()
        step.save()
        task.status = task_status
        task.status_reason = {'failed': 'engine_error', 'stopped': 'user_stop'}.get(task_status)
        task.updated_at = utc_now()
        task.save()
        msg = Message.get_by_id(msg_id)
        summary_events = journal_snapshot["events"]
        msg.events_json = (
            json.dumps(summary_events, ensure_ascii=False)
            if summary_events else None
        )
        msg.event_summary_json = json.dumps(
            journal_snapshot["summary"], ensure_ascii=False
        )
        msg.event_count = journal_snapshot["summary"]["event_count"]
        msg.last_event_seq = journal_snapshot["summary"]["last_event_seq"]
        msg.usage_json = extract_usage_json(events_collected)
        msg.content = "".join(content_parts)
        msg.run_status = (
            "cancelled" if step_status == "cancelled"
            else "succeeded" if step_status == "passed"
            else "failed"
        )
        msg.ended_at = utc_now()
        msg.save()

    async def cancel_task(self, task_id: str) -> bool:
        """Cancel a running task (idempotent)."""
        if task_id in self._cancelled_tasks:
            return True
        engine = self._running_engines.get(task_id)
        if not engine:
            return False
        self._cancelled_tasks.add(task_id)
        try:
            await engine.stop()
        except Exception:
            logger.exception("Engine stop raised during cancel for task %s", task_id)
        return True

    async def pause_task(self, task_id: str, project_id: str | None = None) -> bool:
        """Pause a running task."""
        return await asyncio.to_thread(self._pause_task_sync, task_id, project_id)

    @staticmethod
    def _pause_task_sync(task_id: str, project_id: str | None = None) -> bool:
        with db_proxy.atomic("IMMEDIATE"):
            task = Task.get_or_none(Task.id == task_id)
            if task is None:
                return False
            task.status = "stopped"
            task.status_reason = 'user_stop'
            task.updated_at = utc_now()
            task.save()
            if project_id:
                from services.project_audit import record_project_audit
                from services.remote_access import get_effective_actor

                actor = get_effective_actor()
                record_project_audit(
                    project_id=project_id, task_id=task_id,
                    action="task.pause", result="succeeded",
                    mode="managed" if actor is not None and actor.source == "managed" else "local",
                    metadata={"status": "stopped"},
                )
            return True

    def delete_task(self, task_id: str, project_id: str, *, workstep_dir: str | Path,
                    keep_worktrees: bool = False) -> bool:
        """Delete a task."""
        try:
            with Task._meta.database.atomic():
                task = Task.get_by_id(task_id)
                from services.task_state import task_has_active_execution
                if task_has_active_execution(task):
                    raise RuntimeError("Running tasks cannot be deleted")
                from services.task_schedule_runtime import invalidate_task_schedules
                from services.task_owned_storage import delete_task_artifacts

                delete_task_artifacts(workstep_dir, task.workflow_id, task_id, keep_worktrees=keep_worktrees)
                invalidate_task_schedules(task_id)
                self._event_journal.delete_session(workstep_dir, f"task-{task_id}")
                task.delete_instance(recursive=True)
                self._audit_change(project_id, task_id, "task.delete", task.title)
                return True
        except Task.DoesNotExist:
            return False

    def archive_task(self, task_id: str, project_id: str | None = None) -> bool:
        """Archive a task so it disappears from the active board."""
        try:
            with Task._meta.database.atomic():
                task = Task.get_by_id(task_id)
                from services.task_state import task_has_active_execution
                if task_has_active_execution(task):
                    raise RuntimeError("Running tasks cannot be archived")
                from services.task_schedule_runtime import invalidate_task_schedules
                invalidate_task_schedules(task_id)
                task.archived = 1
                self.clear_scheduled_start(task_id)
                task.updated_at = utc_now()
                task.save()
                self._audit_change(project_id, task_id, "task.archive")
                return True
        except Task.DoesNotExist:
            return False

    def unarchive_task(self, task_id: str, project_id: str | None = None) -> bool:
        """Restore an archived task back to the active board."""
        try:
            with Task._meta.database.atomic():
                task = Task.get_by_id(task_id)
                if not task.archived:
                    return False
                task.archived = 0
                task.updated_at = utc_now()
                task.save()
                self._audit_change(project_id, task_id, "task.unarchive")
                return True
        except Task.DoesNotExist:
            return False

    def copy_task(
        self,
        task_id: str,
        new_title: str,
        project_id: str,
        creator_fields: dict[str, str] | None = None,
        cwd_override: str | None = None,
    ) -> dict | None:
        """Copy a task with a new title."""
        try:
            with Task._meta.database.atomic():
                original = Task.get_by_id(task_id)
                now = utc_now()
                copied_id = new_id(project_id)
                # Create new task
                new_task = Task.create(
                    id=copied_id,
                    coordinator_model_source=original.coordinator_model_source,
                    title=new_title,
                    description=original.description,
                    cwd=cwd_override or original.cwd,
                    engine=original.engine or DEFAULT_EXECUTION_ENGINE,
                    execution_engine_override=original.execution_engine_override,
                    workflow_id=original.workflow_id,
                    workflow_overrides_json=original.workflow_overrides_json,
                    review_overrides_json=original.review_overrides_json,
                    created_at=now,
                    updated_at=now,
                    **(creator_fields if creator_fields is not None else current_actor_task_fields()),
                )

                # Copy task steps
                for step in TaskStep.select().where(TaskStep.task == original):
                    TaskStep.create(
                        task=new_task,
                        step_key=step.step_key,
                        status="pending",
                        engine=step.engine,
                        execution_config_json=step.execution_config_json,
                    )

                self._audit_change(project_id, new_task.id, "task.copy", new_task.title)
                return task_to_dict(new_task)
        except Task.DoesNotExist:
            return None

    async def _publish(self, task_id: str, step_key: str, event: dict):
        """发布出口：内部事件 → AG-UI 标准事件后推送。"""
        from engines.core.agui import AGUIContext, to_agui_events

        payload = {
            "task_id": task_id,
            "step_key": step_key,
            **event,
        }
        from services.remote_project import current_actor_event_fields
        payload.update(current_actor_event_fields())
        ctx = AGUIContext.from_event(payload)
        for agui_event in to_agui_events(payload, ctx):
            await self._event_bus.publish(agui_event)


# Will be initialized in main.py with the actual event bus
task_service: TaskService | None = None
