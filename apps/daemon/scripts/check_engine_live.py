"""Run the portable workflow acceptance scenarios against one registered engine.

Example (from apps/daemon):
  uv run python scripts/check_engine_live.py --engine codex_sdk --live
Without --live, print the planned scenarios without starting a daemon or model.
"""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.check_workflow_live import main as run_workflows, parser
from services.engine_packages import prepare_engine_package_dir


def select_scenarios(engine, *, extended=False):
    scenarios = ["creation_guards", "manual_review", "parallel_join"]
    if engine.supports_resume:
        scenarios.extend(["context_bootstrap", "native_followup", "reset_session", "stop_resume"])
    if engine.supports_live_step_message:
        scenarios.append("live_message")
    if extended:
        scenarios.extend([
            "configuration_guards", "workflow_revisions", "scheduled_trigger", "cli_trigger",
            "artifact_missing", "artifact_empty", "artifact_large", "branch_left",
            "branch_right", "branch_both", "parallel_same_name", "sqlite_contention",
            "auto_review_rework", "auto_review_limit", "quick_action", "duplicate_manual_start",
            "connection_edit", "sustained_tasks", "many_artifacts", "attachment_followup",
            "parallel_completion_orders", "browser_recovery",
        ])
        if "tool_call_update" in engine.acp_events:
            scenarios.extend(["tool_failure", "tool_timeout"])
        if engine.supports_resume:
            scenarios.extend(["history_pagination", "reconnect_history", "concurrent_tasks", "same_flow_isolation"])
        if engine.supports_live_step_message:
            scenarios.append("high_frequency_messages")
    scenarios.extend(["frontend_replay", "resource_cleanup"])
    return scenarios


def main():
    options = parser()
    options.add_argument("--extended", action="store_true",
                         help="Also test scheduling, branching, artifacts, review, and recovery")
    args = options.parse_args()
    if len(args.engine) != 1 or args.scenario:
        options.error("Select exactly one --engine. Use check_workflow_live.py for custom scenarios.")
    prepare_engine_package_dir()
    from engines.core.registry import create_engine

    engine = create_engine(args.engine[0])
    if engine is None:
        options.error(f"Unknown engine: {args.engine[0]}")
    args.scenario = select_scenarios(engine, extended=args.extended)
    if not args.live:
        print(json.dumps({"mode": "plan_only", "engine": args.engine[0], "scenarios": args.scenario,
                          "supports_resume": engine.supports_resume,
                          "supports_live_step_message": engine.supports_live_step_message}, indent=2))
        return 0
    return asyncio.run(run_workflows(args))


if __name__ == "__main__":
    raise SystemExit(main())
