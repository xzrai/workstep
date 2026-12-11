"""Review sessions belong to the resolved engine/provider, independently of execution."""

import asyncio
import json
import threading
import time

import pytest

from engines.core.events import InternalEvent
from models import Task, TaskStep, WorkflowRun, StepRun, init_db
from services.pipeline import Step
from services.project_database import ProjectDatabaseExecutor
from services.review_gate import ReviewGate


@pytest.mark.anyio
@pytest.mark.parametrize("change", ["same", "provider", "default", "engine", "legacy", "stateless"])
async def test_review_resume_matches_resolved_endpoint(tmp_path, monkeypatch, change):
    db = init_db(str(tmp_path / "review.db"))
    executor = ProjectDatabaseExecutor(db, "project")
    calls = []
    default_provider = ["provider-a"]
    fail = [False]

    class Engine:
        supports_resume = True

        def resolve_provider_id(self, configured):
            return configured or default_provider[0]

        async def spawn(self, prompt, cwd, **kwargs):
            calls.append((prompt, kwargs))
            if fail[0]:
                yield InternalEvent(type="error", data={"message": "Review unavailable"})
                return
            if self.supports_resume:
                yield InternalEvent(type="session_started", data={"session_id": f"review-{len(calls)}"})
            yield InternalEvent(type="agent_message_chunk", data={"content": {"text": json.dumps({
                "passed": True, "summary": "Checked", "issues": [],
            })}})

    monkeypatch.setattr("services.review_gate.create_engine", lambda _: Engine())
    monkeypatch.setattr("services.review_gate.config_store.get_engine_default_model", lambda _: "model")
    monkeypatch.setattr("services.review_gate.config_store.get_provider", lambda _: None)

    def setup():
        task = Task.create(id="task", title="Task", cwd=str(tmp_path), created_at=1, updated_at=1)
        TaskStep.create(task=task, step_key="build", session_id="execution-session")
        run = WorkflowRun.create(id="run", task=task, status="running", started_at=1,
                                 workflow_snapshot_json="{}", workflow_schema_version=1)
        step_run = StepRun.create(id="step", run=run, step_key="build", attempt=1,
                                  status="succeeded", started_at=1)
        return task, run, step_run

    async def publish(_event):
        pass

    try:
        task, run, step_run = await executor.run(setup)
        gate = ReviewGate(publish, executor.run)
        step = Step(key="build", label="Build", engine="engine-a", prompt="Inspect the build", config={})

        async def evaluate():
            return await gate.evaluate(task=task, step=step, workflow_run=run, step_run=step_run,
                                       artifacts_dir=tmp_path / "artifacts", execution_output="Build result",
                                       execution_prompt="Build contract", review_config={"mode": "auto"})

        assert (await evaluate()).status == "passed"
        if change == "provider":
            step.config = {"provider_id": "provider-b"}
        elif change == "default":
            default_provider[0] = "provider-b"
        elif change == "engine":
            step.engine = "engine-b"
        elif change == "stateless":
            Engine.supports_resume = False
        elif change == "legacy":
            await executor.run(lambda: TaskStep.update(review_session_engine=None,
                review_session_provider=None).where(TaskStep.task == task).execute())
        # Exercise the background review path under slow SQL: endpoint reads
        # and writes must stay in the project executor, leaving the loop free.
        entered = threading.Event()
        original_get = TaskStep.get_or_none

        def slow_get(*args, **kwargs):
            entered.set()
            time.sleep(0.08)
            return original_get(*args, **kwargs)

        monkeypatch.setattr(TaskStep, "get_or_none", slow_get)
        pending = asyncio.create_task(evaluate())
        while not entered.is_set():
            await asyncio.sleep(0.001)
        started = time.monotonic()
        await asyncio.sleep(0.01)
        assert time.monotonic() - started < 0.06
        assert (await pending).status == "passed"
        assert calls[1][1]["session_id"] == ("review-1" if change == "same" else None)
        assert "Build contract" in calls[1][0] and "Build result" in calls[1][0]
        saved = await executor.run(lambda: TaskStep.get(TaskStep.task == task))
        assert saved.session_id == "execution-session"
        if change == "stateless":
            assert saved.review_session_id is None
            assert saved.review_session_engine is None and saved.review_session_provider is None
        else:
            assert saved.review_session_engine == step.engine
            assert saved.review_session_provider == ("provider-b" if change in {"provider", "default"} else "provider-a")
        fail[0] = True
        assert (await evaluate()).status == "failed"
        saved = await executor.run(lambda: TaskStep.get(TaskStep.task == task))
        assert saved.review_session_id is None
        assert saved.review_session_engine is None and saved.review_session_provider is None
        assert saved.session_id == "execution-session"
    finally:
        executor.close()
        db.close()
