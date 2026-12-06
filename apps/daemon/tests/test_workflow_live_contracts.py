"""The live acceptance oracle must reject missing context and lost user events."""

import asyncio
import json
import threading
import time

import pytest

from scripts.workflow_live_contracts import check_receipt, check_user_delivery, check_session_transition


@pytest.mark.asyncio
async def test_resource_cleanup_is_planned_after_workflow_scenarios(capsys):
    from scripts.check_workflow_live import main, parser

    args = parser().parse_args([
        "--scenario", "resource_cleanup", "--scenario", "stop_generation",
        "--scenario", "resource_cleanup", "--scenario", "sustained_tasks",
    ])
    assert await main(args) == 0
    assert json.loads(capsys.readouterr().out)["scenarios"] == [
        "stop_generation", "sustained_tasks", "resource_cleanup",
    ]

def test_full_inventory_does_not_hide_unimplemented_or_excluded_cases():
    from scripts.workflow_live_matrix import GROUPS, case_inventory
    assert len(GROUPS) == 28
    cases = case_inventory([{"name": "context_bootstrap", "status": "passed"}], excluded=["26.02"])
    assert len({row["id"] for row in cases}) == len(cases) == 175
    assert next(row for row in cases if row["id"] == "02.01")["status"] == "passed"
    assert next(row for row in cases if row["id"] == "21.03")["status"] == "not_run"
    from scripts.workflow_live_scenarios import scenarios

    assert "channel_review_trigger" in scenarios
    assert next(row for row in cases if row["id"] == "26.02")["status"] == "excluded"
    included = case_inventory([{"name": "channel_review_trigger", "status": "passed"}])
    assert next(row for row in included if row["id"] == "26.02")["status"] == "passed"


def test_same_model_provider_case_requires_distinct_provider_records():
    from scripts.workflow_live_scenarios import scenarios
    from scripts.workflow_live_matrix import COVERAGE

    assert "provider_record_changes" in scenarios
    assert "05.04" not in COVERAGE["provider_switch"]
    assert "05.04" in COVERAGE["provider_record_changes"]


@pytest.mark.anyio
async def test_provider_switch_back_does_not_repeat_the_forward_handoff(monkeypatch):
    from types import SimpleNamespace
    from scripts.workflow_live_scenarios import scenarios
    from scripts import workflow_live_edges as edges

    default = {"engine": "codex_sdk", "provider": "", "model": "default"}
    specified = {**default, "provider": "explicit", "model": "alternate"}
    suite = SimpleNamespace(state={
        "context_bootstrap": True, "endpoints": [default], "endpoint": specified,
        "switch_provider": "explicit", "switch_model": "alternate",
    })
    targets = []

    async def switch(_suite, endpoint):
        targets.append(endpoint)
        return endpoint

    monkeypatch.setattr(edges, "switch_endpoint", switch)
    assert await scenarios["provider_switch_back"](suite) == default
    assert targets == [default]


@pytest.mark.anyio
@pytest.mark.parametrize("provider, switches", [("", False), ("explicit", True)])
async def test_reset_default_only_switches_engine_or_provider(monkeypatch, provider, switches):
    from types import SimpleNamespace
    from scripts import workflow_live_edges as edges
    from scripts import workflow_live_scenarios as live

    default = {"engine": "codex_sdk", "provider": "", "model": "default"}
    suite = SimpleNamespace(state={
        "context_bootstrap": True, "endpoints": [default],
        "endpoint": {**default, "provider": provider, "model": "alternate"},
    })
    targets = []
    resets = []

    async def switch(_suite, endpoint):
        targets.append(endpoint)

    async def reset(active_suite):
        resets.append(active_suite)

    monkeypatch.setattr(edges, "switch_endpoint", switch)
    monkeypatch.setattr(live, "reset_session", reset)
    await edges.reset_default(suite)
    assert targets == ([default] if switches else [])
    assert resets == [suite]


def test_html_report_shows_results_and_escapes_model_content(tmp_path):
    from scripts.check_workflow_live import Acceptance

    suite = Acceptance(tmp_path, 10)
    suite.plan = ["context_bootstrap", "engine_switch"]
    suite.records = [
        {"name": "context_bootstrap", "status": "passed", "elapsed_seconds": 1.2,
         "evidence": {"task_id": "task-1", "reply": "<script>alert(1)</script>"},
         "screenshots": ["screenshots/bootstrap-1440.png"]},
        {"name": "engine_switch", "status": "blocked", "error": "Missing <engine>"},
    ]
    suite._write()
    page = (tmp_path / "report.html").read_text()
    assert 'lang="zh-CN"' in page
    assert "首次运行与上下文" in page and "引擎切换" in page
    assert "阻塞" in page and "未通过" in page
    assert "企业微信实网卡片投递与回调不在本矩阵" in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "<script>" not in page
    assert 'href="history-task-1.json"' in page
    assert 'href="events.json"' in page
    assert '<img src="screenshots/bootstrap-1440.png"' in page


