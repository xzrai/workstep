"""The live acceptance oracle must reject missing context and lost user events."""

import json
import asyncio
import threading
import time

import pytest

from scripts.workflow_live_contracts import check_receipt, check_user_delivery, check_session_transition


def test_full_inventory_does_not_hide_unimplemented_or_excluded_cases():
    from scripts.workflow_live_matrix import GROUPS, case_inventory
    assert len(GROUPS) == 28
    cases = case_inventory([{"name": "context_bootstrap", "status": "passed"}], excluded=["26.02"])
    assert len({row["id"] for row in cases}) == len(cases) == 175
    assert next(row for row in cases if row["id"] == "02.01")["status"] == "passed"
    assert next(row for row in cases if row["id"] == "21.03")["status"] == "not_run"
    assert next(row for row in cases if row["id"] == "26.02")["status"] == "excluded"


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
        check_receipt(json.dumps(actual), expected)
    check_receipt(json.dumps(expected), expected)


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
