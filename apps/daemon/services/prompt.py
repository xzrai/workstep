"""Prompt assembly — builds the full prompt for each pipeline step."""

import hashlib
import json
import os
import re
from pathlib import Path

from models import StepSupplement
from models.task import Task
from services.artifact_rounds import iter_artifact_rounds, select_upstream_round, step_round_dir
from services.git.task_workspace import TaskGitWorkspace
from services.pipeline import Step
from services.project_storage import data_directory
from services.project_memory import load_memory_for_prompt
from services.prompt_sections import prompt_section
from services.global_artifacts import GLOBAL_DIRECTORY, global_filename, read_global_index

# Config path relative to this file
_OUTPUT_TYPES_PATH = Path(__file__).resolve().parent.parent / "data" / "output-types.json"
_DEFAULT_CONSTRAINT = "Generic UTF-8 text; clear structure and directly readable."
_OUTPUT_GUIDANCE = (
    "Create only outputs supported by the requirements and available information. "
    "If an output is not ready, omit it and explain why; do not create placeholders. "
    "Write each generated artifact at its declared path."
)

# System prompt injected at the start of every step
SYSTEM_PROMPT = """You are executing one step in a WorkStep workflow.
Work from the project root and follow the step requirements.

Only commit when requested by the user or step. For new commits, apply the latest
delivered <triggered_by> name to that command only with git -c user.name=<name> commit ...
Shell-quote the entire user.name argument as literal data. If GIT_AUTHOR_NAME or
GIT_COMMITTER_NAME override it, set those names for the same command only.
Keep the existing email and Git identity configuration. Without a trigger name,
keep the existing identity. Preserve original authors when replaying commits.

If given a task Git workspace, run Git commands in the relevant worktree and add
only needed repositories. Use project-relative paths in instructions and scripts.
If creating a worktree, place it under that workspace using git worktree add --relative-paths."""

_STEP_TEMPLATE_VARIABLE = re.compile(
    r"\{([a-z][a-z0-9_]*)\}|｛([a-z][a-z0-9_]*)｝",
    re.IGNORECASE,
)


def render_step_prompt(
    template: str,
    task: Task,
    step: Step,
    worktrees_path: str,
    trigger_name: str = "",
) -> str:
    """Render supported task and step variables in a step prompt template."""
    if "{" not in template and "｛" not in template:
        return template
    effective_trigger_name = trigger_name or task.creator_name or ""
    values = {
        "name": effective_trigger_name,
        "trigger_name": effective_trigger_name,
        "creator_name": task.creator_name or "",
        "task_creator_name": task.creator_name or "",
        "task_title": task.title or "",
        "task_description": task.description or "",
        "step_name": step.label or "",
        "step_key": step.key or "",
        "worktrees": worktrees_path,
    }

    def replace(match: re.Match[str]) -> str:
        key = (match.group(1) or match.group(2)).lower()
        return str(values[key]) if key in values else match.group(0)

    return _STEP_TEMPLATE_VARIABLE.sub(replace, template)


def _load_output_type_constraints() -> dict[str, str]:
    """Load output type constraints from the shared config file."""
    try:
        data = json.loads(_OUTPUT_TYPES_PATH.read_text(encoding="utf-8"))
        constraints: dict[str, str] = {}
        for t in data.get("types", []):
            value = t["value"]
            desc = t.get("description", _DEFAULT_CONSTRAINT)
            constraints[value] = desc
            # Also register lowercase variant for case-insensitive lookup
            constraints[value.lower()] = desc
            constraints[value.upper()] = desc
        return constraints
    except (FileNotFoundError, json.JSONDecodeError, KeyError):
        return {}


OUTPUT_TYPE_CONSTRAINTS: dict[str, str] = _load_output_type_constraints()


def _context_digest(value: str) -> str:
    return hashlib.sha256(value.strip().encode("utf-8")).hexdigest()