@pytest.mark.anyio
async def test_slow_acceptance_report_does_not_block_the_server_loop(tmp_path, monkeypatch):
    from scripts.check_workflow_live import Acceptance

    suite = Acceptance(tmp_path, 10)
    entered = threading.Event()

    def slow_write():
        entered.set()
        time.sleep(0.15)

    monkeypatch.setattr(suite, "_write", slow_write)
    writing = asyncio.create_task(suite.write())
    assert await asyncio.to_thread(entered.wait, 1)
    started = time.monotonic()
    await asyncio.sleep(0.01)
    assert time.monotonic() - started < 0.08
    await writing


@pytest.mark.anyio
async def test_subset_missing_or_blocked_scenarios_cannot_pass_the_full_matrix(tmp_path):
    from scripts.check_workflow_live import Acceptance
    from scripts.workflow_live_scenarios import scenarios

    suite = Acceptance(tmp_path, 10)
    await suite.write()
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["passed"] is False
    suite.plan = ["native_followup"]
    suite.records = [{"name": "native_followup", "status": "passed"}]
    await suite.write()
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["passed"] is True and report["full_suite_passed"] is False
    assert "context_bootstrap" in report["not_run"]
    suite.plan = list(scenarios)
    suite.records = [{"name": name, "status": "passed"} for name in scenarios]
    suite.records[-1]["status"] = "blocked"
    await suite.write()
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["passed"] is False and report["full_suite_passed"] is False


@pytest.mark.parametrize("missing", ["task", "stage", "memory", "upstream", "history"])
def test_receipt_requires_every_context_source(missing):
    expected = {key: key + "-random" for key in ("task", "stage", "memory", "upstream", "history")}
    actual = {**expected, missing: "unknown"}
    with pytest.raises(AssertionError, match=missing):
        check_receipt(f"<json>\n{json.dumps(actual)}\n</json>", expected)
    check_receipt(f"<json>\n{json.dumps(expected)}\n</json>", expected)


@pytest.mark.parametrize("text", [
    '{"task":"ok"}',
    '```json\n{"task":"ok"}\n```',
    'Explanation\n<json>\n{"task":"ok"}\n</json>',
])
def test_receipt_requires_json_envelope_without_surrounding_prose(text):
    with pytest.raises(AssertionError, match="envelope"):
        check_receipt(text, {"task": "ok"})


def test_user_message_must_exist_in_both_live_stream_and_saved_history():
    rows = [{"id": "user", "role": "user", "content": "User request", "sequence": 2},
            {"id": "reply", "role": "assistant", "sequence": 3}]
    events = [{"messageId": "user", "type": "TEXT_MESSAGE_START", "role": "user", "content": "User request"}]
    check_user_delivery(rows, events, "User request", "reply")
    with pytest.raises(AssertionError, match="live"):
        check_user_delivery(rows, [], "User request", "reply")
    with pytest.raises(AssertionError, match="history"):
        check_user_delivery(rows[1:], events, "User request", "reply")
    with pytest.raises(AssertionError, match="order"):
        check_user_delivery([{**rows[0], "sequence": 4}, rows[1]], events, "User request", "reply")


def test_session_transition_checks_execution_and_review_independently():
    before = {"session_id": "exec-a", "review_session_id": "review-a"}
    after = {"session_id": "exec-b", "session_provider": "provider-b",
             "review_session_id": "review-b", "review_session_engine": "engine-b",
             "review_session_provider": "provider-b"}
    check_session_transition(before, after, engine="engine-b", provider="provider-b", fresh=True)
    with pytest.raises(AssertionError, match="review"):
        check_session_transition(before, {**after, "review_session_id": "review-a"},
                                 engine="engine-b", provider="provider-b", fresh=True)
    with pytest.raises(AssertionError, match="execution"):
        check_session_transition(before, {**after, "session_id": "exec-a"},
                                 engine="engine-b", provider="provider-b", fresh=True)
    with pytest.raises(AssertionError, match="provider"):
        check_session_transition(before, {**after, "review_session_provider": "provider-a"},
                                 engine="engine-b", provider="provider-b", fresh=True)


