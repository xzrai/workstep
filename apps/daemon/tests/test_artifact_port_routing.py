"""Artifact-port routing across forward and feedback workflow connections."""

import json
import re
from pathlib import Path

import pytest

from engines.core.events import InternalEvent
from engines.core.registry import ENGINE_REGISTRY
from models import StepRun, Task, TaskStep, WorkflowRun, init_db
from services.task_runner import TaskRunner
from services.artifact_rounds import ArtifactRound, step_round_dir, write_round_manifest
from services.artifact_routing import (
    empty_routing_state,
    pass_through_sources_for_connection,
    resolve_input_snapshot,
    route_artifact_round,
    source_for_connection,
)
from services.pipeline import DAGScheduler, Step
from services.workflow_definition import WorkflowDefinition
from streaming.bus import EventBus


@pytest.fixture(autouse=True)
def _named_test_user(monkeypatch):
    """Manual workflow runs require a named local actor (commit 45c02827)."""
    import services.config as config_mod

    monkeypatch.setattr(config_mod.config_store, "get_user_name", lambda: "Test User")
    monkeypatch.setattr(
        config_mod.config_store,
        "get_device_identity",
        lambda: {"device_id": "test-device", "device_name": "Test Device"},
    )


OUTPUT_PATH_RE = re.compile(r"output path: `([^`]+)`")


def engine_output_path(value: str, cwd: str | Path) -> Path:
    """Resolve prompt paths the same way an engine running in ``cwd`` does."""
    path = Path(value)
    return path if path.is_absolute() else Path(cwd) / path


@pytest.mark.parametrize("second_kind", ["solid", "dashed"])
def test_multi_input_step_keeps_unfed_return_port_inactive(tmp_path, second_kind):
    step = Step(
        key="develop", label="Develop", inputs=[{"name": "Feedback"}, {"name": "Other"}],
        depends_on=["upstream"] if second_kind == "solid" else [],
        incoming_connections=[
            {"id": "return", "from": "merge", "kind": "dashed", "toPort": 0},
            {"id": "other", "from": "upstream", "kind": second_kind, "toPort": 1},
        ],
    )
    snapshot = resolve_input_snapshot(
        step=step, artifacts_root=tmp_path, workflow_id="flow", task_id="task",
        routing_state=empty_routing_state(),
    )
    assert [port["status"] for port in snapshot["ports"]] == ["inactive", "inactive"]
    if second_kind == "solid":
        assert DAGScheduler([Step(key="upstream", label="Upstream"), step]).get_ready_steps(
            {"upstream"},
        ) == []


def test_entry_snapshot_keeps_two_boundary_ports_as_distinct_task_contexts(
    tmp_path,
):
    step = Step(
        key="c",
        label="C",
        inputs=[{"name": "A2"}, {"name": "B1"}],
        incoming_connections=[
            {
                "id": "a2-to-c", "from": "a", "fromPort": 1,
                "to": "c", "toPort": 0, "kind": "solid",
            },
            {
                "id": "b1-to-c", "from": "b", "fromPort": 0,
                "to": "c", "toPort": 1, "kind": "solid",
            },
        ],
    )

    snapshot = resolve_input_snapshot(
        step=step,
        artifacts_root=tmp_path,
        workflow_id="flow",
        task_id="task",
        routing_state=empty_routing_state(),
        task_context_edges={"a2-to-c", "b1-to-c"},
    )

    assert snapshot["execution_type"] == "initial"
    assert snapshot["ports"] == [
        {"port": 0, "name": "A2", "status": "task_context", "sources": []},
        {"port": 1, "name": "B1", "status": "task_context", "sources": []},
    ]


def test_legacy_manifest_routes_only_an_unambiguous_declared_output(tmp_path):
    artifact = ArtifactRound(
        round=1,
        path=tmp_path,
        manifest={
            "artifacts": [
                {"name": "draft", "path": "draft.md", "size": 5},
                {"name": "review", "path": "review.md", "size": 6},
            ],
        },
    )
    connection = {"id": "edge", "from": "write", "fromPort": 1}

    assert source_for_connection(
        connection,
        artifact,
        {"name": "review", "type": "md"},
    ) == {
        "edge_id": "edge",
        "kind": "solid",
        "step": "write",
        "output_port": 1,
        "round": 1,
        "name": "review",
        "path": str(tmp_path / "review.md"),
        "size": 6,
    }
    assert source_for_connection(connection, artifact) is None


def test_modern_empty_output_does_not_fall_back_to_artifact_list(tmp_path):
    (tmp_path / "draft.md").write_text("draft")
    artifact = ArtifactRound(
        round=1,
        path=tmp_path,
        manifest={
            "outputs": [],
            "artifacts": [{"name": "draft", "path": "draft.md", "size": 5}],
        },
    )

    assert source_for_connection(
        {"id": "edge", "from": "write", "fromPort": 0},
        artifact,
        {"name": "draft", "type": "md"},
    ) is None

    remapped = source_for_connection(
        {"id": "edge", "from": "write", "fromPort": 0},
        artifact,
        {"name": "draft", "type": "md"},
        allow_artifact_remap=True,
    )
    assert remapped is not None
    assert remapped["name"] == "draft"
    assert remapped["path"] == str(tmp_path / "draft.md")


def test_directory_output_source_preserves_directory_semantics(tmp_path):
    output_dir = tmp_path / "solution-package"
    output_dir.mkdir()
    (output_dir / "solution.md").write_text("solution")
    artifact = ArtifactRound(
        round=2,
        path=tmp_path,
        manifest={
            "outputs": [{
                "port": 0,
                "name": "方案包",
                "type": "directory",
                "path": "solution-package",
                "size": 8,
                "nonempty": True,
            }],
        },
    )

    source = source_for_connection(
        {"id": "edge", "from": "intake", "fromPort": 0},
        artifact,
    )

    assert source is not None
    assert source["type"] == "directory"
    assert source["is_dir"] is True
    assert source["path"] == str(output_dir)


def test_active_legacy_pass_through_exposes_all_round_artifacts(tmp_path):
    score = tmp_path / "score.md"
    report = tmp_path / "value-report.html"
    score.write_text("score")
    report.write_text("<h1>report</h1>")
    artifact = ArtifactRound(
        round=5,
        path=tmp_path,
        manifest={
            "outputs": [],
            "artifacts": [
                {"name": "score.md", "path": "score.md", "size": 5},
                {
                    "name": "value-report.html",
                    "path": "value-report.html",
                    "size": 15,
                },
            ],
        },
    )

    sources = pass_through_sources_for_connection(
        {
            "id": "connection-3",
            "from": "feedback-eval",
            "fromPort": 0,
            "kind": "solid",
        },
        artifact,
    )

    assert [source["name"] for source in sources] == [
        "score.md",
        "value-report.html",
    ]
    assert all(source["round"] == 5 for source in sources)
    assert all(source["step"] == "feedback-eval" for source in sources)