def _section_name(heading: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", heading.lower()).strip("_")


def legacy_task_context_hashes(prompt: str) -> dict | None:
    """Recover a baseline only from a full, raw input saved by older versions."""
    if not isinstance(prompt, str) or "### 正文" in prompt:
        return None
    task = _prompt_section(prompt, "Task")
    if not task:
        task = "\n".join(value for value in (
            _prompt_section(prompt, "Task title"), _prompt_section(prompt, "Task description"),
        ) if value)
    if not task:
        return None
    workspace = _prompt_section(prompt, "Task Git workspace")
    if "Attached repositories:" in workspace:
        workspace = "Attached repositories:" + workspace.split("Attached repositories:", 1)[1]
    return {
        "Task": _context_digest(task),
        "Project memory": _context_digest(_prompt_section(prompt, "Project memory")),
        "Task Git workspace": _context_digest(workspace),
    }


def _task_background_parts(
    task: Task, artifacts_dir: Path, *, separate_instructions: bool,
    previous_context_hashes: dict | None = None, context_hashes: dict | None = None,
) -> list[str]:
    """Compare owned sections before joining user Markdown; headings may nest."""
    values = {
        "Task Git workspace": _task_git_workspace_context(
            task, artifacts_dir, include_directory=not separate_instructions,
        ).strip(),
        "Project memory": load_memory_for_prompt(artifacts_dir.parent) or "",
        "Task": "\n".join(value for value in (
            str(task.title or "").strip(), _task_description_for_prompt(task),
        ) if value),
    }
    parts = []
    for heading, value in values.items():
        digest = _context_digest(value)
        if context_hashes is not None:
            context_hashes[heading] = digest
        previous = (previous_context_hashes or {}).get(heading)
        if previous == digest:
            continue
        if previous is not None:
            parts.append(_format_changed_context(heading, value))
        elif value:
            parts.append(prompt_section(_section_name(heading), value))
    return parts


def _step_requirements_parts(task, step, artifacts_dir, trigger_name, previous_hashes, hashes, *, force=False):
    requirements = render_step_prompt(
        step.prompt or "", task, step, step_worktrees_prompt_path(task, artifacts_dir), trigger_name,
    )
    digest = _context_digest(requirements)
    if hashes is not None:
        hashes["Step requirements"] = digest
    previous = (previous_hashes or {}).get("Step requirements")
    if previous == digest and not force:
        return []
    if previous is not None and previous != digest:
        return [prompt_section("updated_step_requirements",
                "These replace the previous step-specific requirements.\n"
                + (requirements or "No additional step-specific requirements."))]
    return [prompt_section("step_requirements", requirements)] if requirements else []


def assemble_prompt(
    task: Task,
    step: Step,
    artifacts_dir: Path,
    user_input: str = "",
    artifact_round: int | None = None,
    input_rounds: dict[str, int] | None = None,
    input_snapshot: dict | None = None,
    trigger_name: str = "",
    separate_instructions: bool = False,
    previous_context_hashes: dict | None = None,
    context_hashes: dict | None = None,
    global_artifacts: list[tuple[str, Path]] | None = None,
) -> str:
    """Assemble the full prompt for a pipeline step.

    Parts:
    1. System instruction
    2. Upstream artifact references
    3. Step-specific prompt
    4. User supplementary input
    """
    parts = [] if separate_instructions else [SYSTEM_PROMPT]
    effective_trigger_name = trigger_name or task.creator_name or ''
    if effective_trigger_name:
        parts.append(prompt_section("triggered_by", effective_trigger_name))

    parts.extend(_task_background_parts(
        task, artifacts_dir, separate_instructions=separate_instructions,
        previous_context_hashes=previous_context_hashes, context_hashes=context_hashes,
    ))

    if task.input_manifest_json:
        try:
            external_inputs = json.loads(task.input_manifest_json)
        except (TypeError, json.JSONDecodeError):
            external_inputs = []
        if isinstance(external_inputs, list) and external_inputs:
            formatted_inputs = _format_external_inputs(
                external_inputs,
                task.cwd or artifacts_dir.parent.parent,
            )
            if formatted_inputs:
                parts.append(formatted_inputs)

    # Upstream artifacts
    workflow_name = task.workflow_id or "default"
    out_dir = (
        step_round_dir(artifacts_dir, workflow_name, task.id, step.key, artifact_round)
        if artifact_round is not None
        else artifacts_dir / workflow_name / task.id / step.key
    )
    prompt_out_dir = _relative_prompt_path(
        out_dir,
        task.cwd or artifacts_dir.parent.parent,
    )
    previous_outputs = _format_previous_outputs(
        task, step, artifacts_dir, artifact_round,
        baseline_round=(input_snapshot or {}).get("baseline_round"),
    )
    if previous_outputs:
        parts.append(previous_outputs)
    if input_snapshot is not None:
        parts.extend(_input_snapshot_parts(
            input_snapshot, task.cwd or artifacts_dir.parent.parent,
            previous_context_hashes, context_hashes, force=True,
        ))
    else:
        upstream = _collect_upstream_artifacts(
            task,
            step,
            artifacts_dir,
            workflow_name,
            input_rounds=input_rounds,
        )
        if upstream:
            parts.append(
                _format_artifact_refs(
                    upstream,
                    task.cwd or artifacts_dir.parent.parent,
                )
            )

    parts.extend(_step_requirements_parts(
        task, step, artifacts_dir, trigger_name, previous_context_hashes, context_hashes, force=True,
    ))

    supplements = [
        item
        for item in (
            StepSupplement.select()
            .where(
                (StepSupplement.task == task)
                & (StepSupplement.step_key == step.key)
                & (StepSupplement.active == True)
            )
            .order_by(
                StepSupplement.created_sequence,
                StepSupplement.created_at,
            )
        )
        if item.source_proposal_id is not None
        or item.origin == "live_guidance"
    ]
    if supplements:
        parts.append(
            prompt_section("user_confirmed_step_supplements",
                           "\n\n".join(item.content for item in supplements))
        )

    if global_artifacts:
        parts.append(_format_global_artifacts(global_artifacts, task.cwd or artifacts_dir.parent.parent))

    # Output specifications (type constraints)
    output_ports = _active_output_ports(step, input_snapshot)
    if output_ports:
        parts.append(
            _format_output_specs(
                [step.outputs[index] for index in output_ports],
                prompt_out_dir,
                step.outgoing_connections,
                output_ports=output_ports,
                task_title=task.title,
                global_base=_global_prompt_base(task, step, artifacts_dir),
            )
        )

    # User input
    if user_input:
        parts.append(prompt_section("user_input", user_input))

    return "\n\n".join(part.rstrip("\n") for part in parts) + "\n"


def _task_description_for_prompt(task: Task) -> str:
    """Return user-authored task text without legacy dispatch metadata."""
    description = str(task.description or "").strip()
    if task.source_dispatch_id and "\n## 来源任务" in description:
        description = description.split("\n## 来源任务", 1)[0].rstrip()
    return description


def _relative_prompt_path(path: str | Path, base_dir: str | Path) -> str:
    """Format an artifact path relative to the engine's working directory."""
    try:
        storage = data_directory(base_dir)
        if not storage.is_relative_to(Path(base_dir)) and Path(path).is_relative_to(storage):
            return str(path)
        return Path(os.path.relpath(str(path), start=str(base_dir))).as_posix()
    except (OSError, ValueError):
        return str(path)


def _format_previous_outputs(
    task: Task, step: Step, artifacts_dir: Path, artifact_round: int | None,
    *, baseline_round: int | None = None,
) -> str:
    """Use the approved repair baseline, or the latest existing normal round."""
    if artifact_round is None or artifact_round <= 1:
        return ""
    previous = max(
        (
            item for item in iter_artifact_rounds(
                artifacts_dir, task.workflow_id, task.id, step.key,
            ) if item.round < artifact_round
            and (baseline_round is None or item.round == baseline_round)
        ),
        key=lambda item: item.round,
        default=None,
    )
    if previous is None:
        return ""
    path = _relative_prompt_path(
        previous.path, task.cwd or artifacts_dir.parent.parent,
    )
    return prompt_section("previous_outputs",
        f"`{path}/`\n"
        "Review the current inputs and the previous round directory. "
        "For each declared current path: "
        "needed and unaffected, copy the file verbatim from the previous round; "
        "needed and affected, write the revised full file (not a diff); "
        "no longer needed, write nothing (do not create empty/placeholder files). "
        "Never modify files in the previous round directory. "
        "The current round directory must be self-contained: "
        "a consumer reading only the current paths gets the complete result."
    )


def _format_external_inputs(inputs: list[dict], base_dir: str | Path) -> str:
    """Render dispatched artifacts as useful inputs, hiding internal lineage IDs."""
    blocks: list[str] = []
    for item in inputs:
        if not isinstance(item, dict) or not item.get("path"):
            continue
        name = str(item.get("name") or Path(str(item["path"])).name or "artifact")
        blocks.append(
            f"- {name}: `{_relative_prompt_path(item['path'], base_dir)}`"
        )
    if not blocks:
        return ""
    return prompt_section("upstream_task_inputs", "\n".join(blocks))


def _format_input_snapshot(snapshot: dict, base_dir: str | Path) -> str:
    """Render runtime inputs as a semantic contract, not graph internals."""
    lines = []
    has_input = False
    for port in snapshot.get("ports", []):
        if not isinstance(port, dict):
            continue
        if port.get("status") == "inactive":
            continue
        has_input = True
        index = port.get("port")
        name = str(port.get("name") or f"input-{index}")
        status = str(port.get("status") or "inactive")
        sources = port.get("sources") or []
        if not sources:
            availability = {
                "task_context": (
                    "Use the task title, description, dispatched inputs, "
                    "user supplements, and step requirements."
                ),
                "inactive": "No artifact is available for this input in this execution.",
            }.get(status, "No artifact is available for this input.")
            lines.append(f"- {name}: {availability}")
            continue
        for source in sources:
            if not isinstance(source, dict):
                continue
            if source.get("path"):
                if source.get("is_dir") or str(source.get("type") or "").lower() == "directory":
                    lines.append(
                        f"- {name} (directory): `{_relative_prompt_path(source['path'], base_dir)}`; "
                        "inspect the files needed for this step."
                    )
                else:
                    lines.append(f"- {name}: `{_relative_prompt_path(source['path'], base_dir)}`")
            if source.get("kind") == "dashed":
                lines.append("  Use this feedback to revise the affected outputs.")
    return prompt_section("inputs", "\n".join(lines)) if has_input else ""


def _input_snapshot_parts(snapshot, base_dir, previous_context_hashes, context_hashes, *, force=False):
    formatted = _format_input_snapshot(snapshot, base_dir)
    if context_hashes is None and not force:
        feedback = _format_retry_feedback_inputs(snapshot, base_dir)
        return [feedback] if feedback else []
    digest = _context_digest(formatted)
    if context_hashes is not None:
        context_hashes["Inputs"] = digest
    previous = (previous_context_hashes or {}).get("Inputs")
    if force or previous is None:
        return [formatted] if formatted else []
    if previous == digest:
        return []
    content = _prompt_section(formatted, "Inputs")
    return [prompt_section("updated_inputs",
        "Current inputs replace the previous input references.\n" +
        (content or "All previous upstream input references were cleared."))]


def _active_output_ports(step: Step, input_snapshot: dict | None) -> list[int]:
    """Keep outputs associated with input ports active in this execution."""
    all_ports = list(range(len(step.outputs)))
    if input_snapshot is None or not any("outputs" in item for item in step.inputs):
        return all_ports
    nested_outputs = [output for item in step.inputs for output in item.get("outputs", [])]
    if nested_outputs != step.outputs:
        return all_ports
    active_inputs = {
        port.get("port") for port in input_snapshot.get("ports", [])
        if isinstance(port, dict) and port.get("status") in ("ready", "task_context")
    }
    selected = []
    output_port = 0
    for input_port, item in enumerate(step.inputs):
        for _ in item.get("outputs", []):
            if input_port in active_inputs:
                selected.append(output_port)
            output_port += 1
    return selected


def assemble_followup_prompt(
    task: Task,
    step: Step,
    artifacts_dir: Path,
    user_input: str,
    artifact_round: int | None = None,
    trigger_name: str = "",
    input_snapshot: dict | None = None,
    *, separate_instructions: bool = False,
    previous_context_hashes: dict | None = None,
    context_hashes: dict | None = None,
    global_artifacts: list[tuple[str, Path]] | None = None,
) -> str:
    """Build a compact prompt for an existing step engine session.

    The resumed engine session already owns the task and step context.  A
    user ``@step`` follow-up therefore only needs the new message plus the
    output contract that must still be honoured.
    """
    parts = []
    if context_hashes is not None:
        parts.extend(_step_requirements_parts(
            task, step, artifacts_dir, trigger_name, previous_context_hashes, context_hashes,
        ))
    if context_hashes is not None:
        parts.extend(_task_background_parts(
            task, artifacts_dir, separate_instructions=separate_instructions,
            previous_context_hashes=previous_context_hashes, context_hashes=context_hashes,
        ))
    if trigger_name:
        parts.append(prompt_section("triggered_by", trigger_name))
    parts.append(prompt_section("user_message", user_input.strip()))
    workflow_name = task.workflow_id or "default"
    out_dir = (
        step_round_dir(artifacts_dir, workflow_name, task.id, step.key, artifact_round)
        if artifact_round is not None
        else artifacts_dir / workflow_name / task.id / step.key
    )
    prompt_out_dir = _relative_prompt_path(
        out_dir,
        task.cwd or artifacts_dir.parent.parent,
    )

    previous_outputs = _format_previous_outputs(
        task, step, artifacts_dir, artifact_round,
        baseline_round=(input_snapshot or {}).get("baseline_round"),
    )
    if previous_outputs:
        parts.append(previous_outputs)

    if input_snapshot is not None:
        parts.extend(_input_snapshot_parts(
            input_snapshot, task.cwd or artifacts_dir.parent.parent,
            previous_context_hashes, context_hashes,
        ))

    if global_artifacts:
        parts.append(_format_global_artifacts(global_artifacts, task.cwd or artifacts_dir.parent.parent))

    output_ports = _active_output_ports(step, input_snapshot)
    if output_ports:
        parts.append(_format_retry_output_paths(
            [step.outputs[index] for index in output_ports], prompt_out_dir,
            task_title=task.title, global_base=_global_prompt_base(task, step, artifacts_dir),
        ))

    return "\n\n".join(part.rstrip("\n") for part in parts) + "\n"


def assemble_retry_prompt(
    task: Task,
    step: Step,
    artifacts_dir: Path,
    input_snapshot: dict,
    artifact_round: int | None = None,
    previous_prompt: str | None = None,
    separate_instructions: bool = False,
    previous_context_hashes: dict | None = None,
    context_hashes: dict | None = None,
    trigger_name: str = "",
    global_artifacts: list[tuple[str, Path]] | None = None,
) -> str:
    """Build the incremental contract for a resumed review/feedback revision.

    The engine session already contains the task, step and previous input
    context. A retry only needs new feedback inputs (if any) and the current
    round's output destinations.
    """
    workflow_name = task.workflow_id or "default"
    out_dir = (
        step_round_dir(artifacts_dir, workflow_name, task.id, step.key, artifact_round)
        if artifact_round is not None
        else artifacts_dir / workflow_name / task.id / step.key
    )
    parts = _step_requirements_parts(
        task, step, artifacts_dir, "", previous_context_hashes, context_hashes,
    ) if context_hashes is not None else []
    parts += [
        prompt_section("step_execution_update",
                       "Continue in the existing step session and revise the previous result.")
    ]
    if trigger_name:
        parts.append(prompt_section("triggered_by", trigger_name))
    previous_outputs = _format_previous_outputs(
        task, step, artifacts_dir, artifact_round,
        baseline_round=(input_snapshot or {}).get("baseline_round"),
    )
    if previous_outputs:
        parts.append(previous_outputs)
    if context_hashes is not None:
        parts.extend(_task_background_parts(
            task, artifacts_dir, separate_instructions=separate_instructions,
            previous_context_hashes=previous_context_hashes, context_hashes=context_hashes,
        ))
    elif previous_prompt is not None:
        previous_workspace = _prompt_section(previous_prompt, "Task Git workspace")
        current_workspace = _task_git_workspace_context(
            task, artifacts_dir, include_directory=not separate_instructions,
        ).strip()
        if separate_instructions and "Attached repositories:" in previous_workspace:
            # Legacy input snapshots also contain the stable directory. Only
            # compare the mutable repositories when rules/path are separate.
            previous_workspace = "Attached repositories:" + previous_workspace.split(
                "Attached repositories:", 1,
            )[1]
        if previous_workspace != current_workspace:
            parts.append(
                _format_changed_context("Task Git workspace", current_workspace)
            )

        previous_task = _prompt_section(previous_prompt, "Task")
        if not previous_task:
            previous_task = "\n".join(value for value in (
                _prompt_section(previous_prompt, "Task title"),
                _prompt_section(previous_prompt, "Task description"),
            ) if value)
        current_task = "\n".join(value for value in (
            str(task.title or "").strip(), _task_description_for_prompt(task),
        ) if value)
        if previous_task != current_task:
            parts.append(_format_changed_context("Task", current_task))

    parts.extend(_input_snapshot_parts(
        input_snapshot, task.cwd or artifacts_dir.parent.parent,
        previous_context_hashes, context_hashes,
    ))
    prompt_out_dir = _relative_prompt_path(
        out_dir,
        task.cwd or artifacts_dir.parent.parent,
    )
    if global_artifacts:
        parts.append(_format_global_artifacts(global_artifacts, task.cwd or artifacts_dir.parent.parent))

    output_ports = _active_output_ports(step, input_snapshot)
    if output_ports:
        parts.append(_format_retry_output_paths(
            [step.outputs[index] for index in output_ports], prompt_out_dir,
            task_title=task.title, global_base=_global_prompt_base(task, step, artifacts_dir),
        ))
    return "\n\n".join(part.rstrip("\n") for part in parts) + "\n"


def _prompt_uses_xml_sections(prompt: str) -> bool:
    # Determine the saved layout from its first application-owned boundary.
    # Later user text may itself describe XML tags or Markdown headings.
    headings = {
        'Triggered by', 'Task Git workspace', 'Project memory', 'Task',
        'Task title', 'Task description', 'Step requirements', 'Previous outputs',
        'Inputs', 'Step execution context', 'Output specification',
        'Upstream task inputs', 'Upstream artifacts (completed; may be referenced)',
        'User-confirmed step supplements', 'Outputs', 'User input',
        'Artifact output directory', 'User message', 'Current outputs',
    }
    names = {_section_name(value) for value in headings}
    names.update('updated_' + _section_name(value) for value in headings)
    names.update({'upstream_artifacts', 'step_execution_update', 'global_artifacts'})
    for boundary in re.finditer(r'(?m)^(?:<([a-z_]+)>|## ([^\n]+))\n', prompt):
        if boundary.group(1) in names:
            return True
        if boundary.group(2) in headings:
            return False
    return False


def _prompt_section(prompt: str, heading: str) -> str:
    """Extract a top-level section from a previously persisted prompt."""
    name = _section_name(heading)
    if _prompt_uses_xml_sections(prompt):
        tagged = re.search(rf"(?ms)^<{name}>\n(.*?)^</{name}>[ \t]*(?:\n|$)", prompt)
        return tagged.group(1).strip() if tagged else ''
    # Existing saved inputs use Markdown headings; keep them readable on resume.
    match = re.search(rf"(?m)^## {re.escape(heading)}\n", prompt)
    if not match:
        return ""
    content = prompt[match.end():]
    next_section = re.search(
        r"(?m)^## (?:Project memory|Task|Task title|Task description|"
        r"Previous outputs|Inputs|Step execution context|Output specification|"
        r"Upstream task inputs|"
        r"Upstream artifacts \(completed; may be referenced\)|Step requirements|"
        r"User-confirmed step supplements|Outputs|User input|"
        r"Artifact output directory)\s*$",
        content,
    )
    return content[:next_section.start()].strip() if next_section else content.strip()


def _format_changed_context(heading: str, value: str) -> str:
    return prompt_section("updated_" + _section_name(heading),
                          value or f"The {heading.lower()} was cleared.")


def _task_git_workspace_path(task: Task, artifacts_dir: Path) -> Path:
    return TaskGitWorkspace.root(
        task.cwd or artifacts_dir.parent.parent,
        task.id,
        task.workflow_id or "default",
    )


def step_worktrees_prompt_path(task: Task, artifacts_dir: Path) -> str:
    """Return the task workspace path as seen from the engine cwd."""
    return _relative_prompt_path(
        _task_git_workspace_path(task, artifacts_dir),
        task.cwd or artifacts_dir.parent.parent,
    )



def assemble_step_system_prompt(task: Task, artifacts_dir: Path) -> str:
    """Bind the stable task workspace path to the step's fixed Git rules."""
    workspace_path = step_worktrees_prompt_path(task, artifacts_dir)
    return f"{SYSTEM_PROMPT}\n\n" + prompt_section(
        "task_git_workspace", f"Workspace directory: {workspace_path}.",
    )


def _task_git_workspace_context(
    task: Task, artifacts_dir: Path, *, include_directory: bool = True,
) -> str:
    """Describe attached task worktrees using paths relative to engine cwd."""
    workspace = _task_git_workspace_path(task, artifacts_dir)
    if not workspace.is_dir():
        return ""
    aliases = sorted(
        path.name for path in workspace.iterdir()
        if path.is_dir() and (path / ".git").exists()
    )
    workspace_path = _relative_prompt_path(
        workspace,
        task.cwd or artifacts_dir.parent.parent,
    )
    directory = f"Workspace directory: {workspace_path}. " if include_directory else ""
    return f"{directory}Attached repositories: {', '.join(aliases) if aliases else '(none yet)'}."


def _format_retry_feedback_inputs(
    snapshot: dict,
    base_dir: str | Path,
) -> str:
    """Include only newly delivered feedback artifacts in a resumed session."""
    ports = []
    for port in snapshot.get("ports", []):
        if not isinstance(port, dict):
            continue
        feedback_sources = [
            source for source in port.get("sources", [])
            if isinstance(source, dict) and source.get("kind") == "dashed"
        ]
        if feedback_sources:
            ports.append({**port, "sources": feedback_sources})
    if not ports:
        return ""
    return _format_input_snapshot(
        {"execution_type": "feedback", "ports": ports},
        base_dir,
    )


def _output_template_lines(output: dict, name: str, task_title: str = "") -> list[str]:
    template = output.get("template", "")
    if not isinstance(template, str) or not template.strip():
        return []
    template = template.replace("{{任务名称}}", task_title) if task_title else template
    return [f'\nPlease use the following template for artifact "{name}":\n'
            + prompt_section("artifact_template", template)]


def _format_global_artifacts(artifacts: list[tuple[str, Path]], cwd: str | Path) -> str:
    lines = ["Read or update these task-wide artifacts only as needed. Read existing content before updating it."]
    lines.extend(f"- {name}: `{_relative_prompt_path(path, cwd)}`" for name, path in artifacts)
    return prompt_section("global_artifacts", "\n".join(lines))


def _global_prompt_base(task: Task, step: Step, artifacts_dir: Path) -> str:
    return _relative_prompt_path(
        artifacts_dir / (task.workflow_id or "default") / task.id / step.key / GLOBAL_DIRECTORY,
        task.cwd or artifacts_dir.parent.parent,
    )


def _declared_prompt_path(output: dict, out_base: str, global_base: str, name: str, kind: str) -> tuple[str, str]:
    if output.get("global") is True and global_base:
        label = "output directory" if str(kind).lower() == "directory" else "output path"
        return label, f"{global_base}/{global_filename(output)}"
    return _output_path(out_base, name, kind)


def _format_retry_output_paths(outputs: list[dict], out_base: str | Path, *, task_title: str = "", global_base: str = "") -> str:
    """Give a resumed session the new round's destinations without restating
    the unchanged output format contract already present in that session.
    """
    lines = [
        "Write this round's results to these paths:",
    ]
    for index, output in enumerate(outputs, 1):
        name = output.get("name", f"artifact-{index}")
        output_type = output.get("type", "file")
        path_label, output_path = _declared_prompt_path(output, str(out_base), global_base, name, output_type)
        suffix = "/" if path_label == "output directory" else ""
        lines.append(f"- {name}: `{output_path}{suffix}`")
        if output.get("global"):
            lines.append("Use the template only to create the initial shared artifact; preserve existing work when updating.")
        if "template" in output and not output.get("template", "").strip():
            lines.append(f'No template is required for artifact "{name}".')
        else:
            lines.extend(_output_template_lines(output, name, task_title))
    return prompt_section("current_outputs", "\n".join(lines))


def _collect_upstream_artifacts(
    task: Task,
    step: Step,
    artifacts_dir: Path,
    workflow_name: str = "default",
    input_rounds: dict[str, int] | None = None,
) -> list[dict[str, str]]:
    """Scan selected upstream rounds for artifact files."""
    result = []
    for dep_key in step.depends_on:
        requested = (input_rounds or {}).get(dep_key)
        selected = select_upstream_round(
            artifacts_dir,
            workflow_name,
            task.id,
            dep_key,
            requested,
        )
        if selected is None:
            continue
        manifest = selected.path / "manifest.json"
        if manifest.is_file():
            result.append({
                "step": dep_key,
                "round": str(selected.round),
                "path": str(manifest),
                "name": "manifest.json",
            })
        global_dir = selected.path / GLOBAL_DIRECTORY
        has_global = selected.legacy and read_global_index(global_dir) is not None
        for f in sorted(selected.path.rglob("*")):
            if has_global and f.is_relative_to(global_dir):
                continue
            if f.is_file() and f.name != "manifest.json":
                result.append({
                    "step": dep_key,
                    "round": str(selected.round),
                    "path": str(f),
                    "name": f.name,
                })
    return result


def _format_artifact_refs(
    artifacts: list[dict[str, str]],
    base_dir: str | Path,
) -> str:
    """Format artifact references as a readable block."""
    lines = ["Completed artifacts; may be referenced."]
    current_step = ""
    for art in artifacts:
        if art["step"] != current_step:
            current_step = art["step"]
            round_suffix = f" (round {art['round']})" if art.get("round") else ""
            lines.append(f"\nStep: {current_step}{round_suffix}")
        lines.append(f"- {_relative_prompt_path(art['path'], base_dir)}")
    return prompt_section("upstream_artifacts", "\n".join(lines))


def _artifact_extension(otype: str, name: str) -> str:
    """Return the file extension for a single-file output.

    File types map to their canonical extension; untyped/file outputs fall
    back to the declared name extension, then to .txt.
    """
    extension_map = {
        "md": ".md",
        "markdown": ".md",
        "html": ".html",
        "json": ".json",
        "txt": ".txt",
        "jpg": ".jpg",
        "jpeg": ".jpg",
        "png": ".png",
        "docx": ".docx",
        "xlsx": ".xlsx",
        "csv": ".csv",
        "pdf": ".pdf",
    }
    ext = extension_map.get(str(otype).lower())
    if ext:
        return ext
    if "." in name:
        return name[name.rindex("."):]
    return ".txt"


def _output_path(out_base: str, name: str, otype: str) -> tuple[str, str]:
    """Compute the output path label and path for a single artifact.

    Directory outputs keep the trailing-slash directory; file outputs use a
    concrete single-file path with the proper extension.
    """
    if str(otype).lower() == "directory":
        return "output directory", f"{out_base}/{name}"
    return "output path", f"{out_base}/{name}{_artifact_extension(otype, name)}"


def _format_output_specs(
    outputs: list[dict],
    out_base: str | Path,
    outgoing_connections: list[dict] | None = None,
    *,
    heading: str = "Outputs",
    output_ports: list[int] | None = None,
    task_title: str = "",
    global_base: str = "",
) -> str:
    """Describe optional outputs once, including their exact destination."""
    lines = [_OUTPUT_GUIDANCE]
    out_base = str(out_base)

    for i, out in enumerate(outputs, 1):
        name = out.get("name", f"artifact-{i}")
        otype = out.get("type", "file")
        constraint = OUTPUT_TYPE_CONSTRAINTS.get(otype, _DEFAULT_CONSTRAINT)
        path_label, output_path = _declared_prompt_path(out, out_base, global_base, name, otype)
        suffix = "/" if path_label == "output directory" else ""
        lines.append(
            f"- **{name}** — {otype}; {constraint}; {path_label}: `{output_path}{suffix}`"
        )
        if out.get("global"):
            lines.append("Use the template only to create the initial shared artifact; preserve existing work when updating.")
        lines.extend(_output_template_lines(out, name, task_title))
        output_port = output_ports[i - 1] if output_ports is not None else i - 1
        routes = [
            connection
            for connection in (outgoing_connections or [])
            if int(connection.get("fromPort", 0)) == output_port
        ]
        if any(
            connection.get("kind", "solid") == "dashed"
            for connection in routes
        ):
            lines.append(
                "   - purpose: generate only when revision is required; "
                "a non-empty artifact requests rework."
            )

    route_kinds = {
        str(connection.get("kind", "solid"))
        for connection in (outgoing_connections or [])
        if output_ports is None or int(connection.get("fromPort", 0)) in output_ports
    }
    if "dashed" in route_kinds and any(kind != "dashed" for kind in route_kinds):
        lines.append(
            "\nForward-result artifacts and feedback artifacts must not both be generated "
            "in the same execution; doing so creates a routing conflict."
        )

    if any(str(out.get("type", "file")).lower() != "directory" for out in outputs):
        lines.append("\nFor each file artifact, write one file directly at its declared output path; do not wrap it in another same-named directory or use another extension.")

    return prompt_section(_section_name(heading), "\n".join(lines))
