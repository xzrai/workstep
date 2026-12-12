"""Resolve workflow step endpoints without modifying the workflow definition."""

import json
from dataclasses import replace
from types import SimpleNamespace

from models import StepRun, TaskStep
from services import model_orchestration as chain
from services.config import config_store
from services.step_execution_config import prepare_execution_handoff


def bind_endpoint(template, pick, create_engine):
    """Build the per-attempt engine, configuration and billing snapshot off loop."""
    step = template
    if pick:
        # Engine-specific fields (including permissions) belong only to that engine.
        config = dict(template.config) if template.engine == pick.engine_id else {}
        config.pop("model_source", None)
        config["provider_id"] = pick.provider_id
        step = replace(template, engine=pick.engine_id, model=pick.model_for() or "", config=config)
    engine = create_engine(step.engine) if step.kind != "task_dispatch" else None
    config = dict(step.config or {})
    provider_id = str(config.get("provider_id") or "").strip()
    if engine is not None:
        resolve = getattr(engine, "resolve_provider_id", None)
        if callable(resolve):
            provider_id = resolve(provider_id)
        elif not provider_id:
            provider_id = config_store.get_engine_provider(step.engine)
        pin = getattr(engine, "pin_provider_id", None)
        if callable(pin):
            pin(provider_id)
    snapshot = None
    if provider_id:
        config["provider_id"] = provider_id
        provider = config_store.get_provider(provider_id)
        if provider:
            snapshot = {key: provider.get(key) for key in ("id", "prices", "managed_revision")}
    model = step.model or config_store.get_engine_default_model(step.engine) or None
    return step, engine, config, provider_id, snapshot, model


def prepare_chain_handoff(task, step, provider_id, workstep_dir, *, retry=False):
    """Called on the project DB executor only after server-side chain resolution."""
    row = TaskStep.get((TaskStep.task == task) & (TaskStep.step_key == step.key))
    if retry or row.engine != step.engine or (row.session_provider or "") != provider_id or row.pending_handoff_json:
        row.pending_handoff_json = None
        prepare_execution_handoff(
            SimpleNamespace(workstep_dir=workstep_dir), task, row, {},
            {"engine": step.engine, "config": {"provider_id": provider_id}},
        )
        row.session_id = None
        row.engine = step.engine
        row.session_provider = provider_id
        row.save(only=[TaskStep.pending_handoff_json, TaskStep.session_id, TaskStep.engine, TaskStep.session_provider])
    return row


def rebind_attempt(task, step, provider_id, workstep_dir, state, model):
    row = prepare_chain_handoff(task, step, provider_id, workstep_dir, retry=True)
    if state.step_run is not None:
        state.step_run.engine = step.engine
        state.step_run.model = model
        state.step_run.save(only=[StepRun.engine, StepRun.model])
    return state._replace(task_step=row, pending_handoff=json.loads(row.pending_handoff_json or "null"),
                          previous_context_hashes=None)


async def next_endpoint(project_id, current, error):
    reason = chain.record_failure(current, error)
    pick = await chain.resolve_chain_endpoint(
        project_id, after=(current.engine_id, current.provider_id), snapshot=current.snapshot,
    )
    if pick is None:
        raise ValueError(chain.ORCHESTRATION_CHAIN_EXHAUSTED)
    return pick, reason