def test_input_snapshot_uses_artifacts_from_active_legacy_pass_through(tmp_path):
    round_dir = step_round_dir(
        tmp_path,
        "flow",
        "task",
        "feedback-eval",
        5,
    )
    round_dir.mkdir(parents=True)
    (round_dir / "score.md").write_text("score")
    (round_dir / "value-report.html").write_text("<h1>report</h1>")
    write_round_manifest(
        artifacts_root=tmp_path,
        workflow_id="flow",
        task_id="task",
        step_key="feedback-eval",
        artifact_round=5,
        status="passed",
        eligible_for_downstream=True,
        outputs=[],
    )
    connection = {
        "id": "connection-3",
        "from": "feedback-eval",
        "fromPort": 0,
        "to": "intake",
        "toPort": 0,
        "kind": "solid",
    }
    step = Step(
        key="intake",
        label="方案设计",
        inputs=[{"name": "需求价值报告", "type": "html"}],
        incoming_connections=[connection],
    )

    snapshot = resolve_input_snapshot(
        step=step,
        artifacts_root=tmp_path,
        workflow_id="flow",
        task_id="task",
        routing_state={"active_edges": ["connection-3"]},
    )

    assert snapshot["ports"][0]["status"] == "ready"
    assert [source["name"] for source in snapshot["ports"][0]["sources"]] == [
        "score.md",
        "value-report.html",
    ]


def test_step_return_limit_overrides_default(tmp_path):
    step = Step(
        key="test",
        label="测试",
        outputs=[{"name": "Bug列表", "type": "md"}],
        max_return_rounds=1,
        outgoing_connections=[{
            "id": "feedback",
            "from": "test",
            "fromPort": 0,
            "to": "develop",
            "toPort": 0,
            "kind": "dashed",
        }],
    )
    round_path = tmp_path / "1"
    round_path.mkdir()
    artifact = ArtifactRound(
        round=1,
        path=round_path,
        manifest={
            "outputs": [{
                "port": 0,
                "name": "Bug列表",
                "path": "Bug列表.md",
                "size": 4,
                "nonempty": True,
            }],
        },
    )

    first = route_artifact_round(
        step=step,
        artifact_round=artifact,
        routing_state=empty_routing_state(),
    )
    second = route_artifact_round(
        step=step,
        artifact_round=artifact,
        routing_state=first.state,
    )

    assert len(first.feedback_edges) == 1
    assert len(second.exhausted_edges) == 1


@pytest.mark.anyio
async def test_new_upstream_round_replaces_recovered_input_pin(tmp_path):
    """A reworked producer must move downstream off the round pinned at recovery."""
    db = init_db(str(tmp_path / "workstep.db"))
    task = Task.create(
        id="refresh-input-round-task",
        title="刷新输入轮次",
        cwd=str(tmp_path),
        workflow_id="flow",
        created_at=1,
        updated_at=1,
    )
    run = WorkflowRun.create(
        id="refresh-input-round-run",
        task=task,
        status="running",
        workflow_schema_version=1,
        workflow_snapshot_json="{}",
        started_at=1,
    )
    connection = {
        "id": "write-to-review",
        "from": "write",
        "fromPort": 0,
        "to": "review",
        "toPort": 0,
        "kind": "solid",
    }
    write = Step(
        key="write",
        label="编写",
        outputs=[{"name": "初稿", "type": "md"}],
        outgoing_connections=[connection],
    )
    review = Step(
        key="review",
        label="审校",
        inputs=[{"name": "初稿", "type": "md"}],
        depends_on=["write"],
        incoming_connections=[connection],
    )
    runner = TaskRunner(
        EventBus(),
        input_rounds_by_step={"review": {"write": 2}},
    )
    try:
        await runner._artifact_routes.apply(
            task=task,
            step=write,
            scheduler=DAGScheduler([write, review]),
            workflow_run=run,
            artifacts_dir=tmp_path / "artifacts",
            artifact_round=3,
            manifest={
                "outputs": [{
                    "port": 0,
                    "name": "初稿",
                    "path": "初稿.md",
                    "size": 12,
                    "nonempty": True,
                }],
            },
            completed=set(),
            failed=set(),
        )

        assert runner._artifact_routes.input_rounds_for("review")["write"] == 3
    finally:
        db.close()


class ArtifactWritingEngine:
    def __init__(self, step: str, calls: dict[str, list[str]]):
        self.step = step
        self.calls = calls

    @property
    def supports_resume(self):
        return False

    async def spawn(self, prompt, cwd, **kwargs):
        self.calls[self.step].append(prompt)
        paths = [
            engine_output_path(path, cwd)
            for path in OUTPUT_PATH_RE.findall(prompt)
        ]
        if self.step == "develop":
            for path in paths:
                target = path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(
                    "API v1" if target.name == "API文档.md" else "实现完成",
                    encoding="utf-8",
                )
        elif self.step == "test":
            test_attempt = len(self.calls[self.step])
            wanted = "Bug列表.md" if test_attempt == 1 else "测试报告.md"
            target = next(path for path in paths if path.name == wanted)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("BUG-1" if test_attempt == 1 else "全部通过", encoding="utf-8")
        elif self.step == "publish":
            target = paths[0]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("交付完成", encoding="utf-8")
        else:
            for path in paths:
                target = path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(f"{self.step} output", encoding="utf-8")
        yield InternalEvent(
            type="agent_message_chunk",
            data={"content": {"text": f"{self.step} done"}},
        )

    async def stop(self):
        return None


