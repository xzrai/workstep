from types import SimpleNamespace

from scripts.check_engine_live import select_scenarios
from scripts.workflow_live_scenarios import scenarios


def test_portable_plan_keeps_common_cases_for_stateless_engines():
    engine = SimpleNamespace(supports_resume=False, supports_live_step_message=False, acp_events=set())
    plan = select_scenarios(engine, extended=True)
    assert {"manual_review", "parallel_join", "scheduled_trigger"} <= set(plan)
    assert not {"native_followup", "live_message", "tool_timeout", "history_pagination"} & set(plan)
    assert plan[-2:] == ["frontend_replay", "resource_cleanup"]


def test_extended_portable_plan_uses_registered_scenarios_and_native_prerequisites():
    engine = SimpleNamespace(supports_resume=True, supports_live_step_message=True, acp_events={"tool_call_update"})
    plan = select_scenarios(engine, extended=True)
    assert set(plan) <= scenarios.keys()
    assert len(plan) == len(set(plan))
    assert plan.index("context_bootstrap") < plan.index("native_followup")
    assert {"tool_failure", "live_message", "history_pagination"} <= set(plan)
