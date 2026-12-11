"""Project schedule module: rule compilation, persistence and dispatch."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json

from services.business_ids import new_id
from models import Schedule, ScheduleRun, Task
from models.base import db_proxy
from models.fields import utc_now
from services.config import DEFAULT_EXECUTION_ENGINE, config_store
from services.messages import current_actor_task_fields
from services.remote_access import get_effective_actor
from services.schedule_rules import (
    ScheduleValidationError,
    _as_utc,
    compile_rule,
    describe_rule,
    preview_rule,
)


# task_template.mode: "static" (default, backward compatible) or "agent".
AGENT_MODE = "agent"
DEFAULT_AGENT_RETRY_COUNT = 2
# Bounded wall-clock budget for one agent-mode run attempt.
SCHEDULE_AGENT_TIMEOUT_SECONDS = 10 * 60


class ScheduleModule:
    """Deep project schedule interface shared by HTTP, CLI and agent tools."""

    def __init__(
        self,
        project_manager,
        task_service,
        workflow_runtime,
        task_agent=None,
        coordinator=None,
        notification_sender=None,
        chat_sessions=None,
        channel_sessions=None,
    ):
        self._projects = project_manager
        self._tasks = task_service
        self._runtime = workflow_runtime
        self._task_agent = task_agent
        self._coordinator = coordinator
        self._notification_sender = notification_sender
        self._chat_sessions = chat_sessions
        self._channel_sessions = channel_sessions
        self._stop = asyncio.Event()
        self._loop_task: asyncio.Task | None = None
        self._workers: set[asyncio.Task] = set()
        self._closing = False

    async def start(self) -> None:
        """Skip offline misfires, restore queues, then start polling."""
        self._closing = False
        self._stop.clear()
        await self.tick(utc_now(), startup=True)
        self._loop_task = asyncio.create_task(
            self._poll(), name="workstep-schedule-loop"
        )

    async def shutdown(self) -> None:
        """Stop background scheduling without cancelling workflow runs."""
        self._closing = True
        self._stop.set()
        if self._loop_task is not None:
            await self._loop_task
            self._loop_task = None
        for worker in list(self._workers):
            worker.cancel()
        if self._workers:
            await asyncio.gather(*self._workers, return_exceptions=True)

    async def _poll(self) -> None:
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=15)
            except TimeoutError:
                await self.tick(utc_now())

    def _spawn(self, coroutine, *, name: str) -> None:
        worker = asyncio.create_task(coroutine, name=name)
        self._workers.add(worker)
        worker.add_done_callback(self._workers.discard)

    async def wait_idle(self) -> None:
        """Wait until all currently queued dispatch workers are terminal."""
        while self._workers:
            await asyncio.gather(*list(self._workers), return_exceptions=True)

    async def _run_db(self, project_id: str, operation):
        """Serialize project Peewee work outside the event loop."""
        return await self._projects.run_db(
            project_id,
            lambda _project: operation(),
        )

    @staticmethod
    def _to_dict(row: Schedule) -> dict:
        rule = json.loads(row.rule_json)
        task_template = dict(json.loads(row.task_template_json))
        creator = task_template.pop("_creator", None)
        creator = creator if isinstance(creator, dict) else {}
        return {
            "id": row.id,
            "name": row.name,
            "target_type": row.target_type,
            "target_session_id": row.target_session_id,
            "target_task_id": row.target_task_id,
            "instruction": row.instruction,
            "stop_condition": row.stop_condition,
            "notification": json.loads(row.notification_json),
            "workflow_id": row.workflow_id,
            "task_template": task_template,
            "creator_name": str(creator.get("name") or "").strip() or None,
            "creator_username": str(creator.get("username") or "").strip() or None,
            "rule": rule,
            "summary": describe_rule(rule),
            "cron_expression": row.cron_expression,
            "timezone": row.timezone,
            "execution_mode": row.execution_mode,
            "overlap_policy": row.overlap_policy,
            "status": row.status,
            "invalid_reason": row.invalid_reason,
            "next_run_at": row.next_run_at,
            "last_run_at": row.last_run_at,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

    def _workflow(self, project, workflow_id: str):
        workflow = project.workflow_by_id(workflow_id)
        if workflow is None:
            raise ScheduleValidationError(f"Workflow not found: {workflow_id}")
        return workflow

    @staticmethod
    def _template_mode(task_template: dict) -> str:
        return str(task_template.get("mode") or "static")

    @staticmethod
    def _template_creator_fields(task_template: dict) -> dict[str, str | None]:
        raw = task_template.get("_creator")
        if not isinstance(raw, dict):
            return {}
        return {
            "creator_id": str(raw.get("id") or "").strip(),
            "creator_username": str(raw.get("username") or "").strip() or None,
            "creator_name": str(raw.get("name") or "").strip(),
            "creator_device_id": str(raw.get("device_id") or "").strip(),
            "creator_device_name": str(raw.get("device_name") or "").strip(),
            "identity_source": raw.get("identity_source"),
            "access_source": raw.get("access_source"),
        }

    @classmethod
    def _normalize_template(cls, task_template: dict) -> dict:
        normalized = dict(task_template)
        if (
            cls._template_mode(normalized) != AGENT_MODE
            and not str(normalized.get("title") or "").strip()
        ):
            description = str(normalized.get("description") or "").strip()
            normalized["title"] = f"{description[:10]}..."
        return normalized

    def _validate_template(
        self,
        project,
        task_template: dict,
        workflow: dict | None = None,
    ) -> None:
        if self._template_mode(task_template) == AGENT_MODE:
            if not str(task_template.get("instruction") or "").strip():
                raise ScheduleValidationError(
                    "task_template.instruction is required in agent mode"
                )
            candidates = task_template.get("candidate_workflow_ids") or []
            if candidates:
                active_ids = {
                    wf["id"]
                    for wf in project.workflows
                    if not wf.get("deleted")
                }
                missing = next(
                    (wid for wid in candidates if wid not in active_ids),
                    None,
                )
                if missing is not None:
                    raise ScheduleValidationError(
                        f"candidate workflow not found: {missing}"
                    )
            return
        start_key = task_template.get("start_step_key")
        if not start_key or workflow is None:
            return
        from services.workflow_definition import WorkflowDefinition
        keys = {
            item["key"]
            for item in WorkflowDefinition.load(workflow["steps"])
            .compile().to_steps_config()["steps"]
        }
        if str(start_key) not in keys:
            raise ScheduleValidationError(
                f"start_step_key does not exist: {start_key}"
            )

    @staticmethod
    def _validate_target(target_type, task_id, instruction, stop_condition, overlap, session_id=None, project_id=None):
        if target_type == "session":
            from services.session_schedule_runtime import validate_session_target
            validate_session_target(project_id, session_id, instruction, task_id, stop_condition, overlap)
            return
        if session_id:
            raise ScheduleValidationError("Session target requires session schedule")
        if target_type not in {"project", "task"} or stop_condition not in {"manual", "task_terminal"}:
            raise ScheduleValidationError("Invalid schedule target or stop condition")
        if target_type == "project":
            if task_id or instruction or stop_condition != "manual":
                raise ScheduleValidationError("Project schedules cannot carry a task target")
            return
        if not task_id or not str(instruction or "").strip():
            raise ScheduleValidationError("Task target and instruction are required")
        task = Task.get_or_none(Task.id == task_id)
        if task is None or task.archived:
            raise ScheduleValidationError("Target task does not exist or is archived")
        if overlap != "skip":
            raise ScheduleValidationError("Task schedules require skip overlap policy")
        from services.task_schedule_runtime import task_is_terminal
        if stop_condition == "task_terminal" and task_is_terminal(task):
            raise ScheduleValidationError("Target task is already terminal")

    def create(
        self,
        project_id: str,
        *,
        name: str,
        workflow_id: str = "",
        task_template: dict | None = None,
        target_type: str = "project",
        target_task_id: str | None = None,
        target_session_id: str | None = None,
        idempotency_key: str | None = None,
        instruction: str | None = None,
        stop_condition: str = "manual",
        notification: dict | None = None,
        rule: dict,
        execution_mode: str = "workflow",
        overlap_policy: str = "skip",
    ) -> dict:
        if target_type == "session" and notification and notification.get("enabled"):
            raise ScheduleValidationError("Conversation notifications follow the original channel")
        if target_type in {"task", "session"} and (workflow_id or task_template or execution_mode != "workflow"):
            raise ScheduleValidationError("Task schedules cannot contain project task creation settings")
        task_template = {} if target_type in {"task", "session"} else self._normalize_template(task_template or {})
        if idempotency_key:
            with self._projects.activate_project_by_id(project_id):
                existing = Schedule.get_or_none(Schedule.idempotency_key == idempotency_key)
                if existing is not None:
                    if (existing.target_type, existing.target_session_id, existing.instruction) != (target_type, target_session_id, (instruction or '').strip() or None):
                        raise ScheduleValidationError("Idempotency key already used for another request")
                    return self._to_dict(existing)
        from services.session_schedule_runtime import resolve_relative_rule
        rule = resolve_relative_rule(dict(rule))
        if rule.get("kind") == "minutes":
            rule["anchor_at"] = utc_now().isoformat()
        creator = current_actor_task_fields()
        task_template.pop("_creator", None)
        if creator:
            actor = get_effective_actor()
            task_template["_creator"] = {
                "id": creator["creator_id"],
                "username": creator["creator_username"],
                "name": creator["creator_name"],
                "device_id": creator["creator_device_id"],
                "device_name": creator["creator_device_name"],
                "identity_source": creator.get("identity_source"),
                "access_source": creator.get("access_source"),
                "source": actor.source if actor is not None else None,
            }
        if execution_mode not in {"workflow", "immediate", "manual"}:
            raise ScheduleValidationError("Invalid execution_mode")
        if overlap_policy not in {"skip", "parallel", "queue"}:
            raise ScheduleValidationError("Invalid overlap_policy")
        if not str(name).strip():
            raise ScheduleValidationError("name is required")
        preview = preview_rule(rule)
        next_run_at = _as_utc(preview["next_runs"][0] if preview["next_runs"] else None)
        if next_run_at is None:
            raise ScheduleValidationError("The schedule has no future occurrence")
        with self._projects.activate_project_by_id(project_id) as project:
            self._validate_target(target_type, target_task_id, instruction, stop_condition, overlap_policy, target_session_id, project_id)
            if target_type in {"task", "session"}:
                pass
            elif self._template_mode(task_template) == AGENT_MODE:
                workflow_id = str(workflow_id or "").strip()
                self._validate_template(project, task_template)
            else:
                workflow = self._workflow(project, workflow_id)
                self._validate_template(project, task_template, workflow)
            from services.schedule_notifications import normalize_notification
            from services.session_schedule_runtime import channel_destination
            notification = ((channel_destination(target_session_id) or {"enabled": False}) if target_type == "session" else normalize_notification(project_id, notification, target_task_id if target_type == "task" else None))
            now = utc_now()
            with db_proxy.atomic("IMMEDIATE"):
                row = Schedule.create(
                    id=new_id(project_id),
                    name=str(name).strip(),
                    target_type=target_type, target_task_id=target_task_id,
                    target_session_id=target_session_id, idempotency_key=idempotency_key,
                    instruction=instruction.strip() if instruction else None,
                    stop_condition=stop_condition,
                    notification_json=json.dumps(notification, ensure_ascii=False),
                    workflow_id=workflow_id,
                    task_template_json=json.dumps(task_template, ensure_ascii=False),
                    rule_json=json.dumps(rule, ensure_ascii=False),
                    cron_expression=preview["cron_expression"],
                    timezone=preview["timezone"],
                    execution_mode=execution_mode,
                    overlap_policy=overlap_policy,
                    status="active",
                    next_run_at=next_run_at,
                    created_at=now,
                    updated_at=now,
                )
                self._record_schedule_audit(project_id, row, "schedule.create")
                return self._to_dict(row)

    def list(self, project_id: str, target_type=None, task_id=None, session_id=None) -> list[dict]:
        with self._projects.activate_project_by_id(project_id):
            items = [
                self._to_dict(row)
                for row in Schedule.select().where(Schedule.status != "deleted").order_by(Schedule.created_at.desc())
                if (not target_type or row.target_type == target_type)
                and (not task_id or row.target_task_id == task_id)
                and (not session_id or row.target_session_id == session_id)
            ]
            task_ids = {item["target_task_id"] for item in items if item["target_type"] == "task"}
            titles = dict(Task.select(Task.id, Task.title).where(Task.id.in_(task_ids)).tuples()) if task_ids else {}
            from models.chat_session import ChatSession
            session_ids = {item["target_session_id"] for item in items if item["target_type"] == "session"}
            session_titles = dict(ChatSession.select(ChatSession.id, ChatSession.title).where(ChatSession.id.in_(session_ids)).tuples()) if session_ids else {}
            for item in items:
                if item["target_type"] == "session":
                    item["target_session_title"] = session_titles.get(item["target_session_id"])
                if item["target_type"] == "task":
                    item["target_task_title"] = titles.get(item["target_task_id"])
            return items

    def get(self, project_id: str, schedule_id: str) -> dict:
        with self._projects.activate_project_by_id(project_id):
            row = Schedule.get_or_none(Schedule.id == schedule_id)
            if row is None:
                raise ValueError(f"Schedule not found: {schedule_id}")
            return self._to_dict(row)

    def task_summaries(self, project_id: str, task_id: str) -> dict:
        """Task-share viewing projection excludes project and notification configuration."""
        fields = ("id", "name", "rule", "summary", "status", "next_run_at", "instruction")
        return {"schedules": [{key: row[key] for key in fields}
                              for row in self.list(project_id, target_type="task", task_id=task_id)]}

    def update(self, project_id: str, schedule_id: str, **changes) -> dict:
        with self._projects.activate_project_by_id(project_id) as project:
            row = Schedule.get_or_none(Schedule.id == schedule_id)
            if row is None:
                raise ValueError(f"Schedule not found: {schedule_id}")
            if row.status == "deleted":
                raise ValueError("Schedule was deleted")
            if changes.get("target_type", row.target_type) != row.target_type or changes.get("target_task_id", row.target_task_id) != row.target_task_id or changes.get("target_session_id", row.target_session_id) != row.target_session_id:
                raise ScheduleValidationError("Schedule target is immutable")
            instruction = changes.get("instruction", row.instruction)
            stop_condition = changes.get("stop_condition", row.stop_condition)
            self._validate_target(row.target_type, row.target_task_id, instruction, stop_condition, changes.get("overlap_policy", row.overlap_policy), row.target_session_id, project_id)
            if not str(changes.get("name", row.name)).strip():
                raise ScheduleValidationError("name is required")
            workflow_id = changes.get("workflow_id", row.workflow_id)
            task_template = changes.get(
                "task_template", json.loads(row.task_template_json)
            )
            existing_template = json.loads(row.task_template_json)
            task_template = (dict(task_template) if row.target_type in {"task", "session"}
                             else self._normalize_template(task_template))
            task_template.pop("_creator", None)
            if isinstance(existing_template.get("_creator"), dict):
                task_template["_creator"] = existing_template["_creator"]
            if not task_template.get("_creator"):
                creator = current_actor_task_fields()
                if creator:
                    actor = get_effective_actor()
                    task_template["_creator"] = {
                        "id": creator["creator_id"],
                        "username": creator["creator_username"],
                        "name": creator["creator_name"],
                        "device_id": creator["creator_device_id"],
                        "device_name": creator["creator_device_name"],
                        "identity_source": creator.get("identity_source"),
                        "access_source": creator.get("access_source"),
                        "source": actor.source if actor is not None else None,
                    }
            if row.target_type in {"task", "session"}:
                if changes.get("workflow_id") or changes.get("task_template") or changes.get("execution_mode", "workflow") != "workflow":
                    raise ScheduleValidationError("Task schedules cannot create workflow tasks")
            elif self._template_mode(task_template) == AGENT_MODE:
                workflow_id = str(workflow_id or "").strip()
                self._validate_template(project, task_template)
            else:
                workflow = self._workflow(project, workflow_id)
                self._validate_template(project, task_template, workflow)
            from services.session_schedule_runtime import resolve_relative_rule
            rule = resolve_relative_rule(dict(changes.get("rule", json.loads(row.rule_json))))
            if rule.get("kind") == "minutes":
                rule["anchor_at"] = utc_now().isoformat()
            preview = preview_rule(rule)
            next_run = _as_utc(preview["next_runs"][0] if preview["next_runs"] else None)
            if next_run is None:
                raise ScheduleValidationError("The schedule has no future occurrence")
            execution_mode = changes.get("execution_mode", row.execution_mode)
            overlap_policy = changes.get("overlap_policy", row.overlap_policy)
            if execution_mode not in {"workflow", "immediate", "manual"}:
                raise ScheduleValidationError("Invalid execution_mode")
            if overlap_policy not in {"skip", "parallel", "queue"}:
                raise ScheduleValidationError("Invalid overlap_policy")
            if row.target_type == "session" and (changes.get("notification") or {}).get("enabled"):
                raise ScheduleValidationError("Conversation notifications follow the original channel")
            if "notification" in changes and row.target_type != "session":
                from services.schedule_notifications import normalize_notification
                row.notification_json = json.dumps(normalize_notification(project_id, changes["notification"], row.target_task_id), ensure_ascii=False)
            row.instruction = instruction.strip() if instruction else None
            row.stop_condition = stop_condition
            row.name = str(changes.get("name", row.name)).strip()
            row.workflow_id = workflow_id
            row.task_template_json = json.dumps(task_template, ensure_ascii=False)
            row.rule_json = json.dumps(rule, ensure_ascii=False)
            row.cron_expression = preview["cron_expression"]
            row.timezone = preview["timezone"]
            row.execution_mode = execution_mode
            row.overlap_policy = overlap_policy
            if row.status in {"active", "invalid", "completed"}:
                row.status = "active"
                row.invalid_reason = None
                row.next_run_at = next_run
            with db_proxy.atomic("IMMEDIATE"):
                row.updated_at = utc_now()
                row.save()
                self._record_schedule_audit(project_id, row, "schedule.update")
                return self._to_dict(row)

    def delete(self, project_id: str, schedule_id: str) -> None:
        with self._projects.activate_project_by_id(project_id):
            with db_proxy.atomic("IMMEDIATE"):
                row = Schedule.get_or_none(Schedule.id == schedule_id)
                if row is None:
                    raise ValueError(f"Schedule not found: {schedule_id}")
                if row.target_type in {"task", "session"}:
                    row.status = "deleted"
                    row.next_run_at = None
                    row.save()
                else:
                    ScheduleRun.delete().where(ScheduleRun.schedule == row).execute()
                    row.delete_instance()
                self._record_schedule_audit(project_id, row, "schedule.delete")

    @staticmethod
    def _run_to_dict(row: ScheduleRun) -> dict:
        # Older scheduler runs followed the workflow after task creation.
        # Their terminal workflow status does not describe the schedule trigger.
        from models import CoordinatorTurn
        turn = CoordinatorTurn.get_or_none(CoordinatorTurn.id == row.coordinator_turn_id) if row.coordinator_turn_id else None
        task_created = not row.created_tasks_json and not row.coordinator_turn_id and bool(row.task_id) and row.status in {
            "running", "succeeded", "failed"
        }
        return {
            "id": row.id,
            "schedule_id": row.schedule_id,
            "scheduled_for": row.scheduled_for,
            "status": "created" if task_created else row.status,
            "reason": None if task_created else row.reason,
            "task_id": row.task_id,
            "created_tasks": json.loads(row.created_tasks_json) if row.created_tasks_json else [],
            "generated_tasks": json.loads(row.generated_tasks_json) if row.generated_tasks_json is not None else None,
            "workflow_run_id": row.workflow_run_id,
            "notification_status": row.notification_status if row.notification_json else "disabled",
            "notification_error": row.notification_error,
            "coordinator_turn_id": row.coordinator_turn_id,
            "session_id": row.session_id,
            "user_message_id": turn.user_message_id if turn else row.session_user_message_id,
            "assistant_message_id": turn.assistant_message_id if turn else row.session_assistant_message_id,
            "instruction": row.instruction,
            "started_at": row.started_at,
            "ended_at": row.ended_at,
            "created_at": row.created_at,
        }

    def list_runs(
        self, project_id: str, schedule_id: str, limit: int = 50, offset: int = 0
    ) -> list[dict]:
        return self.run_page(project_id, schedule_id, limit, offset)["runs"]

    def run_page(
        self, project_id: str, schedule_id: str, limit: int, offset: int, status: str | None = None
    ) -> dict:
        with self._projects.activate_project_by_id(project_id):
            if not Schedule.select().where(Schedule.id == schedule_id).exists():
                raise ValueError(f"Schedule not found: {schedule_id}")
            history = ScheduleRun.select().where(ScheduleRun.schedule == schedule_id)
            query = history.where(ScheduleRun.status == status) if status else history
            rows = list(query.order_by(ScheduleRun.scheduled_for.desc(), ScheduleRun.id.desc())
                        .offset(offset).limit(limit + 1))
            return {
                "runs": [self._run_to_dict(row) for row in rows[:limit]],
                "limit": limit,
                "offset": offset,
                "has_more": len(rows) > limit,
                "has_active": history.where(ScheduleRun.status.in_(("queued", "running"))).exists(),
            }

    def _next_after(self, row: Schedule, current: datetime) -> datetime | None:
        rule = json.loads(row.rule_json)
        if rule.get("kind") == "once":
            return None
        preview = preview_rule(rule, now=current, count=1)
        return _as_utc(preview["next_runs"][0] if preview["next_runs"] else None)

    async def run_now(self, project_id: str, schedule_id: str) -> dict:
        """Dispatch saved project configuration without consuming a timed occurrence."""
        def claim():
            with db_proxy.atomic("IMMEDIATE"):
                row = self._get_row(project_id, schedule_id)
                if row.status == "deleted":
                    raise ValueError("Schedule was deleted")
                if row.target_type != "project" or row.status == "invalid":
                    raise ScheduleValidationError("This scheduled task does not support immediate execution")
                if ScheduleRun.select().where(
                    (ScheduleRun.schedule == row)
                    & ScheduleRun.status.in_(("queued", "running"))
                ).exists():
                    raise ScheduleValidationError("An execution is already in progress. Please wait for it to complete and then retry.")
                current = utc_now()
                run = ScheduleRun.create(
                    id=new_id(project_id), schedule=row, scheduled_for=current,
                    status="queued", created_at=current,
                )
                return self._run_to_dict(run)

        run = await self._run_db(project_id, claim)
        self._spawn(
            self._execute_run(project_id, run["id"], manual=True),
            name=f"schedule-run:{run['id']}",
        )
        return run

    async def tick(self, now: datetime | None = None, *, startup: bool = False) -> None:
        """Claim due occurrences across every registered project."""
        current = now or utc_now()
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        for project in list(self._projects.iter_projects()):
            def claim_due():
                due_ids: list[str] = []
                queued_schedule_ids: set[str] = set()
                self._reconcile_running_rows(startup=startup)
                from services.task_schedule_runtime import reconcile_task_schedules
                reconcile_task_schedules(startup=startup, current=current)
                from services.session_schedule_runtime import reconcile_session_schedules
                reconcile_session_schedules(startup=startup, current=current)
                active_rows = list(Schedule.select().where(Schedule.status == "active"))
                for row in active_rows:
                    if row.next_run_at is None or row.next_run_at > current:
                        continue
                    if startup:
                        next_run = self._next_after(row, current)
                        if next_run is None:
                            row.status = "completed"
                            row.invalid_reason = "expired"
                        row.next_run_at = next_run
                        row.updated_at = current
                        row.save()
                        continue
                    scheduled_for = row.next_run_at
                    prior_active = ScheduleRun.select().where(
                        (ScheduleRun.schedule == row)
                        & (ScheduleRun.status.in_(("queued", "running")))
                    ).exists()
                    run_id = new_id(project.id)
                    try:
                        run = ScheduleRun.create(
                            id=run_id,
                            schedule=row,
                            scheduled_for=scheduled_for,
                            status="queued",
                            created_at=current,
                            instruction=row.instruction,
                        )
                    except Exception as exc:
                        # A unique occurrence already exists; another tick claimed it.
                        if "UNIQUE" in str(exc).upper():
                            continue
                        raise
                    row.last_run_at = scheduled_for
                    row.next_run_at = self._next_after(row, current)
                    if row.next_run_at is None:
                        row.status = "completed"
                    row.updated_at = current
                    row.save()
                    if prior_active and row.overlap_policy == "skip":
                        run.status = "skipped"
                        run.reason = "previous run is still active"
                        run.ended_at = current
                        run.save()
                    elif prior_active and row.overlap_policy == "queue":
                        queued_schedule_ids.add(row.id)
                    else:
                        due_ids.append(run_id)
                queued_schedule_ids.update(
                    item.schedule_id
                    for item in ScheduleRun.select(ScheduleRun.schedule).where(
                        ScheduleRun.status == "queued"
                    )
                )
                return due_ids, queued_schedule_ids

            due_ids, queued_schedule_ids = await self._run_db(
                project.id, claim_due
            )
            for run_id in due_ids:
                self._spawn(
                    self._execute_run(project.id, run_id),
                    name=f"schedule-run:{run_id}",
                )
            for schedule_id in queued_schedule_ids:
                await self._drain_queue(project.id, schedule_id)
            if startup:
                from services.task_schedule_runtime import restore_task_watchers
                await restore_task_watchers(self, project.id)
            from services.schedule_notifications import flush_notifications
            await flush_notifications(self, project.id, startup=startup)
            await self._tick_scheduled_tasks(project.id, current, startup=startup)

    async def _tick_scheduled_tasks(
        self, project_id: str, current: datetime, *, startup: bool,
    ) -> None:
        """Start one-shot task timers, or mark missed timers during recovery."""
        def claim_tasks():
            rows = list(Task.select().where(
                Task.scheduled_start_at.is_null(False),
                Task.scheduled_start_at <= current,
                Task.scheduled_start_state.in_(("pending", "dispatching")),
            ))
            if startup:
                for task in rows:
                    task.scheduled_start_state = "missed"
                    task.scheduled_start_error = "应用未运行，错过了定时启动时间"
                    task.updated_at = current
                    task.save()
                missed = [(task.id, task.scheduled_start_at) for task in rows]
            else:
                missed = []
                for task in rows:
                    task.scheduled_start_state = "dispatching"
                    task.updated_at = current
                    task.save()
            return missed, [task.id for task in rows] if not startup else []

        missed, dispatch_ids = await self._run_db(project_id, claim_tasks)
        for task_id in dispatch_ids:
            self._spawn(
                self._execute_scheduled_task(project_id, task_id),
                name=f"scheduled-task:{task_id}",
            )
        for task_id, scheduled_at in missed:
            await self._publish_scheduled_event(
                project_id, task_id, "missed", scheduled_at, "应用未运行，错过了定时启动时间"
            )

    async def _execute_scheduled_task(self, project_id: str, task_id: str) -> None:
        def load_scheduled_at():
            task = Task.get_or_none(Task.id == task_id)
            return task.scheduled_start_at if task else None

        scheduled_at = await self._run_db(project_id, load_scheduled_at)
        if scheduled_at is None:
            return
        try:
            await self._runtime.start(
                project_id, task_id, "", source="scheduled_start"
            )
        except asyncio.CancelledError:
            # A user stop cancels the workflow coroutine. The one-shot timer
            # must be consumed as well, otherwise the next polling tick sees
            # the stale dispatching row and starts the same task again.
            await self._run_db(
                project_id, lambda: self._tasks.clear_scheduled_start(task_id)
            )
            await self._publish_scheduled_event(project_id, task_id, None, scheduled_at, None)
            return
        except Exception as exc:
            await self._run_db(
                project_id,
                lambda: self._tasks.mark_scheduled_start(task_id, "failed", str(exc)),
            )
            await self._publish_scheduled_event(project_id, task_id, "failed", scheduled_at, str(exc))
            return
        await self._run_db(
            project_id, lambda: self._tasks.clear_scheduled_start(task_id)
        )
        await self._publish_scheduled_event(project_id, task_id, None, scheduled_at, None)

    async def _publish_scheduled_event(
        self, project_id: str, task_id: str, state: str | None, scheduled_at,
        error: str | None,
    ) -> None:
        event_bus = getattr(self._tasks, "_event_bus", None)
        if event_bus is None:
            return
        await event_bus.publish({
            "type": "CUSTOM",
            "project_id": project_id,
            "name": "workstep.scheduled_start",
            "value": {
                "task_id": task_id,
                "scheduled_start_at": scheduled_at.isoformat() if scheduled_at else None,
                "scheduled_start_state": state,
                "scheduled_start_error": error,
            },
            "task_id": task_id,
        })

    def _reconcile_running_rows(self, *, startup=False) -> None:
        for run in ScheduleRun.select().where(ScheduleRun.status == "running"):
            if run.coordinator_turn_id:
                continue
            if not run.task_id:
                if startup and run.schedule.target_type == "project":
                    run.status = "failed"
                    run.reason = "服务重启中断任务生成，尚未创建任务"
                    run.ended_at = utc_now()
                    run.save()
                continue
            if run.created_tasks_json and not startup:
                continue
            run.status = "failed" if run.created_tasks_json else "created"
            run.reason = "服务重启中断批量创建，请检查已创建任务" if run.created_tasks_json else None
            run.ended_at = run.ended_at or utc_now()
            run.save()

    async def _drain_queue(self, project_id: str, schedule_id: str) -> None:
        if self._closing:
            return

        def next_queued_run():
            running = ScheduleRun.select().where(
                (ScheduleRun.schedule == schedule_id)
                & (ScheduleRun.status == "running")
            ).exists()
            if running:
                return None
            queued = (
                ScheduleRun.select()
                .where(
                    (ScheduleRun.schedule == schedule_id)
                    & (ScheduleRun.status == "queued")
                )
                .order_by(ScheduleRun.scheduled_for)
                .first()
            )
            if queued is None:
                return None
            return queued.id

        run_id = await self._run_db(project_id, next_queued_run)
        if run_id is None:
            return
        if any(task.get_name() == f"schedule-run:{run_id}" for task in self._workers):
            return
        self._spawn(
            self._execute_run(project_id, run_id),
            name=f"schedule-run:{run_id}",
        )

    async def _execute_run(self, project_id: str, run_id: str, *, manual: bool = False) -> None:
        schedule_id = ""
        try:
            def start_run():
                with db_proxy.atomic("IMMEDIATE"):
                    run = ScheduleRun.get_by_id(run_id)
                    if run.status != "queued":
                        return None
                    schedule = Schedule.get_by_id(run.schedule_id)
                    if schedule.status in {"deleted", "invalid"} or (schedule.status == "paused" and not manual):
                        run.status, run.reason, run.ended_at = "stopped", "规则已关闭", utc_now()
                        run.save()
                        return None
                    template = json.loads(schedule.task_template_json)
                    run.notification_json = schedule.notification_json
                    run.status = "running"
                    run.started_at = utc_now()
                    run.save()
                    return (
                        schedule.id,
                        template,
                        schedule.workflow_id,
                        schedule.execution_mode,
                        schedule.target_type,
                    )

            prepared = await self._run_db(project_id, start_run)
            if prepared is None:
                return
            schedule_id, template, workflow_id, execution_mode, target_type = prepared
            if target_type == "session":
                from services.session_schedule_runtime import execute_session_schedule
                await execute_session_schedule(self, project_id, run_id)
                return
            if target_type == "task":
                from services.task_schedule_runtime import execute_task_schedule
                await execute_task_schedule(self, project_id, run_id)
                return
            from services.task_creation import create_project_task
            if self._template_mode(template) == AGENT_MODE:
                result = await self._run_agent_attempts(
                    project_id, template, execution_mode, run_id=run_id
                )
            else:
                result = await create_project_task(
                    project_manager=self._projects,
                    task_service=self._tasks,
                    workflow_runtime=self._runtime,
                    project_id=project_id,
                    title=str(template["title"]),
                    description=template.get("description"),
                    engine=self._resolve_engine(template),
                    workflow_id=workflow_id,
                    start_step_key=template.get("start_step_key"),
                    review_overrides=template.get("review_overrides"),
                    execution_mode=execution_mode,
                    source="schedule",
                    creator_fields=self._template_creator_fields(template),
                    creator_source=(template.get("_creator") or {}).get("source"),
                )
            await self._attach_task_result(project_id, run_id, result)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            def fail_run():
                nonlocal schedule_id
                run = ScheduleRun.get_or_none(ScheduleRun.id == run_id)
                if run is not None:
                    schedule_id = schedule_id or run.schedule_id
                    run.status = "failed"
                    run.reason = str(exc)
                    run.ended_at = utc_now()
                    run.save()
                schedule = Schedule.get_or_none(Schedule.id == schedule_id)
                if schedule is not None and "Workflow not found" in str(exc):
                    schedule.status = "invalid"
                    schedule.invalid_reason = str(exc)
                    schedule.next_run_at = None
                    schedule.updated_at = utc_now()
                    schedule.save()

            await self._run_db(project_id, fail_run)
        finally:
            if schedule_id:
                await self._drain_queue(project_id, schedule_id)

    @staticmethod
    def _resolve_engine(template: dict) -> str:
        return str(
            template.get("engine")
            or config_store.get_execution_default_engine()
            or DEFAULT_EXECUTION_ENGINE
        )

    async def _run_agent_attempts(
        self,
        project_id: str,
        template: dict,
        execution_mode: str,
        *,
        run_id: str | None = None,
    ) -> list:
        """Run the task agent (with retries), then create the task from its result."""
        from services.task_creation import TaskCreationResult, create_project_task, _require_scheduled_creation

        if self._task_agent is None:
            raise RuntimeError("Task agent is not initialized")
        await _require_scheduled_creation(
            project_id, self._template_creator_fields(template),
            (template.get("_creator") or {}).get("source"),
        )
        instruction = str(template.get("instruction") or "").strip()
        if not instruction:
            raise ScheduleValidationError(
                "task_template.instruction is required in agent mode"
            )
        candidates = list(template.get("candidate_workflow_ids") or [])
        try:
            retry_count = int(
                template.get("retry_count", DEFAULT_AGENT_RETRY_COUNT)
            )
        except (TypeError, ValueError):
            retry_count = DEFAULT_AGENT_RETRY_COUNT
        retry_count = max(0, retry_count)
        last_error: str | None = None
        for attempt in range(retry_count + 1):
            try:
                result = await self._task_agent.run_schedule(
                    project_id,
                    instruction=instruction,
                    title=template.get("title"),
                    description=template.get("description"),
                    candidate_workflow_ids=candidates,
                    retry_feedback=last_error,
                    timeout=SCHEDULE_AGENT_TIMEOUT_SECONDS,
                )
                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_error = f"attempt {attempt + 1}: {exc}"
        else:
            raise RuntimeError(
                "Scheduled task agent failed after "
                f"{retry_count + 1} attempts: {last_error}"
            )
        from schemas.task import ScheduledTaskDraft

        raw_drafts = result if isinstance(result, list) else [result]
        if run_id is not None:
            await self._run_db(project_id, lambda: self._store_generated_tasks(run_id, raw_drafts))
        if not raw_drafts:
            return []
        # Validate the complete batch before the first write, including when the
        # task-agent adapter supplies a legacy single result.
        drafts = [ScheduledTaskDraft.model_validate(item) for item in raw_drafts]
        def validate_workflows():
            from services.workflow_definition import WorkflowDefinition

            workflows = {
                wf["id"]: wf for wf in self._projects.get_project_by_id(project_id).workflows
                if not wf.get("deleted") and (not candidates or wf["id"] in candidates)
            }
            for draft in drafts:
                workflow = workflows.get(draft.workflow_id)
                if workflow is None:
                    raise ScheduleValidationError("Scheduled task agent chose a workflow outside the candidates")
                definition = WorkflowDefinition.load(workflow["steps"]).compile()
                if draft.start_step_key is not None and draft.start_step_key not in {
                    step["key"] for step in definition.steps
                }:
                    raise ScheduleValidationError("Scheduled task agent returned an invalid start step")

        await self._run_db(project_id, validate_workflows)
        results = []
        for draft in drafts:
            mode = execution_mode
            if draft.auto_start is not None:
                mode = "immediate" if draft.auto_start else "manual"
            if draft.scheduled_start_at is not None:
                mode = "manual"
            created = await create_project_task(
                project_manager=self._projects,
                task_service=self._tasks,
                workflow_runtime=self._runtime,
                project_id=project_id,
                title=draft.title,
                description=draft.description,
                cwd=draft.cwd,
                engine=draft.engine or await asyncio.to_thread(self._resolve_engine, template),
                workflow_id=draft.workflow_id,
                start_step_key=draft.start_step_key,
                review_overrides=draft.review_overrides,
                execution_mode=mode,
                scheduled_start_at=draft.scheduled_start_at,
                source="schedule",
                creator_fields=self._template_creator_fields(template),
                creator_source=(template.get("_creator") or {}).get("source"),
                on_persisted=(lambda task: self._store_task_results(
                    run_id, [*results, TaskCreationResult(task, None)],
                )) if run_id is not None else None,
            )
            results.append(created)
            if run_id is not None:
                # Keep successful items visible if a later task fails. Creation
                # failures are not retried as AI generation attempts.
                await self._record_task_results(project_id, run_id, results)
        return results

    @staticmethod
    def _store_generated_tasks(run_id, drafts):
        """Retain generated drafts even when later validation or task creation fails."""
        ScheduleRun.update(generated_tasks_json=json.dumps(
            drafts, ensure_ascii=False,
        )).where(ScheduleRun.id == run_id).execute()

    @staticmethod
    def _store_task_results(run_id, results, *, complete=False):
        """Persist a batch projection inside the caller's database work unit."""
        run = ScheduleRun.get_by_id(run_id)
        run.created_tasks_json = json.dumps([
            {"id": result.task["id"], "title": result.task.get("title", result.task["id"]),
             "workflow_id": result.task.get("workflow_id"),
             "scheduled_start_at": result.task.get("scheduled_start_at"),
             "workflow_run_id": result.run_handle.id if result.run_handle else None}
            for result in results
        ], ensure_ascii=False, default=str)
        run.task_id = results[0].task["id"] if results else None
        run.workflow_run_id = results[0].run_handle.id if results and results[0].run_handle else None
        if complete:
            run.status = "created" if results else "skipped"
            run.reason = None if results else "本次未生成任务"
            run.ended_at = utc_now()
        run.save()

    async def _record_task_results(self, project_id, run_id, results, *, complete=False):
        await self._run_db(project_id, lambda: self._store_task_results(
            run_id, results, complete=complete,
        ))

    async def _attach_task_result(self, project_id: str, run_id: str, result) -> None:
        results = result if isinstance(result, list) else [result]
        await self._record_task_results(project_id, run_id, results, complete=True)
        await self._notify_run(project_id, run_id)

    async def _notify_run(self, project_id, run_id, *, retry=False):
        from services.schedule_notifications import deliver_notification
        await deliver_notification(self, project_id, run_id, retry=retry)

    def _get_row(self, project_id: str, schedule_id: str) -> Schedule:
        with self._projects.activate_project_by_id(project_id):
            row = Schedule.get_or_none(Schedule.id == schedule_id)
            if row is None:
                raise ValueError(f"Schedule not found: {schedule_id}")
            return row

    def pause(self, project_id: str, schedule_id: str) -> dict:
        with self._projects.activate_project_by_id(project_id):
            with db_proxy.atomic("IMMEDIATE"):
                row = Schedule.get_or_none(Schedule.id == schedule_id)
                if row is None:
                    raise ValueError(f"Schedule not found: {schedule_id}")
                if row.status == "deleted":
                    raise ValueError("Schedule was deleted")
                row.status = "paused"
                row.next_run_at = None
                row.updated_at = utc_now()
                row.save()
                self._record_schedule_audit(project_id, row, "schedule.pause")
                return self._to_dict(row)

    def resume(self, project_id: str, schedule_id: str) -> dict:
        with self._projects.activate_project_by_id(project_id) as project:
            row = Schedule.get_or_none(Schedule.id == schedule_id)
            if row is None:
                raise ValueError(f"Schedule not found: {schedule_id}")
            template = json.loads(row.task_template_json)
            if row.status == "deleted":
                raise ValueError("Schedule was deleted")
            self._validate_target(row.target_type, row.target_task_id, row.instruction, row.stop_condition, row.overlap_policy, row.target_session_id, project_id)
            if row.target_type == "project" and self._template_mode(template) != AGENT_MODE:
                self._workflow(project, row.workflow_id)
            rule = json.loads(row.rule_json)
            if rule.get("kind") == "minutes":
                rule["anchor_at"] = utc_now().isoformat()
            preview = preview_rule(rule)
            next_run = _as_utc(preview["next_runs"][0] if preview["next_runs"] else None)
            if next_run is None:
                row.status = "completed"
                row.invalid_reason = "expired"
                row.next_run_at = None
            else:
                row.status = "active"
                row.invalid_reason = None
                row.next_run_at = next_run
            row.rule_json = json.dumps(rule, ensure_ascii=False)
            with db_proxy.atomic("IMMEDIATE"):
                row.updated_at = utc_now()
                row.save()
                self._record_schedule_audit(project_id, row, "schedule.resume")
                return self._to_dict(row)

    @staticmethod
    def _record_schedule_audit(project_id: str, row: Schedule, action: str) -> None:
        from services.project_audit import record_project_audit
        from services.remote_access import get_effective_actor

        actor = get_effective_actor()
        record_project_audit(
            project_id=project_id,
            action=action,
            result="succeeded",
            mode="managed" if actor is not None and actor.source == "managed" else "local",
            metadata={"schedule_id": row.id, "status": row.status},
        )