@pytest.mark.anyio
async def test_root_global_output_routes_before_and_after_return_feedback(tmp_path, monkeypatch):
    db = init_db(str(tmp_path / "workstep.db"))
    task = Task.create(id="task", title="Develop and merge", cwd=str(tmp_path),
                       workflow_id="flow", created_at=1, updated_at=1)
    run = WorkflowRun.create(id="run", task=task, status="running",
                             workflow_schema_version=1, started_at=1)
    branch = {"name": "branchName", "type": "text", "global": True}
    workflow = {
        "nodes": [
            {"id": 1, "type": "develop", "engine": "root-artifact-test",
             "inputs": [{"name": "Request", "outputs": [branch]}], "outputs": [branch]},
            {"id": 2, "type": "merge", "engine": "merge-artifact-test",
             "inputs": [{"name": "branchName"}],
             "outputs": [{"name": "failure", "type": "md"}]},
        ],
        "connections": [
            {"from": 1, "to": 2},
            {"from": 2, "to": 1, "kind": "dashed"},
        ],
    }
    calls = {"develop": [], "merge": []}

    class MergeEngine(ArtifactWritingEngine):
        async def spawn(self, prompt, cwd, **kwargs):
            calls["merge"].append(prompt)
            if len(calls["merge"]) == 1:
                path, = OUTPUT_PATH_RE.findall(prompt)
                engine_output_path(path, cwd).write_text("Merge conflict", encoding="utf-8")
            yield InternalEvent("agent_message_chunk", {"content": {"text": "Merge checked"}})

    monkeypatch.setitem(ENGINE_REGISTRY, "root-artifact-test", lambda: ArtifactWritingEngine("develop", calls))
    monkeypatch.setitem(ENGINE_REGISTRY, "merge-artifact-test", lambda: MergeEngine("merge", calls))
    runner = TaskRunner(EventBus())
    root = tmp_path / "artifacts"
    try:
        await runner.run_pipeline(task, WorkflowDefinition.load(workflow).compile().to_steps_config(),
                                  root, workflow_run=run)

        shared = "artifacts/flow/task/develop/Global/branchName.txt"
        assert f"output path: `{shared}`" in calls["develop"][0]
        assert "Use the task title" in calls["develop"][0]
        assert Task.get_by_id(task.id).status == "completed"
        assert len(calls["develop"]) == len(calls["merge"]) == 2
        assert "merge/1/failure.md" in calls["develop"][1]
        for prompt in calls["merge"]:
            assert f"<inputs>\n- branchName: `{shared}`\n</inputs>" in prompt
        manifest = json.loads((root / "flow/task/develop/1/manifest.json").read_text())
        assert manifest["eligible_for_downstream"] is True
        assert [(entry["path"], entry["global"]) for entry in manifest["outputs"]] == [
            ("branchName.txt", True),
        ]
        assert json.loads(WorkflowRun.get_by_id(run.id).routing_state_json)["return_counts"] == {
            "connection-1": 1,
        }
    finally:
        await runner.close()
        db.close()


@pytest.mark.anyio
async def test_nonempty_feedback_output_reworks_target_before_forward_branch(tmp_path):
    db = init_db(str(tmp_path / "workstep.db"))
    task = Task.create(
        id="artifact-routing-task",
        title="研发任务",
        description="PRD：实现订单查询接口",
        cwd=str(tmp_path),
        workflow_id="flow",
        created_at=1,
        updated_at=1,
    )
    workflow = {
        "nodes": [
            {
                "id": 1,
                "type": "requirements",
                "title": "需求",
                "engine": "requirements-engine",
                "outputs": [{"name": "PRD", "type": "md"}],
            },
            {
                "id": 2,
                "type": "develop",
                "title": "开发",
                "engine": "develop-engine",
                "inputs": [{"name": "PRD"}, {"name": "Bug列表"}],
                "outputs": [
                    {"name": "API文档", "type": "md"},
                    {"name": "开发修复结果", "type": "md"},
                ],
            },
            {
                "id": 3,
                "type": "test",
                "title": "测试",
                "engine": "test-engine",
                "inputs": [{"name": "API文档"}, {"name": "开发修复结果"}],
                "outputs": [
                    {"name": "测试报告", "type": "md"},
                    {"name": "Bug列表", "type": "md"},
                ],
            },
            {
                "id": 4,
                "type": "publish",
                "title": "交付",
                "engine": "publish-engine",
                "inputs": [{"name": "测试报告"}],
                "outputs": [{"name": "成品", "type": "md"}],
            },
        ],
        "connections": [
            {"from": 1, "fromPort": 0, "to": 2, "toPort": 0, "kind": "solid"},
            {"from": 2, "fromPort": 0, "to": 3, "toPort": 0, "kind": "solid"},
            {"from": 2, "fromPort": 1, "to": 3, "toPort": 1, "kind": "solid"},
            {"from": 3, "fromPort": 0, "to": 4, "toPort": 0, "kind": "solid"},
            {"from": 3, "fromPort": 1, "to": 2, "toPort": 1, "kind": "dashed"},
        ],
    }
    run = WorkflowRun.create(
        id="artifact-routing-run",
        task=task,
        status="running",
        workflow_schema_version=1,
        workflow_snapshot_json="{}",
        started_at=1,
    )
    calls = {"requirements": [], "develop": [], "test": [], "publish": []}
    original = ENGINE_REGISTRY.copy()
    ENGINE_REGISTRY.update({
        "requirements-engine": lambda: ArtifactWritingEngine("requirements", calls),
        "develop-engine": lambda: ArtifactWritingEngine("develop", calls),
        "test-engine": lambda: ArtifactWritingEngine("test", calls),
        "publish-engine": lambda: ArtifactWritingEngine("publish", calls),
    })
    try:
        await TaskRunner(EventBus()).run_pipeline(
            task,
            WorkflowDefinition.load(workflow).compile().to_steps_config(),
            tmp_path / "artifacts",
            workflow_run=run,
        )

        assert Task.get_by_id(task.id).status == "completed"
        assert {row.step_key: row.status for row in TaskStep.select()} == {
            "requirements": "passed",
            "develop": "passed",
            "test": "passed",
            "publish": "passed",
        }
        attempts = {
            key: StepRun.select().where(
                (StepRun.run == run) & (StepRun.step_key == key)
            ).count()
            for key in ("requirements", "develop", "test", "publish")
        }
        assert attempts == {
            "requirements": 1, "develop": 2, "test": 2, "publish": 1,
        }
        assert "PRD：实现订单查询接口" in calls["develop"][1]
        assert "PRD.md" in calls["develop"][1]
        assert "Bug列表.md" in calls["develop"][1]
        assert "Execution reason:" not in calls["develop"][1]
        assert "<previous_outputs>" in calls["develop"][1]
        assert "测试报告.md" in calls["publish"][0]
        assert "Bug列表.md" not in calls["publish"][0]
        run = WorkflowRun.get_by_id(run.id)
        assert '"connection-4": 1' in run.routing_state_json
    finally:
        ENGINE_REGISTRY.clear()
        ENGINE_REGISTRY.update(original)
        db.close()


