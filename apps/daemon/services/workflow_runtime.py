"""Production entry point for executing a saved workflow."""

import asyncio
import functools
import json
import logging
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path

from models import (
    Message,
    ReviewRun,
    StepRun,
    Task,
    TaskStep,
    WorkflowRun,
)
from models.base import db_proxy
from models.fields import utc_now
from services.task_runner import TaskRunner
from services.task_dispatch import TaskDispatchService
from services.review_decision import persist_review_decision
from services.failed_step_completion import persist_failed_step_completion
from services.orphan_step_stop import persist_orphan_stop
from services.pending_message_inserts import (
    oldest_task_pending_batch, pending_insert_actor,
)
from services.remote_access import replayed_actor_context
from services.step_message_restart import (
    inspect_failed_message_retry,
    persist_step_followup,
)
from services.workflow_restart import create_restart_run, inspect_restart_run
from services.workflow_start import (
    PreparedWorkflowRun,
    prepare_start_from_step_without_parent,
    prepare_start_in_project,
)
from services.workflow_lease import WorkflowLeaseManager
from services.step_execution_config import (
    ACTIVE_STEP_CONFIG_STATUSES as _ACTIVE_STEP_CONFIG_STATUSES,
    StepExecutionConfigService,
)
from services.workflow_recovery import (
    heal_task_cwd,
    prepare_project_recovery,
)
from services.pipeline import DAGScheduler, Step
from services.artifact_routing import (
    normalize_routing_state,
)
from engines.core.agui import AGUIContext, to_agui_events
from streaming.bus import EventBus

logger = logging.getLogger(__name__)

_VALID_TASK_SOURCES = {"manual", "schedule", "scheduled_start"}

@dataclass(frozen=True, slots=True)
class WorkflowRunHandle:
    """Stable identity plus completion capability for one background run."""

    id: str
    _completion: asyncio.Task[str] = field(repr=False, compare=False)