def test_batch_report_preserves_failed_attempts_and_original_case_bindings(tmp_path):
    from scripts.workflow_live_report import merge_reports
    for name, status in (("first", "failed"), ("retry", "passed")):
        root = tmp_path / name
        root.mkdir()
        (root / "history-task.json").write_text("[]")
        (root / "report.json").write_text(json.dumps({"mode":"real_models", "planned":["native_followup"],
            "excluded_cases":["26.02"], "scenarios":[{"name":"native_followup","status":status,"case_ids":["04.01"],
                "evidence":{"task_id":"task"}, "screenshots":["screenshots/live.png"]}]}))
    target = tmp_path / "combined"
    report = merge_reports([tmp_path / "first/report.json", tmp_path / "retry/report.json"], target)
    assert report["scenarios"][0]["status"] == "passed"
    assert len(report["attempts"]) == 2 and report["attempts"][0]["status"] == "failed"
    assert report["scenarios"][0]["screenshots"] == ["../retry/screenshots/live.png"]
    assert report["scenarios"][0]["history_path"] == "../retry/history-task.json"
    assert next(c for c in report["cases"] if c["id"] == "04.02")["status"] == "not_run"
    assert report["full_suite_passed"] is False
    page = (target / "report.html").read_text()
    assert "分批执行与补跑" in page and "failed" in page


def test_merge_keeps_environment_failure_in_the_verdict(tmp_path, monkeypatch):
    from scripts import workflow_live_scenarios
    from scripts.workflow_live_report import merge_reports

    monkeypatch.setattr(workflow_live_scenarios, "scenarios", {"context_bootstrap": None})
    report = tmp_path / "report.json"
    report.write_text(json.dumps({
        "mode": "real_models",
        "scenarios": [
            {"name": "context_bootstrap", "status": "passed", "case_ids": ["02.01"]},
            {"name": "environment", "status": "blocked", "error": "Host configuration changed"},
        ],
    }))
    result = merge_reports([report], tmp_path / "combined")
    assert result["scenarios"][0]["status"] == "passed"
    assert result["environment"]["blockers"][0]["error"] == "Host configuration changed"
    assert not result["passed"]
    assert not result["full_suite_passed"]
    assert "Host configuration changed" in (tmp_path / "combined" / "report.html").read_text()


@pytest.mark.anyio
async def test_tool_timeout_uses_an_owned_fixture_command(tmp_path, monkeypatch):
    import re
    import shlex
    from types import SimpleNamespace
    from scripts.workflow_live_scenarios import scenarios
    from scripts import workflow_live_operations as operations

    async def new_task(nodes):
        prompt = nodes[0]["prompt"]
        command = shlex.split(re.search(r"once: (.+?)\. It deliberately fails", prompt)[1])
        script = tmp_path / command[1]
        assert len(command) == 2 and script.name.startswith("acceptance_")
        process = await asyncio.create_subprocess_exec(
            *command, cwd=tmp_path, stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await process.communicate()
        assert process.returncode != 0
        events.append({"task_id": "task", "type": "TOOL_CALL_RESULT", "output": stderr.decode()})
        return "task", "workflow"

    async def noop(*args):
        pass

    events = []
    monkeypatch.setattr(operations, "start", noop)
    monkeypatch.setattr(operations, "reply", noop)
    suite = SimpleNamespace(project=SimpleNamespace(path=tmp_path), events=events, new_task=new_task,
                            state={"endpoints": [{"engine": "codex_sdk", "model": None, "provider": ""}]})
    result = await scenarios["tool_timeout"](suite)
    assert result["tool_mode"] == "timeout"


def test_host_config_snapshot_records_changes_without_serializing_content(tmp_path):
    from scripts.check_workflow_live import host_config_snapshot

    path = tmp_path / "config.json"
    assert host_config_snapshot(path) == (None, {"exists": False})
    path.write_text("synthetic-private-value")
    digest, details = host_config_snapshot(path)
    assert details["exists"] and details["size_bytes"] == len("synthetic-private-value")
    assert "synthetic-private-value" not in json.dumps(details)
    path.write_text("different-synthetic-value")
    assert host_config_snapshot(path)[0] != digest


@pytest.mark.parametrize(("error", "expected"), [
    ("404: No endpoints found that support tool use.", True),
    ("400: This model does not support function calling", True),
    ("404: Model not found", False),
    ("429: Rate limit for tool requests", False),
])
def test_tool_incompatibility_uses_explicit_provider_evidence(error, expected):
    from scripts.workflow_live_contracts import is_tool_incompatible_error

    assert is_tool_incompatible_error(error) is expected