@pytest.mark.anyio
async def test_feedback_connection_stops_after_three_returns(tmp_path):
    db = init_db(str(tmp_path / "workstep.db"))
    task = Task.create(
        id="return-limit-task",
        title="返工上限",
        cwd=str(tmp_path),
        workflow_id="flow",
        created_at=1,
        updated_at=1,
    )
    workflow = {
        "nodes": [
            {
                "id": 1, "type": "develop", "title": "开发",
                "engine": "develop-engine",
                "outputs": [{"name": "修复结果", "type": "md"}],
            },
            {
                "id": 2, "type": "test", "title": "测试",
                "engine": "always-feedback-engine",
                "inputs": [{"name": "修复结果"}],
                "outputs": [{"name": "Bug列表", "type": "md"}],
            },
        ],
        "connections": [
            {"from": 1, "fromPort": 0, "to": 2, "toPort": 0, "kind": "solid"},
            {"from": 2, "fromPort": 0, "to": 1, "toPort": 0, "kind": "dashed"},
        ],
    }
    run = WorkflowRun.create(
        id="return-limit-run",
        task=task,
        status="running",
        workflow_schema_version=1,
        workflow_snapshot_json="{}",
        started_at=1,
    )
    calls = {"develop": [], "test": []}

    class AlwaysFeedbackEngine(ArtifactWritingEngine):
        async def spawn(self, prompt, cwd, **kwargs):
            self.calls[self.step].append(prompt)
            target = engine_output_path(OUTPUT_PATH_RE.findall(prompt)[0], cwd)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("仍有缺陷", encoding="utf-8")
            yield InternalEvent(
                type="agent_message_chunk",
                data={"content": {"text": "test done"}},
            )

    original = ENGINE_REGISTRY.copy()
    ENGINE_REGISTRY.update({
        "develop-engine": lambda: ArtifactWritingEngine("develop", calls),
        "always-feedback-engine": lambda: AlwaysFeedbackEngine("test", calls),
    })
    try:
        await TaskRunner(EventBus()).run_pipeline(
            task,
            WorkflowDefinition.load(workflow).compile().to_steps_config(),
            tmp_path / "artifacts",
            workflow_run=run,
        )

        assert Task.get_by_id(task.id).status == "failed"
        assert Task.get_by_id(task.id).status_reason == "step_failed"
        test_step = TaskStep.get(
            (TaskStep.task == task) & (TaskStep.step_key == "test")
        )
        assert test_step.status == "failed"
        assert '3 times' in test_step.error
        assert len(calls["develop"]) == 4
        assert len(calls["test"]) == 4
        run = WorkflowRun.get_by_id(run.id)
        assert '"connection-1": 3' in run.routing_state_json
    finally:
        ENGINE_REGISTRY.clear()
        ENGINE_REGISTRY.update(original)
        db.close()


@pytest.mark.anyio
async def test_review_rejection_cannot_bypass_artifact_feedback_route(tmp_path):
    """Canvas feedback waits for an approved artifact; review rejection retries locally."""
    import json
    from pathlib import Path

    db = init_db(str(tmp_path / "workstep.db"))
    task = Task.create(
        id="review-before-route-task",
        title="审核与返回解耦",
        cwd=str(tmp_path),
        workflow_id="flow",
        created_at=1,
        updated_at=1,
    )
    workflow = {
        "nodes": [
            {
                "id": 1, "type": "develop", "title": "开发",
                "engine": "develop-engine",
                "outputs": [{"name": "修复结果", "type": "md"}],
            },
            {
                "id": 2, "type": "test", "title": "测试",
                "engine": "test-engine",
                "inputs": [{"name": "修复结果"}],
                "outputs": [
                    {"name": "测试报告", "type": "md"},
                    {"name": "Bug列表", "type": "md"},
                ],
                "review": {
                    "mode": "auto", "auto": True, "maxRetries": 1,
                    "engine": "review-engine", "prompt": "检查测试产物",
                },
            },
        ],
        "connections": [
            {"from": 1, "fromPort": 0, "to": 2, "toPort": 0},
            {
                "from": 2, "fromPort": 1, "to": 1, "toPort": 0,
                "kind": "dashed",
            },
        ],
    }
    run = WorkflowRun.create(
        id="review-before-route-run",
        task=task,
        status="running",
        workflow_schema_version=1,
        workflow_snapshot_json="{}",
        started_at=1,
    )
    calls = {"develop": [], "test": [], "review": []}

    class TestThenPassEngine(ArtifactWritingEngine):
        async def spawn(self, prompt, cwd, **kwargs):
            self.calls[self.step].append(prompt)
            wanted = "Bug列表.md" if len(self.calls[self.step]) <= 2 else "测试报告.md"
            target = next(
                engine_output_path(value, cwd)
                for value in OUTPUT_PATH_RE.findall(prompt)
                if Path(value).name == wanted
            )
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("非空", encoding="utf-8")
            yield InternalEvent(
                type="agent_message_chunk",
                data={"content": {"text": "test done"}},
            )

    class RejectOnceReviewEngine(ArtifactWritingEngine):
        async def spawn(self, prompt, cwd, **kwargs):
            self.calls[self.step].append(prompt)
            passed = len(self.calls[self.step]) > 1
            yield InternalEvent(
                type="agent_message_chunk",
                data={"content": {"text": json.dumps({
                    "passed": passed,
                    "score": 90 if passed else 40,
                    "summary": "通过" if passed else "测试产物需重试",
                    "issues": [] if passed else [{
                        "severity": "error",
                        "category": "quality",
                        "description": "格式不完整",
                        "suggestion": "重新生成",
                    }],
                }, ensure_ascii=False)}},
            )

    original = ENGINE_REGISTRY.copy()
    ENGINE_REGISTRY.update({
        "develop-engine": lambda: ArtifactWritingEngine("develop", calls),
        "test-engine": lambda: TestThenPassEngine("test", calls),
        "review-engine": lambda: RejectOnceReviewEngine("review", calls),
    })
    try:
        await TaskRunner(EventBus()).run_pipeline(
            task,
            WorkflowDefinition.load(workflow).compile().to_steps_config(),
            tmp_path / "artifacts",
            workflow_run=run,
        )

        assert Task.get_by_id(task.id).status == "completed"
        assert len(calls["develop"]) == 2
        assert len(calls["test"]) == 3
        assert len(calls["review"]) == 3
        run = WorkflowRun.get_by_id(run.id)
        assert '"connection-1": 1' in run.routing_state_json
    finally:
        ENGINE_REGISTRY.clear()
        ENGINE_REGISTRY.update(original)
        db.close()