class WorkflowRuntime:
    """Run project workflows behind one small interface."""

    def __init__(self, event_bus: EventBus, project_manager, *, remote_client=None):
        self._event_bus = event_bus
        self._project_manager = project_manager
        self._runners: dict[str, TaskRunner] = {}
        self._active_tasks: set[asyncio.Task[str]] = set()
        self._review_resumes: dict[str, WorkflowRunHandle] = {}
        self._operation_locks: dict[str, asyncio.Lock] = {}
        self._step_resume_locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._starting_tasks: set[asyncio.Task] = set()
        self._step_config = StepExecutionConfigService(
            self._run_db, self._current_workflow_steps, self._operation_locks
        )
        self._graceful_shutdown = False
        self._leases = WorkflowLeaseManager(
            self._run_db,
            self.reconcile_orphaned_workflows,
            self._recover_project_runs,
        )
        self._dispatch_service = TaskDispatchService(
            project_manager, event_bus, self, remote_client=remote_client
        )

    def project_has_active_runs(self, project_id: str) -> bool:
        return any(
            runner._source_project_id == project_id
            or getattr(getattr(runner, "_database_executor", None), "project_id", None)
            == project_id
            for runner in self._runners.values()
        )

    async def run(
        self,
        project_id: str,
        task_id: str,
        user_input: str = "",
    ) -> str:
        """Execute and wait for the project's saved workflow."""
        handle = await self.start(project_id, task_id, user_input)
        return await self.wait(handle)

    async def start(
        self,
        project_id: str,
        task_id: str,
        user_input: str = "",
        source: str = "manual",
    ) -> WorkflowRunHandle:
        """Start a saved workflow and return its stable background handle.

        ``source`` marks the dispatch origin (manual / schedule /
        scheduled_start) so the concurrency gate can exempt scheduled tasks
        when the effective project config enables it. When the task channel
        is full the task transitions to ``queued`` and waits for a slot.
        """
        from services.concurrency import (
            ALREADY_ACTIVE,
            QUEUED,
            concurrency_gate,
        )

        if source not in _VALID_TASK_SOURCES:
            raise ValueError(f"Invalid task source: {source}")
        if source == "manual":
            from services.remote_access import require_user_actor

            await asyncio.to_thread(require_user_actor)
        acquired = await concurrency_gate.acquire_task(project_id, task_id, source)
        if acquired == ALREADY_ACTIVE:
            raise RuntimeError(f"Task is already queued or running: {task_id}")
        permit = concurrency_gate.task_permit(project_id, task_id)
        caller = asyncio.current_task()
        self._starting_tasks.add(caller)
        try:
            if self._graceful_shutdown:
                raise RuntimeError('Workflow runtime is shutting down')
            if acquired == QUEUED:
                await self._mark_task_status(
                    project_id, task_id, "queued",
                    queue_source=source, queued_input=user_input,
                    queue_request_id=permit.id,
                )
            await concurrency_gate.wait_task_slot(project_id, task_id, permit=permit)
            return await self._start_after_slot(
                project_id, task_id, user_input, source=source, task_permit=permit,
            )
        except BaseException:
            if not permit.claimed:
                await concurrency_gate.release_task(project_id, task_id, permit=permit)
                if acquired == QUEUED and not self._graceful_shutdown:
                    await self._restore_unclaimed_queue(project_id, task_id, permit.id)
            raise
        finally:
            self._starting_tasks.discard(caller)

    async def _restore_unclaimed_queue(self, project_id, task_id, request_id):
        # An accepted cancellation owns the queue identity until its audit is
        # persisted; waiter cleanup must not clear it while that write awaits I/O.
        lock = self._operation_locks.setdefault(task_id, asyncio.Lock())
        async with lock:
            await self._mark_task_status(
                project_id, task_id, 'ready', expected_queue_request_id=request_id,
            )

    async def _start_after_slot(
        self,
        project_id: str,
        task_id: str,
        user_input: str = "",
        *,
        source: str = "manual",
        task_permit=None,
    ) -> WorkflowRunHandle:
        """Launch a workflow when the caller already holds a concurrency slot."""
        lock = self._operation_locks.setdefault(task_id, asyncio.Lock())
        async with lock:
            if self._graceful_shutdown:
                raise RuntimeError('Workflow runtime is shutting down')
            if task_permit is not None:
                from services.concurrency import concurrency_gate

                await concurrency_gate.wait_task_slot(project_id, task_id, permit=task_permit)
            if task_id in self._runners:
                raise RuntimeError(f"Task is already running: {task_id}")
            def persist_start(project):
                with db_proxy.atomic("IMMEDIATE"):
                    return prepare_start_in_project(
                        project,
                        task_id,
                        user_input,
                        instance_id=self._leases.instance_id,
                        current_workflow_steps=self._current_workflow_steps,
                        source=source,
                    )

            prepared = await self._run_db(project_id, persist_start)
            handle = self._launch_prepared_run(prepared, prepared.user_input, task_permit=task_permit)
            normalized_input = prepared.user_input.strip()
            if normalized_input and prepared.user_message is not None:
                await self._publish_user_message(
                    project_id,
                    task_id,
                    prepared.user_message,
                    "message_started",
                    {"content": normalized_input, "status": "completed"},
                )
            return handle

    async def _mark_task_status(
        self,
        project_id: str,
        task_id: str,
        status: str,
        *,
        queue_source: str = "manual",
        queued_input: str = "",
        audit_action: str | None = None,
        queue_request_id: str | None = None,
        queued_run_id: str | None = None,
        expected_queue_request_id: str | None = None,
    ) -> None:
        """Persist a task status change and broadcast it as a status event."""
        from engines.core.agui import AGUIContext, to_agui_events
        from services.remote_project import current_actor_event_fields

        def persist():
            task = Task.get_or_none(Task.id == task_id)
            if task is None:
                return False
            if expected_queue_request_id is not None:
                queued = json.loads(task.queued_run_json or '{}')
                if task.status != 'queued' or queued.get('request_id') != expected_queue_request_id:
                    return False
            task.status = status
            task.status_reason = 'concurrency_limit' if status == 'queued' else None
            if status == "queued":
                from services.messages import current_actor_message_fields

                actor_fields = (
                    current_actor_message_fields()
                    if queue_source == "manual" else {}
                )
                task.queued_run_json = json.dumps({
                    "source": queue_source,
                    "input": queued_input,
                    "actor": actor_fields,
                    "request_id": queue_request_id,
                    "run_id": queued_run_id,
                }, ensure_ascii=False)
            elif status == "ready":
                task.queued_run_json = None
            task.updated_at = utc_now()
            task.save()
            if status == "queued":
                from services.project_audit import record_project_audit
                from services.remote_access import get_effective_actor

                actor = get_effective_actor()
                scheduled = queue_source in {"schedule", "scheduled_start"}
                record_project_audit(
                    project_id=project_id, task_id=task_id,
                    action="task.queue", result="succeeded",
                    mode="managed" if actor is not None and actor.source == "managed" else "local",
                    actor_type="scheduler" if scheduled else None,
                    initiated_by_user_id=task.creator_id if scheduled else None,
                    initiated_by_username=(
                        task.creator_username or task.creator_name if scheduled else None
                    ),
                    metadata={"source": queue_source},
                )
            elif audit_action is not None:
                from services.project_audit import record_project_audit
                from services.remote_access import get_effective_actor

                actor = get_effective_actor()
                record_project_audit(
                    project_id=project_id, task_id=task_id,
                    action=audit_action, result="succeeded",
                    mode="managed" if actor is not None and actor.source == "managed" else "local",
                    metadata={"status": status},
                )
            return True

        def persist_atomically(_project):
            with db_proxy.atomic("IMMEDIATE"):
                return persist()

        if not await self._run_db(project_id, persist_atomically):
            return
        from services.concurrency import concurrency_gate

        payload = {
            "project_id": project_id,
            "task_id": task_id,
            "step_key": "",
            "type": "status",
            "data": {
                "status": status,
                "status_reason": 'concurrency_limit' if status == 'queued' else None,
                "pending_confirmations": [],
                "task_id": task_id,
                "queue_position": concurrency_gate.task_queue_position(project_id, task_id),
            },
            **current_actor_event_fields(),
        }
        ctx = AGUIContext.from_event(payload)
        for agui_event in to_agui_events(payload, ctx):
            await self._event_bus.publish(agui_event)

    async def cancel_queued(
        self, project_id: str, task_id: str, *, action: str = "task.cancel",
    ) -> bool:
        """Cancel a queued (waiting for a slot) task and return it to ready."""
        from services.concurrency import concurrency_gate

        lock = self._operation_locks.setdefault(task_id, asyncio.Lock())
        async with lock:
            permit = concurrency_gate.task_permit(project_id, task_id)
            if permit is None or permit.future.done():
                return False
            runner = self._runners.get(task_id)
            if runner is not None:
                await runner.cancel_task(task_id, action=action)
            if not concurrency_gate.cancel_queued_task(project_id, task_id):
                return False
            if runner is None:
                await self._mark_task_status(
                    project_id, task_id, "ready", audit_action=action,
                    expected_queue_request_id=permit.id,
                )
            return True

    async def _run_db(self, project_id: str, operation):
        """Use the production DB executor while retaining lightweight adapters."""
        run_db = getattr(self._project_manager, "run_db", None)
        if run_db is not None:
            return await run_db(project_id, operation)

        def execute():
            with self._project_manager.activate_project_by_id(project_id) as project:
                return operation(project)

        return await asyncio.to_thread(execute)

    def _start_in_project(
        self,
        project,
        task_id: str,
        user_input: str,
    ) -> WorkflowRunHandle:
        """Create persistent run state while its project context is active."""
        if task_id in self._runners:
            raise RuntimeError(f"Task is already running: {task_id}")
        prepared = prepare_start_in_project(
            project, task_id, user_input,
            instance_id=self._leases.instance_id,
            current_workflow_steps=self._current_workflow_steps,
        )
        return self._launch_prepared_run(prepared, prepared.user_input)

    def _launch_prepared_run(
        self,
        prepared: PreparedWorkflowRun,
        user_input: str,
        step_followups: dict[str, str] | None = None,
        input_rounds_by_step: dict[str, dict[str, int]] | None = None,
        execution_scope: set[str] | None = None,
        entry_step_key: str | None = None,
        step_trigger_names: dict[str, str] | None = None,
        retry_message_ids: dict[str, str] | None = None,
        task_permit=None,
    ) -> WorkflowRunHandle:
        """Attach prepared persistent state to event-loop-owned runtime state."""
        task = prepared.task
        workflow_run = prepared.workflow_run
        resolved_scope = (
            execution_scope
            if execution_scope is not None
            else (
                set(prepared.execution_scope)
                if prepared.execution_scope is not None else None
            )
        )
        resolved_entry = entry_step_key or prepared.entry_step_key
        runner = TaskRunner(
            self._event_bus,
            project_manager=self._project_manager,
            dispatch_service=self._dispatch_service,
            source_project_id=prepared.project_id,
            database_executor=prepared.database_executor,
            step_followups=step_followups,
            step_trigger_names=step_trigger_names,
            retry_message_ids=retry_message_ids,
            input_rounds_by_step=input_rounds_by_step,
            execution_scope=resolved_scope,
            entry_step_key=resolved_entry,
            initial_user_input_step_key=(
                prepared.user_message.step_key
                if prepared.user_message is not None
                else None
            ),
        )
        self._runners[task.id] = runner
        runner._task_permit = task_permit
        if task_permit is not None:
            task_permit.claimed = True
        self._leases.register(workflow_run.id, prepared.project_id)

        completion = asyncio.create_task(
            self._execute(
                project_id=prepared.project_id,
                task=task,
                runner=runner,
                workflow_run=workflow_run,
                steps_config=prepared.steps_config,
                artifacts_dir=prepared.artifacts_dir,
                user_input=user_input,
                execution_scope=resolved_scope,
            ),
            name=f"workflow-run:{workflow_run.id}",
        )
        self._active_tasks.add(completion)
        runner._completion = completion
        completion.add_done_callback(
            functools.partial(
                self._consume_completion,
                task_id=task.id,
                runner=runner,
                workflow_run=workflow_run,
            )
        )
        return WorkflowRunHandle(workflow_run.id, completion)

    async def wait(self, handle: WorkflowRunHandle) -> str:
        """Wait for a handle returned by start and return its run id."""
        return await handle._completion

    async def _publish_user_message(
        self,
        project_id: str,
        task_id: str,
        message: Message,
        event_type: str,
        data: dict,
    ) -> None:
        """Translate a persisted user message into AG-UI live events."""
        from services.coordinator_source import message_actor

        data = {**data, "role": "user"}
        payload = {
            "project_id": project_id,
            "task_id": task_id,
            "channel": message.channel,
            "message_id": message.id,
            "step_key": message.step_key,
            "type": event_type,
            "data": data,
            "created_at": (
                message.created_at.isoformat()
                if message.created_at is not None
                else utc_now().isoformat()
            ),
            "actor": message_actor(message),
        }
        ctx = AGUIContext.from_event(payload)
        for agui_event in to_agui_events(payload, ctx):
            await self._event_bus.publish(agui_event)

    async def send_step_message(
        self,
        project_id: str,
        task_id: str,
        step_key: str,
        content: str,
        as_guidance: bool = False,
        coordinator_turn_id: str | None = None,
    ) -> dict:
        """Inject a user message into a running step or automatic review."""
        runner = self._runners.get(task_id)
        if runner is None:
            raise ValueError("No steps are currently executing")
        return await runner.send_live_message(
            task_id,
            step_key,
            content,
            as_guidance=as_guidance,
            **({"coordinator_turn_id": coordinator_turn_id} if coordinator_turn_id else {}),
        )

    async def cancel_message(self, project_id: str, task_id: str, message_id: str) -> bool:
        """Stop the engine of this live message, never a later stage attempt."""
        runner = self._runners.get(task_id)
        if runner is None:
            return False
        engines = dict(runner._live._running_engines)
        def read(_project):
            message = Message.get_or_none((Message.id == message_id) & (Message.task == task_id))
            if message is None or message.role != 'assistant' or message.channel not in {'execution','review'} or message.run_status != 'running':
                return None
            return message.step_key
        step_key = await self._run_db(project_id, read)
        if step_key is None or self._runners.get(task_id) is not runner:
            return False
        key = f'{task_id}:{step_key}'
        engine = engines.get(key)
        if engine is None or runner._live._running_engines.get(key) is not engine:
            return False
        return await runner.cancel_step(task_id, step_key)

    async def cancel_step(
        self,
        project_id: str,
        task_id: str,
        step_key: str,
    ) -> bool:
        """Stop a running step engine."""
        runner = self._runners.get(task_id)
        if runner is not None:
            return await runner.cancel_step(task_id, step_key)

        # The persisted state can outlive its runner when final status writes
        # fail (for example, a transient SQLite failure). Let the user stop
        # that orphaned attempt so it can be restarted through the normal @
        # flow, while refusing to take over a fresh lease owned by a peer.
        lock = self._operation_locks.setdefault(task_id, asyncio.Lock())
        async with lock:
            runner = self._runners.get(task_id)
            if runner is not None:
                return await runner.cancel_step(task_id, step_key)

            now = utc_now()
            def persist_stop(_project):
                with db_proxy.atomic("IMMEDIATE"):
                    result = persist_orphan_stop(
                        task_id, step_key, now, self._leases.instance_id,
                    )
                    if not result[2]:
                        from services.project_audit import record_project_audit
                        from services.remote_access import get_effective_actor

                        actor = get_effective_actor()
                        record_project_audit(
                            project_id=project_id, task_id=task_id,
                            action="step.cancel", result="succeeded",
                            mode="managed" if actor is not None and actor.source == "managed" else "local",
                            metadata={"step_key": step_key, "status": "stopped"},
                        )
                    return result

            run_id, message_id, already_stopped = await self._run_db(
                project_id, persist_stop,
            )
            if run_id:
                self._leases.release(run_id)

            from services.concurrency import concurrency_gate

            await concurrency_gate.release_task(project_id, task_id)
            if already_stopped:
                return True

            status_event = {
                "project_id": project_id,
                "task_id": task_id,
                "step_key": step_key,
                "type": "status",
                "data": {
                    "status": "cancelled",
                    "task_id": task_id,
                    "step_key": step_key,
                },
            }
            status_ctx = AGUIContext.from_event(status_event)
            for agui_event in to_agui_events(status_event, status_ctx):
                await self._event_bus.publish(agui_event)
            if message_id:
                message_event = {
                    "project_id": project_id,
                    "task_id": task_id,
                    "step_key": step_key,
                    "channel": "execution",
                    "message_id": message_id,
                    "type": "message_completed",
                    "data": {"status": "cancelled"},
                }
                message_ctx = AGUIContext.from_event(message_event)
                for agui_event in to_agui_events(message_event, message_ctx):
                    await self._event_bus.publish(agui_event)
            return True

    async def handoff_step(self, project_id: str, task_id: str, step_key: str) -> dict:
        from services.remote_access import require_user_actor
        from services.step_execution_config import prepare_current_step_handoff

        await asyncio.to_thread(require_user_actor)
        lock = self._operation_locks.setdefault(task_id, asyncio.Lock())
        async with lock:
            return await self._run_db(project_id, lambda project: prepare_current_step_handoff(
                project, task_id, step_key, self._current_workflow_steps, authorize=True,
            ))

    async def resume_step_with_message(
        self, project_id: str, task_id: str, step_key: str, content: str,
        *, handoff: str | None = None, request_id: str | None = None, **kwargs,
    ) -> dict:
        """Serialize submissions and durably deduplicate keyed CLI retries."""
        from uuid import uuid5, NAMESPACE_URL
        from services.remote_access import require_user_actor

        if handoff not in {None, "smart"}:
            raise ValueError("Unsupported handover method")
        if handoff and (not request_id or kwargs.get("reset_session")):
            raise ValueError("Smart handoff requires request_id and cannot reset the session")
        if request_id is not None and (not request_id.strip() or len(request_id) > 128):
            raise ValueError("Invalid request_id")
        if not kwargs.get("replay_pending"):
            await asyncio.to_thread(require_user_actor)
        request_data = {"content": content.strip(), "handoff": handoff,
                        "reset_session": bool(kwargs.get("reset_session"))}
        message_id = (str(uuid5(NAMESPACE_URL, json.dumps(
            [project_id, task_id, step_key, request_id], ensure_ascii=False))) if request_id else None)
        lock = self._step_resume_locks.setdefault((project_id, task_id), asyncio.Lock())
        async with lock:
            if message_id:
                def previous(_project):
                    message = Message.get_or_none(Message.id == message_id)
                    if message is None:
                        return None
                    data = json.loads(message.prompt_json or "{}")
                    if data.get("step_start_request") != request_data:
                        raise ValueError("request_id was already used with different parameters")
                    return data.get("step_start_result") or {
                        "ok": False, "status": "unknown", "message_id": message.id,
                        "error": "Submission was interrupted; inspect task/history before another operation",
                        "next_actions": ["task get", "task history"],
                    }
                receipt = await self._run_db(project_id, previous)
                if receipt is not None:
                    return receipt
            result = await self._resume_step_with_message(
                project_id, task_id, step_key, content, handoff=handoff,
                request_message_id=message_id, request_data=request_data if message_id else None, **kwargs,
            )
            if message_id:
                def save_receipt(_project):
                    message = Message.get_by_id(message_id)
                    data = json.loads(message.prompt_json or "{}")
                    data["step_start_result"] = result
                    message.prompt_json = json.dumps(data, ensure_ascii=False)
                    message.save(only=[Message.prompt_json])
                await self._run_db(project_id, save_receipt)
            return result

    async def _resume_step_with_message(
        self,
        project_id: str,
        task_id: str,
        step_key: str,
        content: str,
        *,
        author_name: str | None = None,
        pending_insert_ids: list[str] | None = None,
        reset_session: bool = False,
        replay_pending: bool = False,
        allow_pending: bool = False,
        coordinator_turn_id: str | None = None,
        handoff: str | None = None,
        request_message_id: str | None = None,
        request_data: dict | None = None,
    ) -> dict:
        """Persist a user message and re-run a stopped or completed step.

        ``allow_pending`` also admits an existing, never-started pending step;
        it does not bypass active-step guards or restart input routing.

        The message is stored in the step's execution history (and as active
        step guidance) so the next attempt carries it into the step LLM,
        then the step plus its downstream is restarted from ``step_key``. A
        pending manual review is skipped because the new message supersedes
        the output that review was asking the user to accept.
        """
        normalized = content.strip()
        if not normalized:
            raise ValueError("Message content cannot be empty")
        from services.step_execution_config import prepare_current_step_handoff

        handoff_result = {}

        def persist(project):
            def preflight():
                handoff_result.update(prepare_current_step_handoff(
                    project, task_id, step_key, self._current_workflow_steps,
                    authorize=handoff == "smart",
                ))

            return persist_step_followup(
                task_id, step_key, normalized, author_name, pending_insert_ids,
                allow_pending=allow_pending, project_id=project_id,
                coordinator_turn_id=coordinator_turn_id,
                request_message_id=request_message_id, request_data=request_data,
                before_persist=None if reset_session else preflight,
            )

        user_message, pending_review_id, trigger_name = await self._run_db(project_id, persist)
        message_id = user_message.id
        handle = await self.restart_from_step(
            project_id,
            task_id,
            step_key,
            step_followup=normalized,
            trigger_name=trigger_name,
            reset_session=reset_session,
            audit_action="task.resume",
        )
        await self._publish_user_message(
            project_id,
            task_id,
            user_message,
            "message_started",
            {"content": normalized, "status": "completed"},
        )
        if pending_review_id is not None:
            await self._skip_manual_review(
                project_id,
                task_id,
                step_key,
                pending_review_id,
            )
        return {
            "message_id": message_id,
            "step_key": step_key,
            "run_id": handle.id,
            "status": "queued",
            **({"handoff": handoff_result} if handoff else {}),
            "sequence": user_message.sequence,
            "created_at": user_message.created_at.isoformat(),
        }

    async def _consume_task_pending_inserts(
        self,
        project_id: str,
        task_id: str,
    ) -> None:
        """Start one merged follow-up for the oldest completed step target."""
        def load_batch(_project):
            batch = oldest_task_pending_batch(task_id)
            if batch is None:
                return None
            step_key, ids, content, username = batch
            from models import PendingMessageInsert

            first = PendingMessageInsert.get_by_id(ids[0])
            return (
                step_key, ids, content, username,
                pending_insert_actor(first.target_message_id),
            )

        batch = await self._run_db(project_id, load_batch)
        if batch is None:
            return
        step_key, ids, content, username, actor = batch
        try:
            with replayed_actor_context(actor):
                await self.resume_step_with_message(
                    project_id,
                    task_id,
                    step_key,
                    content,
                    author_name=username,
                    pending_insert_ids=ids,
                    replay_pending=True,
                )
        except Exception:
            logger.exception(
                "Failed to consume pending inserts for task %s step %s",
                task_id,
                step_key,
            )

    async def restart_step_with_fresh_session(
        self,
        project_id: str,
        task_id: str,
        step_key: str,
    ) -> dict:
        """Drop the step's engine session and re-run it with the full prompt.

        Used when the engine reports a lost session (e.g. Codex
        ``no rollout found``): the opaque session id can no longer be resumed,
        but the step prompt is self-contained, so clearing the saved session
        and starting a fresh engine session reproduces the step from scratch.
        """
        def validate_reset():
            task = Task.get_or_none(Task.id == task_id)
            if task is None:
                raise ValueError(f"Task not found: {task_id}")
            step = TaskStep.get_or_none(
                (TaskStep.task == task) & (TaskStep.step_key == step_key)
            )
            if step is None:
                raise ValueError(f"Step does not exist: {step_key}")
            if step.status in _ACTIVE_STEP_CONFIG_STATUSES or step.status in (
                "reviewing",
                "rework_waiting",
            ):
                raise ValueError(f"Cannot rebuild session during step execution: {step_key}")

        await self._run_db(project_id, lambda _project: validate_reset())
        handle = await self.restart_from_step(
            project_id,
            task_id,
            step_key,
            reset_session=True,
        )
        return {
            "step_key": step_key,
            "run_id": handle.id,
            "status": "queued",
        }

    async def retry_failed_message(
        self, project_id: str, task_id: str, message_id: str, *, task_permit=None, handoff: str | None = None,
    ) -> dict:
        if handoff not in {None, "smart"}:
            raise ValueError("Unsupported handover method")
        active_runner = task_id in self._runners
        step_key, run_id = await self._run_db(
            project_id,
            lambda _project: inspect_failed_message_retry(
                task_id, message_id, active_runner
            ),
        )
        handoff_result = None
        if handoff:
            handoff_result = await self.handoff_step(project_id, task_id, step_key)
        handle = await self.restart_from_step(
            project_id, task_id, step_key,
            expected_run_id=run_id,
            expected_failed_message_id=message_id,
            reset_session=handoff is None,
            **({'task_permit': task_permit} if task_permit is not None else {}),
        )
        return {
            "message_id": message_id,
            "step_key": step_key,
            "run_id": handle.id,
            "status": "queued",
            **({"handoff": handoff_result} if handoff else {}),
        }

    async def complete_failed_step(
        self,
        project_id: str,
        task_id: str,
        message_id: str,
        artifact_round: int,
        *,
        schedule_downstream: bool,
    ) -> WorkflowRunHandle | None:
        """Accept an existing output after its execution message failed."""
        lock = self._operation_locks.setdefault(task_id, asyncio.Lock())
        async with lock:
            active_runner = task_id in self._runners
            decision_data = await self._run_db(
                project_id,
                lambda project: persist_failed_step_completion(
                    project, task_id, message_id, artifact_round,
                    schedule_downstream=schedule_downstream,
                    active_runner=active_runner,
                    instance_id=self._leases.instance_id,
                    current_workflow_steps=self._current_workflow_steps,
                ),
            )
            if decision_data is None:
                await self._publish_persisted_task_status(project_id, task_id)
                return None
            task, workflow_run, steps_config = decision_data
            project = await self._run_db(project_id, lambda project: project)
            return await self._resume_in_project_locked(project, task, workflow_run, steps_config)

    async def _skip_manual_review(
        self,
        project_id: str,
        task_id: str,
        step_key: str,
        review_run_id: str,
    ) -> None:
        """Close one superseded manual review and hide its prompt message."""
        now = utc_now()
        def persist_skip():
            review = ReviewRun.get_or_none(
                (ReviewRun.id == review_run_id)
                & (ReviewRun.task == task_id)
                & (ReviewRun.step_key == step_key)
            )
            if review is None or review.status not in {"pending", "cancelled"}:
                raise RuntimeError("Manual review is no longer pending")
            review.status = "skipped"
            review.ended_at = now
            review.save()

            review_messages = Message.select().where(
                (Message.task == task_id)
                & (Message.channel == "review")
                & (Message.step_key == step_key)
            )
            for review_message in review_messages:
                try:
                    events = json.loads(review_message.events_json or "[]")
                except (json.JSONDecodeError, TypeError):
                    continue
                matched = False
                for event in events:
                    data = event.get("data") if isinstance(event, dict) else None
                    if (
                        isinstance(data, dict)
                        and event.get("type") == "review_context"
                        and data.get("review_run_id") == review.id
                    ):
                        data["status"] = "skipped"
                        matched = True
                if matched:
                    review_message.events_json = json.dumps(events, ensure_ascii=False)
                    review_message.ended_at = now
                    review_message.run_status = "completed"
                    review_message.save()
                    break

        await self._run_db(project_id, lambda _project: persist_skip())

        event = {
            "project_id": project_id,
            "task_id": task_id,
            "step_key": step_key,
            "type": "review_status",
            "data": {
                "task_id": task_id,
                "step_key": step_key,
                "review_run_id": review_run_id,
                "status": "skipped",
            },
        }
        ctx = AGUIContext.from_event(event)
        for agui_event in to_agui_events(event, ctx):
            await self._event_bus.publish(agui_event)

    async def decide_review(
        self,
        project_id: str,
        task_id: str,
        step_key: str,
        review_run_id: str,
        decision: str,
        comment: str | None = None,
        *,
        schedule_downstream: bool | None = None,
    ) -> WorkflowRunHandle | None:
        """Persist a manual decision and resume unless the task was terminated."""
        lock = self._operation_locks.setdefault(task_id, asyncio.Lock())
        async with lock:
            return await self._decide_review_locked(
                project_id, task_id, step_key, review_run_id, decision, comment,
                schedule_downstream=schedule_downstream,
            )

    async def _decide_review_locked(
        self, project_id, task_id, step_key, review_run_id, decision, comment,
        *, schedule_downstream=None,
    ):
        from services.messages import current_actor_message_fields

        if decision == "set_complete" and schedule_downstream is None:
            raise RuntimeError("Please select whether to continue scheduling downstream steps")

        if decision == "complete_task":
            for _ in range(100):
                if task_id not in self._runners:
                    break
                await asyncio.sleep(0.01)
        actor_fields = current_actor_message_fields()
        def persist_decision(project):
            notifications = []
            with db_proxy.atomic("IMMEDIATE"):
                result = persist_review_decision(
                    project,
                    task_id,
                    step_key,
                    review_run_id,
                    decision,
                    comment,
                    actor_fields,
                    schedule_downstream,
                    active_runners=self._runners,
                    instance_id=self._leases.instance_id,
                    current_workflow_steps=self._current_workflow_steps,
                    notifications=notifications,
                )
            return result, notifications

        decision_data, notifications = await self._run_db(
            project_id, persist_decision,
        )
        if decision == 'terminate':
            runner = self._runners.get(task_id)
            if runner is not None:
                await runner.cancel_task(task_id)
                try:
                    await asyncio.wait_for(asyncio.shield(runner._completion), 10)
                except asyncio.TimeoutError:
                    runner._completion.cancel()
                    await asyncio.gather(runner._completion, return_exceptions=True)
            await self._publish_persisted_task_status(project_id, task_id, include_steps=True)
        for notification in notifications:
            if notification["type"] == "task_lifecycle":
                data = notification["data"]
                await self._publish_task_lifecycle(
                    project_id, task_id, data["run_id"], data["event"],
                )
                continue
            event = {**notification, "project_id": project_id, "task_id": task_id}
            ctx = AGUIContext.from_event(event)
            for agui_event in to_agui_events(event, ctx):
                await self._event_bus.publish(agui_event)
        if decision in {"terminate", "complete_task", "set_complete"}:
            event = {
                "project_id": project_id,
                "task_id": task_id,
                "step_key": step_key,
                "type": "review_status",
                "data": {
                    "task_id": task_id,
                    "step_key": step_key,
                    "review_run_id": review_run_id,
                    "status": "terminated" if decision == "terminate" else "passed",
                },
            }
            ctx = AGUIContext.from_event(event)
            for agui_event in to_agui_events(event, ctx):
                await self._event_bus.publish(agui_event)
            if decision == "complete_task":
                from services.remote_project import current_actor_event_fields

                status_event = {
                    "project_id": project_id,
                    "task_id": task_id,
                    "step_key": "",
                    "type": "status",
                    "data": {"task_id": task_id, "status": "completed"},
                    **current_actor_event_fields(),
                }
                ctx = AGUIContext.from_event(status_event)
                for agui_event in to_agui_events(status_event, ctx):
                    await self._event_bus.publish(agui_event)
        if decision_data is None:
            return None
        task, workflow_run, steps_config = decision_data
        return await self._resume_or_defer(project_id, task, workflow_run, steps_config)

    async def start_waiting_step(self, project_id: str, task_id: str, step_key: str):
        from services.manual_step_start import authorize_manual_step

        lock = self._operation_locks.setdefault(task_id, asyncio.Lock())
        async with lock:
            if self._graceful_shutdown:
                raise RuntimeError('Workflow runtime is stopping')
            previous_runner = self._runners.get(task_id)
            task, run, config, changed = await self._run_db(project_id, lambda project: authorize_manual_step(
                project, task_id, step_key, current_workflow_steps=self._current_workflow_steps,
                instance_id=self._leases.instance_id, active_runner=previous_runner is not None,
            ))
            if changed:
                await self._publish_persisted_task_status(project_id, task_id, include_steps=True)
                await self._resume_or_defer(project_id, task, run, config, previous_runner=previous_runner)
            return {'step_key': step_key, 'run_id': run.id, 'status': 'accepted'}

    async def _resume_or_defer(self, project_id, task, workflow_run, steps_config, *, previous_runner=None):
        """Continue a persisted decision once the current parallel batch retires."""
        pending = self._review_resumes.get(task.id)
        if pending is not None and not pending._completion.done():
            return pending
        runner = self._runners.get(task.id) or previous_runner
        if runner is None:
            project = await self._run_db(project_id, lambda project: project)
            return await self._resume_in_project_locked(
                project, task, workflow_run, steps_config,
            )
        # Reviewing one stage while its sibling is executing is normal.
        # Keep the existing batch scheduler and resume once it has retired.
        completion = asyncio.create_task(
            self._resume_review_after_batch(project_id, task.id, workflow_run.id, runner),
            name=f"workflow-run:{workflow_run.id}:review-wait",
        )
        handle = WorkflowRunHandle(workflow_run.id, completion)
        self._review_resumes[task.id] = handle
        self._active_tasks.add(completion)
        completion.add_done_callback(
            functools.partial(self._consume_review_resume, task_id=task.id),
        )
        return handle

    async def _publish_persisted_task_status(self, project_id, task_id, *, include_steps=False):
        def read(_project):
            from services.task_state import current_task_steps, summarize_task_state

            task = Task.get_by_id(task_id)
            state = summarize_task_state(task.status, current_task_steps(task), reason=task.status_reason)
            steps = [{'step_key': row.step_key, 'status': row.status, 'error': row.error}
                     for row in TaskStep.select().where(TaskStep.task == task)] if include_steps else []
            return state, steps
        state, steps = await self._run_db(project_id, read)
        if state['status'] == 'completed':
            await self._publish_completion_update(project_id, task_id)
        for step in steps:
            event = {'project_id': project_id, 'task_id': task_id, 'step_key': step['step_key'],
                     'type': 'status', 'data': {'task_id': task_id, **step}}
            for translated in to_agui_events(event, AGUIContext.from_event(event)):
                await self._event_bus.publish(translated)
        event = {'project_id': project_id, 'task_id': task_id, 'step_key': '',
                 'type': 'status', 'data': {'task_id': task_id, **state}}
        for translated in to_agui_events(event, AGUIContext.from_event(event)):
            await self._event_bus.publish(translated)

    def _consume_review_resume(self, completion: asyncio.Task[str], *, task_id: str) -> None:
        self._active_tasks.discard(completion)
        pending = self._review_resumes.get(task_id)
        if pending is not None and pending._completion is completion:
            self._review_resumes.pop(task_id, None)
        if not completion.cancelled() and completion.exception() is not None:
            logger.error("Failed to resume task %s after review", task_id,
                         exc_info=completion.exception())

    async def _resume_review_after_batch(
        self, project_id: str, task_id: str, run_id: str, previous_runner: TaskRunner,
    ) -> str:
        while self._runners.get(task_id) is previous_runner:
            await asyncio.sleep(0.01)
        lock = self._operation_locks.setdefault(task_id, asyncio.Lock())
        async with lock:
            if (self._graceful_shutdown or task_id in self._runners
                    or getattr(previous_runner, "_cancel_audit", None)):
                return run_id

            def load_latest(project):
                task = Task.get_or_none(Task.id == task_id)
                run = WorkflowRun.get_or_none(WorkflowRun.id == run_id)
                if (task is None or run is None or task.active_workflow_run_id != run_id
                        or task.status in {"stopped", "completed"} or run.status == "stopped"):
                    return None
                run.status = "running"
                run.ended_at = None
                run.owner_id = self._leases.instance_id
                run.heartbeat_at = utc_now()
                run.save(only=[WorkflowRun.status, WorkflowRun.ended_at,
                               WorkflowRun.owner_id, WorkflowRun.heartbeat_at])
                return project, task, run, self._current_workflow_steps(project, task)

            latest = await self._run_db(project_id, load_latest)
            if latest is None:
                return run_id
            project, task, run, definition = latest
            from services.workflow_definition import WorkflowDefinition

            steps_config = WorkflowDefinition.load(definition).compile().to_steps_config()
            self._review_resumes.pop(task_id, None)
            handle = await self._resume_in_project_locked(project, task, run, steps_config)
        return await self.wait(handle)

    async def _resume_in_project(
        self, project, task: Task, workflow_run: WorkflowRun, steps_config: dict,
    ) -> WorkflowRunHandle:
        lock = self._operation_locks.setdefault(task.id, asyncio.Lock())
        async with lock:
            return await self._resume_in_project_locked(project, task, workflow_run, steps_config)

    async def _resume_in_project_locked(
        self, project, task: Task, workflow_run: WorkflowRun, steps_config: dict,
    ) -> WorkflowRunHandle:
        """Revalidate the recovery/decision snapshot immediately before launching."""
        if self._graceful_shutdown or task.id in self._runners:
            raise RuntimeError(f"Task is already running or runtime is stopping: {task.id}")

        def validate(current_project):
            from services.workflow_recovery import lease_held_by_live_owner

            with db_proxy.atomic('IMMEDIATE'):
                latest = Task.get_by_id(task.id)
                run = WorkflowRun.get_by_id(workflow_run.id)
                if (latest.active_workflow_run_id != run.id or run.task_id != latest.id
                        or latest.status in {'stopped', 'completed', 'ready'}
                        or run.status != 'running'
                        or lease_held_by_live_owner(run, utc_now(), self._leases.instance_id)):
                    raise RuntimeError('Execution round has changed or stopped; cannot resume')
                heal_task_cwd(latest, current_project)
                return latest, run

        task, workflow_run = await self._run_db(project.id, validate)
        routing = normalize_routing_state(json.loads(workflow_run.routing_state_json or '{}'))
        entry = routing.get('entry_step_key') or workflow_run.restart_from_step_key
        scope = routing.get('execution_scope')
        if not isinstance(scope, list) and entry:
            scheduler = DAGScheduler([Step.from_dict(item) for item in steps_config.get('steps', [])])
            if entry in scheduler.steps:
                scope = [entry, *scheduler.get_all_downstream(entry)]
        return self._launch_prepared_run(PreparedWorkflowRun(
            project_id=project.id,
            database_executor=getattr(project, 'database_executor', None),
            task=task, workflow_run=workflow_run, steps_config=steps_config,
            artifacts_dir=Path(project.workstep_dir) / 'artifacts', user_message=None,
            entry_step_key=entry,
            execution_scope=frozenset(scope) if isinstance(scope, list) else None,
        ), '')

    async def recover_running_workflows(self) -> int:
        """Re-launch workflows interrupted by a daemon restart.

        Runs whose ``WorkflowRun`` is still marked ``running`` are treated as
        interrupted: stale in-flight steps are failed and re-scheduled, and the
        DAG continues from the last completed node using the persisted
        workflow snapshot. Returns the number of recovered runs.
        """
        self._graceful_shutdown = False
        recovered = 0
        for project in self._project_manager.iter_projects():
            try:
                recovered += await self._recover_project_runs(project)
            except Exception:
                logger.exception(
                    "Failed to recover interrupted workflows for project %s",
                    project.id,
                )
        return recovered

    async def reconcile_orphaned_workflows(self) -> int:
        """Recover persisted running workflows that have no in-memory runner.

        Unlike startup recovery, this periodic path does not schedule one
        timer per fresh peer lease. It simply rechecks on the next sweep.
        Active tasks owned by this runtime are excluded by the shared recovery
        preparation logic.
        """
        recovered = 0
        for project in self._project_manager.iter_projects():
            try:
                recovered += await self._recover_project_runs(
                    project,
                    schedule_contended=False,
                )
            except Exception:
                logger.exception(
                    "Failed to reconcile orphaned workflows for project %s",
                    project.id,
                )
        return recovered

    async def requeue_queued_tasks(self) -> int:
        """Re-register tasks left in ``queued`` by a previous daemon run.

        After a restart the in-memory gate is empty, so tasks persisted as
        ``queued`` are re-acquired and wait again (FIFO) for a free slot.
        Returns the number of re-queued tasks.
        """
        from services.concurrency import GRANTED, QUEUED, concurrency_gate

        count = 0
        for project in self._project_manager.iter_projects():
            rows = await self._run_db(
                project.id,
                lambda _p: list(
                    Task.select(Task.id, Task.queued_run_json)
                    .where(Task.status == "queued").dicts()
                ),
            )
            for row in rows:
                task_id = row["id"]
                try:
                    queued = json.loads(row["queued_run_json"] or "{}")
                except (TypeError, ValueError):
                    queued = {}
                source = queued.get("source") if isinstance(queued, dict) else None
                if source not in _VALID_TASK_SOURCES:
                    source = "manual"
                acquired = await concurrency_gate.acquire_task(
                    project.id, task_id, source
                )
                if acquired not in {GRANTED, QUEUED}:
                    continue
                permit = concurrency_gate.task_permit(project.id, task_id)
                def register_request(_project):
                    task = Task.get_by_id(task_id)
                    if task.status != 'queued':
                        return False
                    metadata = json.loads(task.queued_run_json or '{}')
                    # A queued existing run is recovered by run recovery, never
                    # replaced by a fresh run that loses its scope/review state.
                    if metadata.get('run_id'):
                        return False
                    metadata['request_id'] = permit.id
                    task.queued_run_json = json.dumps(metadata, ensure_ascii=False)
                    task.save(only=[Task.queued_run_json])
                    return True
                try:
                    registered = await self._run_db(project.id, register_request)
                except BaseException:
                    await concurrency_gate.release_task(project.id, task_id, permit=permit)
                    raise
                if not registered:
                    await concurrency_gate.release_task(project.id, task_id, permit=permit)
                    continue
                completion = asyncio.create_task(
                    self._wait_and_start(project.id, task_id, permit),
                    name=f'workflow-requeue:{task_id}',
                )
                self._active_tasks.add(completion)
                completion.add_done_callback(self._consume_background_start)
                count += 1
        return count

    def _consume_background_start(self, completion):
        self._active_tasks.discard(completion)
        if not completion.cancelled():
            completion.exception()

    async def _wait_and_start(self, project_id: str, task_id: str, permit) -> None:
        """Use the same permit until a requeued runner accepts ownership."""
        from services.concurrency import concurrency_gate

        try:
            await concurrency_gate.wait_task_slot(project_id, task_id, permit=permit)
            await self._start_after_slot(
                project_id, task_id, source=permit.source, task_permit=permit,
            )
        except BaseException:
            if not permit.claimed:
                await concurrency_gate.release_task(project_id, task_id, permit=permit)
                if not self._graceful_shutdown:
                    await self._restore_unclaimed_queue(project_id, task_id, permit.id)
            raise

    async def _recover_project_runs(
        self,
        project,
        *,
        schedule_contended: bool = True,
    ) -> int:
        def persist_recovery(_project):
            from services.project_audit import record_project_audit
            from services.remote_access import replayed_actor_context

            with db_proxy.atomic("IMMEDIATE"):
                decision = prepare_project_recovery(
                    project,
                    active_task_ids=frozenset(self._runners),
                    owner_id=self._leases.instance_id,
                    current_workflow_steps=self._current_workflow_steps,
                    task_ids=frozenset({task_id}),
                )
                for candidate in decision.runs:
                    run = WorkflowRun.get_by_id(candidate.run_id)
                    with replayed_actor_context(None):
                        record_project_audit(
                            project_id=project.id,
                            task_id=candidate.task_id,
                            action="task.recover",
                            result="succeeded",
                            actor_type="system",
                            initiated_by_user_id=run.initiated_by_user_id,
                            initiated_by_username=run.initiated_by_username,
                            metadata={"workflow_run_id": run.id},
                        )
                return decision

        task_ids = await self._run_db(project.id, lambda _p: [
            row.task_id for row in WorkflowRun.select(WorkflowRun.task).where(
                WorkflowRun.status == 'running').distinct()
        ])
        from services.workflow_recovery import RecoveryDecision

        prepared, contended = [], []
        for task_id in task_ids:
            lock = self._operation_locks.setdefault(task_id, asyncio.Lock())
            async with lock:
                result = await self._run_db(project.id, persist_recovery)
                prepared.extend(result.runs)
                contended.extend(result.contended_run_ids)
        decision = RecoveryDecision(tuple(prepared), tuple(contended))
        if schedule_contended:
            for run_id in decision.contended_run_ids:
                self._leases.schedule_recovery_retry(project, run_id)
        recovered = 0
        for candidate in decision.runs:
            task, workflow_run = await self._run_db(
                project.id,
                lambda _project: (
                    Task.get_by_id(candidate.task_id),
                    WorkflowRun.get_by_id(candidate.run_id),
                ),
            )
            try:
                await self._resume_in_project(
                    project,
                    task,
                    workflow_run,
                    candidate.steps_config,
                )
            except RuntimeError:
                logger.warning(
                    "Skipping recovery of run %s (task %s already active)",
                    workflow_run.id,
                    task.id,
                )
                continue
            recovered_event = {
                "project_id": project.id,
                "task_id": task.id,
                "step_key": next(iter(candidate.step_keys), None),
                "type": "run_recovered",
                "data": {
                    "task_id": task.id,
                    "workflow_run_id": workflow_run.id,
                    "recovered_at": candidate.recovered_at,
                    "recovered_count": candidate.recovered_count,
                },
            }
            ctx = AGUIContext.from_event(recovered_event)
            for agui_event in to_agui_events(recovered_event, ctx):
                await self._event_bus.publish(agui_event)
            recovered += 1
        return recovered

    def _current_workflow_steps(self, project, task: Task) -> dict:
        """Return the project's latest workflow steps for ``task``.

        A step restart always reads the workflow as it is right now, so edits
        made to the flow (such as switching a step's engine) take effect on
        the next run instead of being frozen into the parent run's snapshot.
        """
        from services.task_workflow_config import resolve_task_workflow
        return resolve_task_workflow(project, task, for_execution=True)

    async def get_step_execution_config(
        self, project_id: str, task_id: str, step_key: str,
    ) -> dict:
        return await self._step_config.get(project_id, task_id, step_key)

    async def update_step_execution_config(
        self,
        project_id: str,
        task_id: str,
        step_key: str,
        *,
        engine: str,
        model: str | None,
        config: dict[str, str],
        context_mode: str | None = None,
    ) -> dict:
        return await self._step_config.update(
            project_id, task_id, step_key,
            engine=engine, model=model, config=config, context_mode=context_mode,
        )

    async def reset_step_execution_config(
        self, project_id: str, task_id: str, step_key: str,
    ) -> dict:
        return await self._step_config.reset(project_id, task_id, step_key)

    async def restart_from_step(
        self,
        project_id: str,
        task_id: str,
        step_key: str,
        *,
        expected_run_id: str | None = None,
        step_followup: str | None = None,
        trigger_name: str | None = None,
        input_rounds: dict[str, int] | None = None,
        reset_session: bool = False,
        expected_failed_message_id: str | None = None,
        audit_action: str = "task.restart",
        task_permit=None,
    ) -> WorkflowRunHandle:
        """Stop the current runner and start a child run from one DAG step.

        The child run is built from the workflow's current definition so that
        edits made to the flow (e.g. changing a step's engine) are picked up
        on re-run; the parent run's snapshot is kept only as a historical
        record.
        """
        lock = self._operation_locks.setdefault(task_id, asyncio.Lock())
        async with lock:
            active_runner = task_id in self._runners
            from services.concurrency import concurrency_gate

            admitted = concurrency_gate.task_permit(project_id, task_id)
            if not active_runner and admitted is not None and admitted is not task_permit:
                raise RuntimeError('Task is queued or preparing to start. Please cancel it before rerunning.')
            inspected = await self._run_db(
                project_id,
                lambda project: inspect_restart_run(
                    project, task_id, step_key,
                    input_rounds=input_rounds,
                    expected_run_id=expected_run_id,
                    expected_failed_message_id=expected_failed_message_id,
                    active_runner=active_runner,
                    current_workflow_steps=self._current_workflow_steps,
                ),
            )
            if inspected["without_parent"]:
                return await self._start_from_step_without_parent_async(
                    project_id,
                    task_id,
                    step_key,
                    step_followup=step_followup,
                    trigger_name=trigger_name,
                    input_rounds=input_rounds,
                    feedback_inputs=inspected["feedback_inputs"],
                    reset_session=reset_session,
                    task_permit=task_permit,
                )
            parent_run_id = inspected["parent_run_id"]
            compiled = inspected["compiled"]
            steps_config = inspected["steps_config"]
            affected = inspected["affected"]
            runner = self._runners.get(task_id)
            if runner is not None:
                await runner.cancel_task(task_id)
                from services.concurrency import concurrency_gate

                concurrency_gate.cancel_queued_task(project_id, task_id)
                for _ in range(500):
                    if task_id not in self._runners:
                        break
                    await asyncio.sleep(0.01)
                if task_id in self._runners:
                    raise RuntimeError("Task runner did not stop in time")

            def persist_restart(project):
                from services.project_audit import record_project_audit
                from services.remote_project import get_effective_actor

                with db_proxy.atomic():
                    task = Task.get_by_id(task_id)
                    heal_task_cwd(task, project)
                    parent = WorkflowRun.get_by_id(parent_run_id)
                    execution_keys = affected
                    reset_provider = None
                    reset_boundary = 0
                    if reset_session:
                        from services.step_execution_config import resolve_step_provider_id, execution_reset_sequence
                        target = next(item for item in steps_config["steps"] if item["key"] == step_key)
                        reset_provider = resolve_step_provider_id(target.get("engine"), target.get("config") or {})
                        reset_boundary = execution_reset_sequence(task, step_key, step_followup)
                    task, child = create_restart_run(
                        task,
                        parent,
                        compiled.schema_version,
                        step_key,
                        execution_keys,
                        instance_id=self._leases.instance_id,
                        project_id=project.id,
                        reset_session_step_key=(step_key if reset_session else None),
                        reset_session_provider=reset_provider,
                        reset_context_sequence=reset_boundary,
                        feedback_inputs=inspected["feedback_inputs"],
                        valid_step_keys={item["key"] for item in steps_config["steps"]},
                        reuse_step_keys={item["key"] for item in steps_config["steps"] if item.get("reuseSuccess") is True},
                    )
                    actor = get_effective_actor()
                    record_project_audit(
                        project_id=project.id, task_id=task.id,
                        action=audit_action, result="succeeded",
                        mode=("managed" if actor is not None and actor.source == "managed"
                              else "local"),
                        initiated_by_user_id=child.initiated_by_user_id,
                        initiated_by_username=child.initiated_by_username,
                        metadata={"step_key": step_key, "workflow_run_id": child.id},
                        event_id=f"workflow-restart:{child.id}",
                    )
                return PreparedWorkflowRun(
                    project_id=project.id,
                    database_executor=getattr(project, "database_executor", None),
                    task=task,
                    workflow_run=child,
                    steps_config=steps_config,
                    artifacts_dir=Path(project.workstep_dir) / "artifacts",
                    user_message=None,
                    entry_step_key=step_key,
                    execution_scope=frozenset(affected),
                )

            prepared = await self._run_db(project_id, persist_restart)
            return self._launch_prepared_run(
                prepared,
                "",
                {step_key: step_followup} if step_followup else None,
                {step_key: input_rounds} if input_rounds else None,
                execution_scope=affected,
                entry_step_key=step_key,
                step_trigger_names=(
                    {step_key: trigger_name} if trigger_name else None
                ),
                retry_message_ids=(
                    {step_key: expected_failed_message_id}
                    if expected_failed_message_id else None
                ),
                task_permit=task_permit,
            )

    async def _start_from_step_without_parent_async(
        self,
        project_id: str,
        task_id: str,
        step_key: str,
        step_followup: str | None = None,
        trigger_name: str | None = None,
        input_rounds: dict[str, int] | None = None,
        feedback_inputs: dict[str, dict] | None = None,
        reset_session: bool = False,
        task_permit=None,
    ) -> WorkflowRunHandle:
        def persist_start(project):
            with db_proxy.atomic("IMMEDIATE"):
                return prepare_start_from_step_without_parent(
                    project,
                    task_id,
                    step_key,
                    instance_id=self._leases.instance_id,
                    current_workflow_steps=self._current_workflow_steps,
                    reset_session=reset_session,
                    reset_followup=step_followup,
                    feedback_inputs=feedback_inputs,
                )

        prepared = await self._run_db(project_id, persist_start)
        return self._launch_prepared_run(
            prepared,
            "",
            step_followups={step_key: step_followup} if step_followup else None,
            input_rounds_by_step={step_key: input_rounds} if input_rounds else None,
            execution_scope=(
                set(prepared.execution_scope)
                if prepared.execution_scope is not None else None
            ),
            entry_step_key=prepared.entry_step_key,
            step_trigger_names={step_key: trigger_name} if trigger_name else None,
            task_permit=task_permit,
        )

    async def shutdown(self) -> None:
        """Stop every workflow owned by this runtime.

        A graceful shutdown stops engine subprocesses but leaves ``running``
        runs marked ``running`` so the next daemon start resumes them from the
        last completed node (see :meth:`recover_running_workflows`).
        """
        self._graceful_shutdown = True
        starters = tuple(self._starting_tasks)
        for starter in starters:
            starter.cancel()
        if starters:
            await asyncio.gather(*starters, return_exceptions=True)
        # Let newly attached completions enter their try/finally before cancellation.
        await asyncio.sleep(0)
        runners = tuple(self._runners.items())
        if runners:
            await asyncio.gather(
                *(
                    runner.stop_for_shutdown()
                    for task_id, runner in runners
                ),
                return_exceptions=True,
            )
        active = tuple(self._active_tasks)
        for completion in active:
            completion.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)
        await self._leases.shutdown()

    def _consume_completion(
        self,
        completion: asyncio.Task[str],
        *,
        task_id: str,
        runner: TaskRunner,
        workflow_run: WorkflowRun,
    ) -> None:
        """Retire a task and retrieve its outcome for fire-and-forget callers."""
        self._active_tasks.discard(completion)
        if not completion.cancelled():
            error = completion.exception()
            if error is not None:
                logger.error('Workflow completion failed for task %s', task_id,
                             exc_info=(type(error), error, error.__traceback__))
        if self._runners.get(task_id) is runner:
            self._runners.pop(task_id, None)

    async def _execute(
        self,
        *,
        project_id: str,
        task: Task,
        runner: TaskRunner,
        workflow_run: WorkflowRun,
        steps_config: dict,
        artifacts_dir: Path,
        user_input: str,
        execution_scope: set[str] | None = None,
    ) -> str:
        from services.concurrency import ALREADY_ACTIVE, QUEUED, concurrency_gate
        from services.workflow_finalization import settle_interrupted_run

        interrupted = False
        finalized = False
        permit = getattr(runner, '_task_permit', None)
        try:
            if runner._cancel_audit:
                raise asyncio.CancelledError
            if permit is None:
                acquired = await concurrency_gate.acquire_task(
                    project_id, task.id, workflow_run.trigger_source or 'manual',
                )
                if acquired == ALREADY_ACTIVE:
                    raise RuntimeError(f'Task is already queued or running: {task.id}')
                permit = concurrency_gate.task_permit(project_id, task.id)
                permit.claimed = True
                runner._task_permit = permit
                if acquired == QUEUED:
                    await self._mark_task_status(
                        project_id, task.id, 'queued',
                        queue_source=workflow_run.trigger_source or 'manual',
                        queue_request_id=permit.id, queued_run_id=workflow_run.id,
                    )
            await concurrency_gate.wait_task_slot(project_id, task.id, permit=permit)
            if runner._cancel_audit:
                raise asyncio.CancelledError

            def validate_execution():
                current = Task.get_by_id(task.id)
                run = WorkflowRun.get_by_id(workflow_run.id)
                if (current.active_workflow_run_id != run.id
                        or current.status in {'stopped', 'completed', 'ready'}
                        or run.status != 'running'):
                    raise RuntimeError('Execution round has changed or stopped')
                Task.update(queued_run_json=None).where(Task.id == task.id).execute()

            await runner._run_db(validate_execution)
            if runner._cancel_audit:
                raise asyncio.CancelledError
            await self._publish_task_lifecycle(project_id, task.id, workflow_run.id, 'started')
            await runner.run_pipeline(
                task=task, steps_config=steps_config, artifacts_dir=artifacts_dir,
                user_input=user_input, workflow_run=workflow_run, execution_scope=execution_scope,
            )

            def resolve_run_status():
                latest_task = Task.get_by_id(task.id)
                latest_run = WorkflowRun.get_by_id(workflow_run.id)
                if latest_run.status in {'stopped', 'superseded'}:
                    workflow_run.status = latest_run.status
                else:
                    workflow_run.status = {
                        'completed': 'succeeded', 'waiting': 'paused', 'stopped': 'stopped',
                    }.get(latest_task.status, 'failed')

            await runner._run_db(resolve_run_status)
        except asyncio.CancelledError:
            interrupted = self._graceful_shutdown
            if not interrupted:
                workflow_run.status = 'stopped' if runner._cancel_audit else 'failed'
                await runner._run_db(lambda: settle_interrupted_run(
                    task.id, workflow_run.id, '手动停止' if runner._cancel_audit else '执行被中断',
                    stopped=bool(runner._cancel_audit),
                ))
                await self._publish_persisted_task_status(project_id, task.id)
            if not runner._cancel_audit or interrupted:
                raise
        except Exception as exc:
            workflow_run.status = 'failed'
            await runner._run_db(lambda: settle_interrupted_run(task.id, workflow_run.id, str(exc)))
            await self._publish_persisted_task_status(project_id, task.id)
            raise
        finally:
            try:
                def finalize_run():
                    latest = WorkflowRun.get_by_id(workflow_run.id)
                    if latest.status in {'stopped', 'superseded'}:
                        workflow_run.status = latest.status
                    if not interrupted:
                        workflow_run.ended_at = utc_now()
                    workflow_run.owner_id = None
                    workflow_run.heartbeat_at = None
                    workflow_run.save(only=[
                        WorkflowRun.status, WorkflowRun.ended_at,
                        WorkflowRun.owner_id, WorkflowRun.heartbeat_at,
                    ])

                await runner._run_db(finalize_run)
                finalized = True
                if not interrupted and workflow_run.status != 'superseded':
                    kind = {
                        'succeeded': 'completed', 'paused': 'waiting',
                        'failed': 'failed', 'stopped': 'stopped',
                    }.get(workflow_run.status, 'failed')
                    await self._publish_task_lifecycle(
                        project_id, task.id, workflow_run.id, kind,
                        workflow_run.ended_at.isoformat() if workflow_run.ended_at else '',
                    )
            finally:
                # None of these releases depends on successful DB/event writes.
                self._leases.release(workflow_run.id)
                try:
                    try:
                        await runner.close()
                    except Exception:
                        logger.exception('Failed to close event journal for task %s', task.id)
                finally:
                    try:
                        if permit is not None:
                            await concurrency_gate.release_task(project_id, task.id, permit=permit)
                    finally:
                        if self._runners.get(task.id) is runner:
                            self._runners.pop(task.id, None)
            if finalized and not interrupted and not runner._cancel_audit:
                await self._consume_task_pending_inserts(project_id, task.id)
        return workflow_run.id

    async def _publish_completion_update(self, project_id, task_id):
        # The board reads the same persisted timestamp as a later page refresh.
        await self._event_bus.publish({
            'type': 'CUSTOM', 'name': 'workstep.task_updated',
            'project_id': project_id, 'task_id': task_id, 'value': {},
        })

    async def _publish_task_lifecycle(self, project_id, task_id, run_id, kind, occurrence=''):
        if kind == 'completed':
            await self._publish_completion_update(project_id, task_id)
        payload = {'project_id': project_id, 'task_id': task_id, 'type': 'task_lifecycle',
                   'data': {'event': kind, 'event_id': f'{run_id}:{kind}' + (f':{occurrence}' if kind in {'paused', 'waiting'} else ''), 'run_id': run_id}}
        for event in to_agui_events(payload, AGUIContext.from_event(payload)):
            await self._event_bus.publish(event)

    async def cancel(self, task_id: str, *, action: str = "task.cancel") -> bool:
        """Cancel every active step owned by a task's pipeline.

        A task that is still waiting for a concurrency slot (status ``queued``)
        is removed from the queue and returned to ``ready`` instead.
        """
        runner = self._runners.get(task_id)
        if runner is not None:
            from services.concurrency import concurrency_gate

            accepted = await runner.cancel_task(task_id, action=action)
            concurrency_gate.cancel_queued_task(runner._source_project_id, task_id)
            return accepted
        if runner is None:
            async_finder = getattr(
                self._project_manager, "find_project_for_task_async", None
            )
            project = (
                await async_finder(task_id)
                if async_finder is not None
                else await asyncio.to_thread(
                    self._project_manager.find_project_for_task, task_id
                )
            )
            if project is not None:
                if await self.cancel_queued(project.id, task_id, action=action):
                    return True

                lock = self._operation_locks.setdefault(task_id, asyncio.Lock())
                async with lock:
                    runner = self._runners.get(task_id)
                    if runner is not None:
                        return await runner.cancel_task(task_id, action=action)
                    from services.manual_step_start import stop_manual_wait
                    stopped = await self._run_db(project.id, lambda project: stop_manual_wait(
                        project, task_id, instance_id=self._leases.instance_id, action=action,
                    ))
                    if stopped:
                        await self._publish_persisted_task_status(project.id, task_id, include_steps=True)
                        return True

                active_step_keys = await self._run_db(
                    project.id,
                    lambda _project: [
                        row.step_key
                        for row in TaskStep.select().where(
                            (TaskStep.task == task_id)
                            & (TaskStep.status.in_([
                                *_ACTIVE_STEP_CONFIG_STATUSES,
                                "reviewing",
                                "rework_waiting",
                            ]))
                        )
                    ],
                )
                stopped = False
                for step_key in active_step_keys:
                    stopped = (
                        await self.cancel_step(project.id, task_id, step_key)
                        or stopped
                    )
                return stopped
            return False
        return await runner.cancel_task(task_id, action=action)