@pytest.mark.anyio
async def test_missing_output_skips_only_its_connected_branch(tmp_path):
    db = init_db(str(tmp_path / "workstep.db"))
    task = Task.create(
        id="branch-routing-task",
        title="分支路由",
        cwd=str(tmp_path),
        workflow_id="flow",
        created_at=1,
        updated_at=1,
    )
    workflow = {
        "nodes": [
            {
                "id": 1, "type": "choose", "title": "选择",
                "engine": "choose-engine",
                "outputs": [
                    {"name": "路径A", "type": "md"},
                    {"name": "路径B", "type": "md"},
                ],
            },
            {
                "id": 2, "type": "branch_a", "title": "A",
                "engine": "branch-a-engine",
                "inputs": [{"name": "路径A"}],
                "outputs": [{"name": "结果A", "type": "md"}],
            },
            {
                "id": 3, "type": "branch_b", "title": "B",
                "engine": "branch-b-engine",
                "inputs": [{"name": "路径B"}],
                "outputs": [{"name": "结果B", "type": "md"}],
            },
        ],
        "connections": [
            {"from": 1, "fromPort": 0, "to": 2, "toPort": 0},
            {"from": 1, "fromPort": 1, "to": 3, "toPort": 0},
        ],
    }
    run = WorkflowRun.create(
        id="branch-routing-run",
        task=task,
        status="running",
        workflow_schema_version=1,
        workflow_snapshot_json="{}",
        started_at=1,
    )
    calls = {"choose": [], "branch_a": [], "branch_b": []}

    class FirstOutputOnlyEngine(ArtifactWritingEngine):
        async def spawn(self, prompt, cwd, **kwargs):
            self.calls[self.step].append(prompt)
            target = engine_output_path(OUTPUT_PATH_RE.findall(prompt)[0], cwd)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("选择 A", encoding="utf-8")
            yield InternalEvent(
                type="agent_message_chunk",
                data={"content": {"text": "choose done"}},
            )

    original = ENGINE_REGISTRY.copy()
    ENGINE_REGISTRY.update({
        "choose-engine": lambda: FirstOutputOnlyEngine("choose", calls),
        "branch-a-engine": lambda: ArtifactWritingEngine("branch_a", calls),
        "branch-b-engine": lambda: ArtifactWritingEngine("branch_b", calls),
    })
    try:
        await TaskRunner(EventBus()).run_pipeline(
            task,
            WorkflowDefinition.load(workflow).compile().to_steps_config(),
            tmp_path / "artifacts",
            workflow_run=run,
        )

        assert Task.get_by_id(task.id).status == "completed"
        statuses = {row.step_key: row.status for row in TaskStep.select()}
        assert statuses == {
            "choose": "passed",
            "branch_a": "passed",
            "branch_b": "skipped",
        }
        assert len(calls["branch_a"]) == 1
        assert calls["branch_b"] == []
    finally:
        ENGINE_REGISTRY.clear()
        ENGINE_REGISTRY.update(original)
        db.close()


@pytest.mark.anyio
async def test_missing_only_forward_output_fails_required_downstream(tmp_path):
    db = init_db(str(tmp_path / "workstep.db"))
    task = Task.create(
        id="required-routing-task",
        title="必需产物路由",
        cwd=str(tmp_path),
        workflow_id="flow",
        created_at=1,
        updated_at=1,
    )
    workflow = {
        "nodes": [
            {
                "id": 1, "type": "source", "title": "来源",
                "engine": "empty-source-engine",
                "outputs": [{"name": "必需产物", "type": "md"}],
            },
            {
                "id": 2, "type": "target", "title": "下游",
                "engine": "target-engine",
                "inputs": [{"name": "必需产物"}],
                "outputs": [{"name": "结果", "type": "md"}],
            },
        ],
        "connections": [
            {"from": 1, "fromPort": 0, "to": 2, "toPort": 0},
        ],
    }
    run = WorkflowRun.create(
        id="required-routing-run",
        task=task,
        status="running",
        workflow_schema_version=1,
        workflow_snapshot_json="{}",
        started_at=1,
    )
    calls = {"source": [], "target": []}

    class EmptyOutputEngine(ArtifactWritingEngine):
        async def spawn(self, prompt, cwd, **kwargs):
            self.calls[self.step].append(prompt)
            yield InternalEvent(
                type="agent_message_chunk",
                data={"content": {"text": "没有生成产物"}},
            )

    original = ENGINE_REGISTRY.copy()
    ENGINE_REGISTRY.update({
        "empty-source-engine": lambda: EmptyOutputEngine("source", calls),
        "target-engine": lambda: ArtifactWritingEngine("target", calls),
    })
    try:
        await TaskRunner(EventBus()).run_pipeline(
            task,
            WorkflowDefinition.load(workflow).compile().to_steps_config(),
            tmp_path / "artifacts",
            workflow_run=run,
        )

        assert Task.get_by_id(task.id).status == "failed"
        assert Task.get_by_id(task.id).status_reason == "step_failed"
        assert TaskStep.get_by_id((task.id, "source")).status == "passed"
        target = TaskStep.get_by_id((task.id, "target"))
        assert target.status == "failed"
        assert "缺少必需" in target.error
        assert calls["target"] == []
    finally:
        ENGINE_REGISTRY.clear()
        ENGINE_REGISTRY.update(original)
        db.close()


@pytest.mark.anyio
async def test_manual_approval_routes_the_approved_artifact_port(tmp_path):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from models import ReviewRun
    from services.workflow_runtime import WorkflowRuntime

    db = init_db(str(tmp_path / "workstep.db"))
    task = Task.create(
        id="manual-route-task",
        title="人工审核路由",
        cwd=str(tmp_path),
        created_at=1,
        updated_at=1,
    )
    workflow = {
        "nodes": [
            {
                "id": 1, "type": "source", "title": "来源",
                "engine": "source-engine",
                "outputs": [{"name": "有效产物", "type": "md"}],
                "review": {"mode": "manual", "auto": False, "maxRetries": 1},
            },
            {
                "id": 2, "type": "target", "title": "下游",
                "engine": "target-engine",
                "inputs": [{"name": "有效产物"}],
                "outputs": [{"name": "结果", "type": "md"}],
            },
        ],
        "connections": [
            {"from": 1, "fromPort": 0, "to": 2, "toPort": 0},
        ],
    }
    project = SimpleNamespace(
        id="manual-route-project",
        path=tmp_path,
        workstep_dir=tmp_path / ".workstep",
        steps=workflow,
    )

    class ProjectManagerStub:
        def activate_project_by_id(self, project_id):
            assert project_id == project.id
            return nullcontext(project)

    calls = {"source": [], "target": []}
    original = ENGINE_REGISTRY.copy()
    ENGINE_REGISTRY.update({
        "source-engine": lambda: ArtifactWritingEngine("source", calls),
        "target-engine": lambda: ArtifactWritingEngine("target", calls),
    })
    runtime = WorkflowRuntime(EventBus(), ProjectManagerStub())
    try:
        first = await runtime.start(project.id, task.id, "")
        await runtime.wait(first)
        review = ReviewRun.get(ReviewRun.task == task)
        assert review.status == "pending"
        assert calls["target"] == []

        # Editing the workflow while manual review is pending must affect the
        # resumed downstream stage; the run's legacy snapshot is not used.
        project.steps["nodes"][1]["prompt"] = "LATEST TARGET REQUIREMENT"

        resumed = await runtime.decide_review(
            project.id,
            task.id,
            "source",
            review.id,
            "approve",
        )
        await runtime.wait(resumed)

        assert Task.get_by_id(task.id).status == "completed"
        assert len(calls["target"]) == 1
        assert "有效产物.md" in calls["target"][0]
        assert "LATEST TARGET REQUIREMENT" in calls["target"][0]
    finally:
        await runtime.shutdown()
        ENGINE_REGISTRY.clear()
        ENGINE_REGISTRY.update(original)
        db.close()


@pytest.mark.anyio
async def test_manual_approval_with_empty_output_fails_required_downstream(tmp_path):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from models import ReviewRun
    from services.workflow_runtime import WorkflowRuntime

    db = init_db(str(tmp_path / "workstep.db"))
    task = Task.create(
        id="manual-empty-route-task",
        title="人工审核空产物",
        cwd=str(tmp_path),
        created_at=1,
        updated_at=1,
    )
    workflow = {
        "nodes": [
            {
                "id": 1, "type": "source", "title": "来源",
                "engine": "empty-source-engine",
                "outputs": [{"name": "必需产物", "type": "md"}],
                "review": {"mode": "manual", "auto": False, "maxRetries": 1},
            },
            {
                "id": 2, "type": "target", "title": "下游",
                "engine": "target-engine",
                "inputs": [{"name": "必需产物"}],
                "outputs": [{"name": "结果", "type": "md"}],
            },
        ],
        "connections": [
            {"from": 1, "fromPort": 0, "to": 2, "toPort": 0},
        ],
    }
    project = SimpleNamespace(
        id="manual-empty-route-project",
        path=tmp_path,
        workstep_dir=tmp_path / ".workstep",
        steps=workflow,
    )

    class ProjectManagerStub:
        def activate_project_by_id(self, project_id):
            assert project_id == project.id
            return nullcontext(project)

    calls = {"source": [], "target": []}

    class EmptyOutputEngine(ArtifactWritingEngine):
        async def spawn(self, prompt, cwd, **kwargs):
            self.calls[self.step].append(prompt)
            yield InternalEvent(
                type="agent_message_chunk",
                data={"content": {"text": "没有生成产物"}},
            )

    original = ENGINE_REGISTRY.copy()
    ENGINE_REGISTRY.update({
        "empty-source-engine": lambda: EmptyOutputEngine("source", calls),
        "target-engine": lambda: ArtifactWritingEngine("target", calls),
    })
    runtime = WorkflowRuntime(EventBus(), ProjectManagerStub())
    try:
        first = await runtime.start(project.id, task.id, "")
        await runtime.wait(first)
        review = ReviewRun.get(ReviewRun.task == task)
        assert review.status == "pending"

        resumed = await runtime.decide_review(
            project.id,
            task.id,
            "source",
            review.id,
            "approve",
        )
        await runtime.wait(resumed)

        review = ReviewRun.get_by_id(review.id)
        assert review.status == "passed"
        assert review.decision == "approve"
        assert TaskStep.get_by_id((task.id, "source")).status == "passed"
        target_step = TaskStep.get_by_id((task.id, "target"))
        assert target_step.status == "failed"
        assert "缺少必需的上游产物" in target_step.error
        assert Task.get_by_id(task.id).status == "failed"
        assert Task.get_by_id(task.id).status_reason == "step_failed"
        assert calls["target"] == []
    finally:
        await runtime.shutdown()
        ENGINE_REGISTRY.clear()
        ENGINE_REGISTRY.update(original)
        db.close()


@pytest.mark.anyio
async def test_manual_approval_of_feedback_artifact_resumes_target_rework(tmp_path):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from models import ReviewRun
    from services.workflow_runtime import WorkflowRuntime

    db = init_db(str(tmp_path / "workstep.db"))
    task = Task.create(
        id="manual-feedback-task",
        title="人工审核返回产物",
        description="PRD：修复订单接口",
        cwd=str(tmp_path),
        workflow_id="flow",
        created_at=1,
        updated_at=1,
    )
    workflow = {
        "nodes": [
            {
                "id": 1, "type": "develop", "title": "开发",
                "engine": "develop-engine",
                "inputs": [{"name": "PRD"}, {"name": "Bug列表"}],
                "outputs": [{"name": "修复结果", "type": "md"}],
            },
            {
                "id": 2, "type": "test", "title": "测试",
                "engine": "test-engine",
                "inputs": [{"name": "修复结果"}],
                "outputs": [
                    {"name": "测试报告", "type": "md"},
                    {"name": "Bug列表", "type": "md"},
                ],
                "review": {"mode": "manual", "auto": False, "maxRetries": 1},
            },
            {
                "id": 3, "type": "publish", "title": "交付",
                "engine": "publish-engine",
                "inputs": [{"name": "测试报告"}],
                "outputs": [{"name": "成品", "type": "md"}],
            },
        ],
        "connections": [
            {"from": 1, "fromPort": 0, "to": 2, "toPort": 0},
            {"from": 2, "fromPort": 0, "to": 3, "toPort": 0},
            {
                "from": 2, "fromPort": 1, "to": 1, "toPort": 1,
                "kind": "dashed",
            },
        ],
    }
    project = SimpleNamespace(
        id="manual-feedback-project",
        path=tmp_path,
        workstep_dir=tmp_path / ".workstep",
        steps=workflow,
        workflow_by_id=(
            lambda workflow_id: {"steps": workflow}
            if workflow_id == "flow" else None
        ),
    )

    class ProjectManagerStub:
        def activate_project_by_id(self, project_id):
            assert project_id == project.id
            return nullcontext(project)

    calls = {"develop": [], "test": [], "publish": []}
    original = ENGINE_REGISTRY.copy()
    ENGINE_REGISTRY.update({
        "develop-engine": lambda: ArtifactWritingEngine("develop", calls),
        "test-engine": lambda: ArtifactWritingEngine("test", calls),
        "publish-engine": lambda: ArtifactWritingEngine("publish", calls),
    })
    runtime = WorkflowRuntime(EventBus(), ProjectManagerStub())
    try:
        first = await runtime.start(project.id, task.id, "")
        await runtime.wait(first)
        first_review = (
            ReviewRun.select()
            .where((ReviewRun.task == task) & (ReviewRun.status == "pending"))
            .get()
        )

        # A later restart may scope execution to the verifier while its
        # feedback still targets an upstream producer outside that scope.
        run = WorkflowRun.get_by_id(first_review.workflow_run_id)
        state = json.loads(run.routing_state_json or "{}")
        state["entry_step_key"] = "test"
        state["execution_scope"] = ["test", "publish"]
        run.routing_state_json = json.dumps(state)
        run.save(only=[WorkflowRun.routing_state_json])

        resumed = await runtime.decide_review(
            project.id,
            task.id,
            "test",
            first_review.id,
            "approve",
        )
        await runtime.wait(resumed)

        assert len(calls["develop"]) == 2
        assert len(calls["test"]) == 2
        assert "Bug列表.md" in calls["develop"][1]
        assert "Execution reason:" not in calls["develop"][1]
        assert "<previous_outputs>" in calls["develop"][1]
        second_review = (
            ReviewRun.select()
            .where((ReviewRun.task == task) & (ReviewRun.status == "pending"))
            .get()
        )
        assert second_review.id != first_review.id

        finished = await runtime.decide_review(
            project.id,
            task.id,
            "test",
            second_review.id,
            "approve",
        )
        await runtime.wait(finished)

        assert Task.get_by_id(task.id).status == "completed"
        assert len(calls["publish"]) == 1
    finally:
        await runtime.shutdown()
        ENGINE_REGISTRY.clear()
        ENGINE_REGISTRY.update(original)
        db.close()


@pytest.mark.anyio
@pytest.mark.parametrize("input_case,feedback_targets", [
    ("complete", ("frontend", "backend")),
    ("complete", ("frontend",)),
    ("complete", ("backend",)),
    ("missing_with_baseline", ("frontend", "backend")),
    ("missing_without_baseline", ("frontend", "backend")),
    ("missing_reworked_output", ("frontend", "backend")),
])
async def test_manual_approval_reworks_both_feedback_targets_outside_saved_scope(
    tmp_path, input_case, feedback_targets, monkeypatch,
):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from models import ReviewRun
    from services.workflow_runtime import WorkflowRuntime

    db = init_db(str(tmp_path / "workstep.db"))
    task = Task.create(
        id="two-feedback-targets",
        title="前后端返工",
        cwd=str(tmp_path),
        workflow_id="flow",
        created_at=1,
        updated_at=1,
    )
    workflow = {
        "nodes": [
            {"id": 4, "type": "req", "title": "需求", "engine": "req-engine",
             "outputs": [{"name": "PRD", "type": "md"},
                         {"name": "SPEC", "type": "md"}]},
            {"id": 1, "type": "frontend", "title": "前端开发",
             "engine": "frontend-engine", "outputs": [{"name": "前端结果", "type": "md"}],
             "inputs": [{"name": "需求"}, {"name": "前端 BUG"}]},
            {"id": 2, "type": "backend", "title": "后端开发",
             "engine": "backend-engine", "outputs": [{"name": "后端结果", "type": "md"}],
             "inputs": [{"name": "需求"}, {"name": "后端 BUG"}]},
            {"id": 3, "type": "test", "title": "测试", "engine": "test-engine",
             "inputs": [{"name": "前端结果"}, {"name": "后端结果"}],
             "outputs": [
                 {"name": "测试报告", "type": "md"},
                 {"name": "前端BUG列表", "type": "md"},
                 {"name": "后端BUG列表", "type": "md"},
             ],
             "review": {"mode": "manual", "auto": False}},
        ],
        "connections": [
            {"from": 4, "fromPort": 0, "to": 1, "toPort": 0},
            {"from": 4, "fromPort": 1, "to": 1, "toPort": 0},
            {"from": 4, "fromPort": 1, "to": 2, "toPort": 0},
            {"from": 2, "fromPort": 0, "to": 1, "toPort": 0},
            {"from": 1, "fromPort": 0, "to": 3, "toPort": 0},
            {"from": 2, "fromPort": 0, "to": 3, "toPort": 1},
            {"from": 3, "fromPort": 1, "to": 1, "toPort": 1, "kind": "dashed"},
            {"from": 3, "fromPort": 2, "to": 2, "toPort": 1, "kind": "dashed"},
        ],
    }
    project = SimpleNamespace(
        id="two-feedback-project", path=tmp_path,
        workstep_dir=tmp_path / ".workstep", steps=workflow,
        workflow_by_id=lambda workflow_id: {"steps": workflow},
    )

    class ProjectManagerStub:
        def activate_project_by_id(self, project_id):
            assert project_id == project.id
            return nullcontext(project)

    calls = {"req": [], "frontend": [], "backend": [], "test": []}

    class TwoFeedbackEngine(ArtifactWritingEngine):
        async def spawn(self, prompt, cwd, **kwargs):
            self.calls["test"].append(prompt)
            wanted = (
                {f"{'前端' if key == 'frontend' else '后端'}BUG列表.md"
                 for key in feedback_targets}
                if len(self.calls["test"]) == 1 else {"测试报告.md"}
            )
            for value in OUTPUT_PATH_RE.findall(prompt):
                path = engine_output_path(value, cwd)
                if path.name in wanted:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("测试结果", encoding="utf-8")
            yield InternalEvent(
                type="agent_message_chunk",
                data={"content": {"text": "test done"}},
            )

    class BackendRepairEngine(ArtifactWritingEngine):
        async def spawn(self, prompt, cwd, **kwargs):
            if input_case == "missing_reworked_output" and self.calls["backend"]:
                self.calls["backend"].append(prompt)
                yield InternalEvent(
                    type="agent_message_chunk",
                    data={"content": {"text": "output omitted"}},
                )
                return
            async for event in super().spawn(prompt, cwd, **kwargs):
                yield event

    original = ENGINE_REGISTRY.copy()
    ENGINE_REGISTRY.update({
        "req-engine": lambda: ArtifactWritingEngine("req", calls),
        "frontend-engine": lambda: ArtifactWritingEngine("frontend", calls),
        "backend-engine": lambda: BackendRepairEngine("backend", calls),
        "test-engine": lambda: TwoFeedbackEngine("test", calls),
    })
    bus = EventBus()
    notifications = bus.subscribe()
    runtime = WorkflowRuntime(bus, ProjectManagerStub())
    try:
        first = await runtime.start(project.id, task.id, "")
        await runtime.wait(first)
        review = ReviewRun.get(
            (ReviewRun.task == task) & (ReviewRun.status == "pending")
        )
        run = WorkflowRun.get_by_id(review.workflow_run_id)
        state = json.loads(run.routing_state_json or "{}")
        state["entry_step_key"] = "test"
        state["execution_scope"] = ["test"]
        run.routing_state_json = json.dumps(state)
        run.save(only=[WorkflowRun.routing_state_json])

        if input_case in {"missing_with_baseline", "missing_without_baseline"}:
            req_dir = step_round_dir(
                project.workstep_dir / "artifacts", "flow", task.id, "req", 1,
            )
            (req_dir / "SPEC.md").unlink()
            write_round_manifest(
                artifacts_root=project.workstep_dir / "artifacts",
                workflow_id="flow", task_id=task.id, step_key="req",
                artifact_round=1, status="passed", eligible_for_downstream=True,
                outputs=workflow["nodes"][0]["outputs"],
            )
            state["active_edges"] = [
                edge for edge in state["active_edges"]
                if edge not in {"connection-1", "connection-2"}
            ]
            run.routing_state_json = json.dumps(state)
            run.save(only=[WorkflowRun.routing_state_json])
            if input_case == "missing_without_baseline":
                for target in ("frontend", "backend"):
                    baseline = step_round_dir(
                        project.workstep_dir / "artifacts", "flow", task.id,
                        target, 1,
                    ) / "manifest.json"
                    manifest = json.loads(baseline.read_text())
                    manifest["eligible_for_downstream"] = False
                    baseline.write_text(json.dumps(manifest))

        if input_case == "missing_reworked_output":
            import asyncio
            import threading
            import time

            failing = threading.Event()
            original_save = TaskStep.save

            def slow_failure_save(row, *args, **kwargs):
                if row.status == "failed":
                    failing.set()
                    time.sleep(0.2)
                return original_save(row, *args, **kwargs)

            monkeypatch.setattr(TaskStep, "save", slow_failure_save)
        resumed = await runtime.decide_review(
            project.id, task.id, "test", review.id, "approve"
        )
        if input_case == "missing_reworked_output":
            assert await asyncio.wait_for(asyncio.to_thread(failing.wait), 2)
            await asyncio.wait_for(asyncio.sleep(0.01), 0.1)
        await runtime.wait(resumed)

        state = json.loads(WorkflowRun.get_by_id(run.id).routing_state_json)
        expected_scope = {"frontend", "test"}
        if "backend" in feedback_targets:
            expected_scope.add("backend")
        assert set(state["execution_scope"]) == expected_scope
        assert len(calls["req"]) == 1
        events = []
        while not notifications.empty():
            events.append(notifications.get_nowait())
        rework_events = [event for event in events
                         if event.get("name") == "workstep.status"
                         and event.get("value", {}).get("status") == "rework"]
        assert {event["step_key"] for event in rework_events} == set(feedback_targets)
        assert any(event.get("name") == "workstep.step_return" for event in events)
        if input_case == "missing_reworked_output":
            assert len(calls["backend"]) == 2
            assert len(calls["frontend"]) == len(calls["test"]) == 1
            assert Task.get_by_id(task.id).status == "failed"
            assert Task.get_by_id(task.id).status_reason == "step_failed"
            assert TaskStep.get(
                (TaskStep.task == task) & (TaskStep.step_key == "frontend")
            ).status == "failed"
            waiting_test = TaskStep.get(
                (TaskStep.task == task) & (TaskStep.step_key == "test")
            )
            assert waiting_test.status == "failed"
            assert "前端开发" in waiting_test.error
            return

        assert len(calls["frontend"]) == 2
        assert len(calls["backend"]) == (2 if "backend" in feedback_targets else 1)
        assert len(calls["test"]) == 2
        if "frontend" in feedback_targets:
            assert "前端BUG列表.md" in calls["frontend"][1]
        if "backend" in feedback_targets:
            assert "后端BUG列表.md" in calls["backend"][1]
        if input_case == "missing_with_baseline":
            assert "SPEC.md" not in calls["backend"][1]
            assert "<previous_outputs>" in calls["backend"][1]
            assert "后端结果.md" in calls["frontend"][1]
        frontend_runs = list(StepRun.select().where(
            (StepRun.run == run) & (StepRun.step_key == "frontend")
        ).order_by(StepRun.attempt))
        backend_runs = list(StepRun.select().where(
            (StepRun.run == run) & (StepRun.step_key == "backend")
        ).order_by(StepRun.attempt))
        assert backend_runs[-1].ended_at <= frontend_runs[-1].started_at
    finally:
        await runtime.shutdown()
        ENGINE_REGISTRY.clear()
        ENGINE_REGISTRY.update(original)
        db.close()


@pytest.mark.anyio
@pytest.mark.parametrize('manual', [False, True])
async def test_forward_and_feedback_outputs_in_same_round_pause_as_conflict(tmp_path, manual):
    db = init_db(str(tmp_path / "workstep.db"))
    task = Task.create(
        id="route-conflict-task",
        title="路由冲突",
        cwd=str(tmp_path),
        workflow_id="flow",
        created_at=1,
        updated_at=1,
    )
    workflow = {
        "nodes": [
            {
                "id": 1, "type": "develop", "title": "开发",
                "engine": "develop-engine",
                "outputs": [{"name": "开发结果", "type": "md"}],
            },
            {
                "id": 2, "type": "test", "title": "测试",
                "engine": "both-outputs-engine",
                "review": {"mode": "manual" if manual else "skip", "auto": False},
                "inputs": [{"name": "开发结果"}],
                "outputs": [
                    {"name": "测试报告", "type": "md"},
                    {"name": "Bug列表", "type": "md"},
                ],
            },
            {
                "id": 3, "type": "publish", "title": "交付",
                "engine": "publish-engine",
                "inputs": [{"name": "测试报告"}],
            },
        ],
        "connections": [
            {"from": 1, "fromPort": 0, "to": 2, "toPort": 0},
            {"from": 2, "fromPort": 0, "to": 3, "toPort": 0},
            {"from": 2, "fromPort": 1, "to": 1, "toPort": 0, "kind": "dashed"},
        ],
    }
    run = WorkflowRun.create(
        id="route-conflict-run",
        task=task,
        status="running",
        workflow_schema_version=1,
        workflow_snapshot_json="{}",
        started_at=1,
    )
    task.active_workflow_run_id = run.id
    task.save()
    calls = {"develop": [], "test": [], "publish": []}

    class BothOutputsEngine(ArtifactWritingEngine):
        async def spawn(self, prompt, cwd, **kwargs):
            self.calls[self.step].append(prompt)
            for value in OUTPUT_PATH_RE.findall(prompt):
                target = engine_output_path(value, cwd)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("非空", encoding="utf-8")
            yield InternalEvent(
                type="agent_message_chunk",
                data={"content": {"text": "test done"}},
            )

    original = ENGINE_REGISTRY.copy()
    ENGINE_REGISTRY.update({
        "develop-engine": lambda: ArtifactWritingEngine("develop", calls),
        "both-outputs-engine": lambda: BothOutputsEngine("test", calls),
        "publish-engine": lambda: ArtifactWritingEngine("publish", calls),
    })
    try:
        await TaskRunner(EventBus()).run_pipeline(
            task,
            WorkflowDefinition.load(workflow).compile().to_steps_config(),
            tmp_path / "artifacts",
            workflow_run=run,
        )

        if manual:
            from types import SimpleNamespace
            from models import ReviewRun
            from services.review_decision import persist_review_decision
            notifications = []
            review = ReviewRun.get((ReviewRun.task == task) & (ReviewRun.step_key == 'test'))
            assert Task.get_by_id(task.id).status == 'waiting'
            result = persist_review_decision(
                SimpleNamespace(id='conflict-project', path=tmp_path, workstep_dir=tmp_path),
                task.id, 'test', review.id, 'approve', None, {}, None,
                active_runners={}, instance_id='test-instance',
                current_workflow_steps=lambda _project, _task: workflow,
                notifications=notifications,
            )
            assert result is None
            assert WorkflowRun.get_by_id(run.id).status == 'failed'
            assert any(event.get('type') == 'task_lifecycle' and event['data']['event'] == 'failed'
                       for event in notifications)
        assert Task.get_by_id(task.id).status == "failed"
        assert Task.get_by_id(task.id).status_reason == ('workflow_blocked' if manual else 'step_failed')
        test_step = TaskStep.get(
            (TaskStep.task == task) & (TaskStep.step_key == "test")
        )
        assert test_step.status == "failed"
        assert 'routing conflict' in test_step.error
        assert len(calls["develop"]) == 1
        assert len(calls["test"]) == 1
        assert calls["publish"] == []
    finally:
        ENGINE_REGISTRY.clear()
        ENGINE_REGISTRY.update(original)
        db.close()
