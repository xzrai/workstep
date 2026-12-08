"""WorkStep daemon command-line interface.

The CLI mirrors the internal tool registry (``services.tool_registry``) and
talks to the same local daemon REST endpoints through ``WorkstepClient``, so
manual and scripted usage always matches the agent-facing tools and the
frontend API contract.

Run from ``apps/daemon`` (the daemon must be running):

    uv run --no-sync python -m cli project list
    uv run --no-sync python -m cli task create --project <id> --title "任务标题"
    uv run --no-sync python -m cli --json engine list
"""

import argparse
import asyncio
import json
import os
import re
from pathlib import Path

from services.quick_buttons import ACTION_ID, normalize_quick_buttons
from services.tool_registry import DEFAULT_DAEMON_URL, WorkstepClient


LIST_FIELDS = {
    "project": ("projects", ("id", "name", "path", "type", "connection_status")),
    "workflow": ("workflows", ("id", "name", "is_default", "deleted", "running", "failed", "nodeCount")),
    "task": ("tasks", ("id", "title", "status", "archived", "workflow_id", "created_at", "updated_at")),
    "engine": ("engines", ("id", "enabled", "custom", "installed", "configured", "verified", "built_in", "version", "mode", "default_model", "supports_coordinator")),
    "schedule": ("schedules", ("id", "name", "target_type", "target_task_id", "workflow_id", "status", "summary", "next_run_at", "last_run_at")),
    "skin": (None, ("manifest", "revision")),
    "language": (None, ("manifest", "revision")),
    "skill": (None, ("project_id", "session_id", "package_path")),
    "channel": (None, ("id", "name", "platform", "enabled", "status")),
}


async def _create_project_action_on_existing_daemon(args, client, script_content: str) -> dict:
    """Use the project quick-button API when the daemon predates action-create."""
    if not ACTION_ID.fullmatch(args.action_id):
        raise ValueError("Invalid Action ID")
    script_file = Path(args.script_file)
    if script_file.suffix not in {".sh", ".bash", ".py"}:
        raise ValueError("Action scripts must be .sh, .bash, or .py files")
    if not script_content.strip() or len(script_content.encode("utf-8")) > 128 * 1024:
        raise ValueError("Action script is empty or too large")
    projects = (await client.call("workstep_list_projects", {}))["projects"]
    project = next((item for item in projects if item["id"] == args.project_id), None)
    if project is None:
        raise ValueError("Project not found")
    buttons = (await client.call("workstep_get_project_quick_buttons", {
        "project_id": args.project_id,
    }))["buttons"]
    button = normalize_quick_buttons([{
        "id": args.action_id, "kind": "action", "label": args.title,
        "action_id": args.action_id, "script_path": script_file.name,
        "cwd_mode": args.cwd_mode,
        "require_confirmation": not args.no_run_confirmation,
        "confirmation_input_prompt": args.input_prompt or "",
    }])[0]
    if any(item.get("id") == button["id"] or item.get("action_id") == args.action_id for item in buttons):
        raise FileExistsError("An action with the same name already exists in the project")
    normalize_quick_buttons([*buttons, button])
    root = Path(project["path"]).resolve()
    from services.project_storage import data_directory
    action_root = data_directory(root) / "actions" / args.action_id
    await asyncio.to_thread(action_root.mkdir, parents=True, exist_ok=False)
    script = action_root / script_file.name
    metadata = action_root / "action.json"
    try:
        await asyncio.to_thread(script.write_text, script_content, encoding="utf-8")
        await asyncio.to_thread(metadata.write_text, json.dumps({
            "id": args.action_id,
            "interpreter": "python" if script.suffix == ".py" else "bash",
            "timeout_seconds": 0,
            "managed_service": True,
        }), encoding="utf-8")
        saved = await client.call("workstep_set_project_quick_buttons", {
            "project_id": args.project_id, "buttons": [*buttons, button], "confirm": "yes",
        })
        if saved.get("ok") is False:
            raise RuntimeError(saved["error"])
    except Exception:
        for child in (script, metadata):
            if child.exists():
                await asyncio.to_thread(child.unlink)
        await asyncio.to_thread(action_root.rmdir)
        raise
    return {"project_id": args.project_id, "action_id": args.action_id,
            "script_path": str(script.relative_to(root))}


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def _nonnegative_int(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be nonnegative")
    return number


def _output_fields(value: str) -> tuple[str, ...]:
    fields = tuple(field.strip() for field in value.split(","))
    if any(not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", field) for field in fields):
        raise argparse.ArgumentTypeError("use comma-separated top-level field names")
    return tuple(dict.fromkeys(fields))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="workstep",
        description="Manage WorkStep projects and tasks through the local daemon.",
    )
    parser.add_argument(
        "--url",
        default=os.environ.get("WORKSTEP_DAEMON_URL", DEFAULT_DAEMON_URL),
        help="daemon base URL (default: %(default)s)",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    def add_json(sub: argparse.ArgumentParser, *, list_output: bool = False) -> None:
        sub.add_argument(
            "--json",
            action="store_true",
            help="compact single-line JSON output",
        )
        if list_output or sub.prog.endswith(" get"):
            sub.add_argument("--fields", type=_output_fields,
                             help="select comma-separated top-level resource fields; absent fields are omitted")
        if list_output:
            sub.add_argument("--limit", type=_positive_int, help="maximum output items (local slicing)")
            sub.add_argument("--offset", type=_nonnegative_int, help="skip output items (local slicing)")
            sub.add_argument(
                "--verbose", action="store_true",
                help="include full data instead of list summaries",
            )

    message = subparsers.add_parser('message', help='read or send project chat messages')
    message_sub = message.add_subparsers(dest='subcommand', required=True)
    message_get = message_sub.add_parser('get', help='read one persisted message without memory search')
    message_get.add_argument('--session', dest='session_id', required=True)
    message_get.add_argument('--message', dest='message_id', required=True)
    message_get.add_argument('--project', dest='project_id', help='explicit project ID for direct lookup')
    add_json(message_get)
    message_send = message_sub.add_parser('send', help='queue a turn in an existing project conversation')
    message_send.add_argument('--project', dest='project_id', required=True)
    message_send.add_argument('--session', dest='session_id', required=True)
    message_send.add_argument('--content', required=True)
    message_send.add_argument('--idempotency-key', help='stable key for retries against the same daemon')
    add_json(message_send)

    session = subparsers.add_parser('session', help='manage ordinary project conversations')
    session_sub = session.add_subparsers(dest='subcommand', required=True)
    session_archive = session_sub.add_parser('archive', help='archive one idle project conversation')
    session_archive.add_argument('--project', dest='project_id', required=True)
    session_archive.add_argument('--session', dest='session_id', required=True)
    add_json(session_archive)

    memory = subparsers.add_parser('memory', help='search memory with intent-derived text clues or date bounds')
    memory_sub = memory.add_subparsers(dest='subcommand', required=True,metavar='{search,history,read,preferences}')
    preferences = memory_sub.add_parser('preferences', help='list saved user preferences')
    preference_target = preferences.add_mutually_exclusive_group()
    preference_target.add_argument('--sender-id', help='list preferences for the specified sender ID')
    preference_target.add_argument('--sender-name', help='search preferences by exact display name across sender IDs (host only)')
    preference_target.add_argument('--self', dest='self_only', action='store_true', default=None,
                                   help='list preferences for the current message sender')
    preferences.add_argument('--cursor', type=_nonnegative_int, default=0)
    preferences.add_argument('--limit', type=_positive_int, default=20)
    add_json(preferences)
    for operation in ('search', 'history', 'read', 'pending'):
        reader = memory_sub.add_parser(operation)
        if operation != 'pending':
            reader.add_argument('--project',dest='filter_project_id',default='',help='restrict to this project ID; default searches all accessible projects')
            reader.add_argument('--session',dest='filter_session_id',default='',help=argparse.SUPPRESS)
            reader.add_argument('--limit', type=_positive_int, default=2400 if operation == 'read' else 20)
        if operation == 'read':
            reader.add_argument('--id', dest='memory_id', required=True)
            reader.add_argument('--offset', type=_nonnegative_int, default=0)
            reader.add_argument('--events', action='store_true')
        elif operation != 'pending':
            if operation == 'search':
                reader.add_argument('--query', default='')
                reader.add_argument('--knowledge-only', action='store_true', default=None,
                                    help='search organized knowledge only, including when date bounds are supplied')
                for dimension in ('person','event','object','place','time'):
                    reader.add_argument('--'+dimension, default='', help='exact typed entity name or alias; combine dimensions with AND; --time is a stored tag')
                reader.add_argument('--relation', default='', help='literal relationship substring, anchored to selected person/object; implies knowledge search')
                reader.add_argument('--with-sources', dest='include_sources', action='store_true', help='also fetch bounded original message bodies for returned evidence; never event logs')
                reader.add_argument('--source-chars', type=_positive_int, default=2400, help='characters per original body, maximum 6000; total response body budget 12000')
            reader.add_argument('--cursor', type=_nonnegative_int, default=0)
            reader.add_argument('--snapshot', default='')
            reader.add_argument('--since')
            reader.add_argument('--before')
            reader.add_argument('--period', default='')
            reader.add_argument('--timezone', dest='timezone_name', default='Asia/Shanghai')
        reader.add_argument('--verbose', action='store_true', help='include full memory response and internal metadata')
        add_json(reader)

    person = subparsers.add_parser('digital-hub', aliases=['digital-person'], help='query digital hub identity, manage standing memory, trigger reflection, or delegate work')
    person_sub = person.add_subparsers(dest='subcommand', required=True)
    add_json(person_sub.add_parser('info', help='read digital hub name, role, level, experience, statistics and available skills'))
    calendar = person_sub.add_parser('calendar', help='query or manage Markdown schedules and due reminders')
    calendar_sub = calendar.add_subparsers(dest='calendar_action', required=True)
    add_json(calendar_sub.add_parser('targets'))
    operations=calendar_sub.add_parser('operation').add_subparsers(dest='operation_action',required=True)
    for action in ('get','cancel','resume'):
        item=operations.add_parser(action);item.add_argument('--id',dest='operation_id',required=True);add_json(item)
    batch=calendar_sub.add_parser('create-batch')
    for flag in ('target','start-date','end-date','time','request-id'):
        batch.add_argument('--'+flag,required=True)
    batch.add_argument('--timezone',dest='timezone_name',default='UTC')
    batch.add_argument('--duration-minutes',type=int,default=30)
    batch.add_argument('--reminder-minutes',type=int,default=0)
    batch.add_argument('--exclude-dates',default='')
    batch.add_argument('--project',dest='origin_project_id')
    batch.add_argument('--session',dest='origin_session_id')
    text=batch.add_mutually_exclusive_group(required=True);text.add_argument('--content');text.add_argument('--content-file');add_json(batch)
    deletion=calendar_sub.add_parser('delete-occurrences')
    for flag in ('target','plan','dates','request-id'):deletion.add_argument('--'+flag,required=True)
    deletion.add_argument('--project',dest='origin_project_id')
    deletion.add_argument('--session',dest='origin_session_id')
    add_json(deletion)
    calendar_list = calendar_sub.add_parser('list')
    calendar_list.add_argument('--target',default='internal')
    for flag in ('since','before'):
        calendar_list.add_argument('--'+flag, help='timezone-aware ISO8601 time')
    calendar_list.add_argument('--limit',type=int,default=200)
    calendar_list.add_argument('--offset',type=int,default=0)
    add_json(calendar_list)
    for action in ('get','delete','remind'):
        item = calendar_sub.add_parser(action)
        item.add_argument('--target',default='internal')
        item.add_argument('--project',dest='origin_project_id')
        item.add_argument('--session',dest='origin_session_id')
        item.add_argument('--id',dest='event_id',required=True)
        if action != 'get':
            item.add_argument('--revision',required=True)
        if action == 'remind':
            item.add_argument('--early',action='store_true',help='reflection advance notice for an event starting within 30 minutes')
        add_json(item)
    for action in ('create','update'):
        item = calendar_sub.add_parser(action)
        item.add_argument('--target',default='internal')
        item.add_argument('--project',dest='origin_project_id')
        item.add_argument('--session',dest='origin_session_id')
        if action == 'update':
            item.add_argument('--id',dest='event_id',required=True)
            item.add_argument('--revision',required=True)
            item.add_argument('--request-id')
        content = item.add_mutually_exclusive_group(required=True)
        content.add_argument('--content')
        content.add_argument('--content-file')
        item.add_argument('--at',dest='starts_at',required=True,help='timezone-aware ISO8601 start time; minute precision')
        item.add_argument('--timezone',dest='timezone_name',default='UTC')
        item.add_argument('--reminder-minutes',type=int,default=0)
        item.add_argument('--duration-minutes',type=int)
        if action == 'create':
            item.add_argument('--idempotency-key',dest='request_id')
        add_json(item)
    identity = person_sub.add_parser('identity', help='resume identity setup or explicitly reset it for later edits')
    identity_sub = identity.add_subparsers(dest='identity_action', required=True)
    add_json(identity_sub.add_parser('status'))
    add_json(identity_sub.add_parser('reset', help='start a draft, preserving the effective identity until confirmation'))
    answer = identity_sub.add_parser('answer')
    answer.add_argument('--revision', required=True)
    answer.add_argument('--field', required=True, choices=('name', 'role', 'personality', 'duties'))
    answer_value = answer.add_mutually_exclusive_group(required=True)
    answer_value.add_argument('--value')
    answer_value.add_argument('--skip', action='store_true')
    add_json(answer)
    collect = identity_sub.add_parser('collect', help='record all identity fields explicitly expressed in one reply')
    collect.add_argument('--revision', required=True)
    for field in ('name', 'role', 'personality', 'duties'):
        collect.add_argument('--'+field)
    add_json(collect)
    for action in ('pause', 'resume'):
        transition = identity_sub.add_parser(action)
        transition.add_argument('--revision', required=True)
        add_json(transition)
    confirm_identity = identity_sub.add_parser('confirm', help='save only after the user approves the displayed summary')
    confirm_identity.add_argument('--revision', required=True)
    add_json(confirm_identity)
    voice = person_sub.add_parser('voice', help='list available local voices and save the host playback voice')
    voice_sub = voice.add_subparsers(dest='voice_action', required=True)
    add_json(voice_sub.add_parser('list', help='read current voice and local model availability'))
    voice_set = voice_sub.add_parser('set', help='save a listed voice for subsequent playback')
    voice_set.add_argument('--voice', required=True, help='voice ID from voice list')
    voice_set.add_argument('--model', dest='model_id', help='available local model ID; explicitly switches to local output')
    add_json(voice_set)

    remember = person_sub.add_parser('remember', help='append an explicitly requested standing agreement')
    remember.add_argument('--rule', required=True, help='one enduring rule on a single line')
    add_json(remember)
    standing_memory = person_sub.add_parser('standing-memory', help='read or replace the complete standing memory')
    standing_memory_sub = standing_memory.add_subparsers(dest='standing_memory_action', required=True)
    add_json(standing_memory_sub.add_parser('get', help='read the complete standing memory'))
    standing_memory_set = standing_memory_sub.add_parser('set', help='replace the complete standing memory')
    standing_memory_set.add_argument('--content', required=True, help='complete replacement text; empty string clears it')
    add_json(standing_memory_set)
    add_json(person_sub.add_parser('check', help='trigger one companion reflection in the background and return immediately'))
    add_json(person_sub.add_parser('stop', help='stop the active companion assessment cycle'))
    delegations = person_sub.add_parser('delegations', help='list recent delegations or read one by ID')
    delegation_filter = delegations.add_mutually_exclusive_group()
    delegation_filter.add_argument('--project', dest='project_id')
    delegation_filter.add_argument('--id', dest='delegation_id')
    delegations.add_argument('--session', dest='origin_session_id', help='limit results to the originating conversation')
    add_json(delegations)
    for action in ('delegate-options', 'delegate-verify'):
        capability = person_sub.add_parser(action, help='list verified delegation combinations' if action == 'delegate-options' else 'verify a project engine/model with two real toolless turns')
        capability.add_argument('--project', dest='project_id', required=True)
        capability.add_argument('--target-session', dest='target_session_id', default='')
        if action == 'delegate-verify':
            capability.add_argument('--engine', required=True)
            capability.add_argument('--model', required=True)
        add_json(capability)
    delegate = person_sub.add_parser('delegate', help='start or continue a tracked project execution session')
    delegate.add_argument('--project', dest='project_id', required=True)
    delegate.add_argument('--title', help='short task title (one line, up to 60 characters)')
    delegate.add_argument('--engine', help='engine ID from digital-hub delegate-options; omitted: inherit')
    delegate.add_argument('--model', help='verified model ID from digital-hub delegate-options; omitted: inherit')
    delegate.add_argument('--instruction', required=True)
    delegate.add_argument('--session', dest='origin_session_id', required=True)
    delegate.add_argument('--idempotency-key', dest='request_id', required=True)
    delegate_target = delegate.add_mutually_exclusive_group()
    delegate_target.add_argument('--continue-from', dest='continuation_of', help='update an existing task by its stable delegation ID')
    delegate_target.add_argument('--target-session', dest='target_session_id', help='append a round; update the chat\'s task or create one if untracked')
    delegate_target.add_argument('--workflow', dest='workflow_id', help='create and start a tracked task in this workflow')
    delegate.add_argument('--target-task', dest='target_task_id', help='track an existing workflow task; combine with --continue-from to hand off an execution conversation to this task')
    add_json(delegate)

    context = subparsers.add_parser("context", help="read current execution context")
    context_sub = context.add_subparsers(dest="subcommand", required=True)
    add_json(context_sub.add_parser("get", help="get the current WorkStep project, session, and message sender"))

    project = subparsers.add_parser("project", help="manage projects")
    project_sub = project.add_subparsers(dest="subcommand", required=True)
    project_list = project_sub.add_parser("list", help="list registered project summaries")
    add_json(project_list, list_output=True)
    project_buttons = project_sub.add_parser("quick-buttons", help="list project chat quick buttons")
    project_buttons.add_argument("--project", required=True, dest="project_id", help="project id")
    add_json(project_buttons)
    project_init = project_sub.add_parser("init", help="initialize a new project")
    project_init.add_argument("path", help="absolute path of the project directory")
    project_init.add_argument("--name", help="project name (defaults to directory name)")
    add_json(project_init)
    project_action = project_sub.add_parser("action-create", help="create a project-wide Action shortcut")
    project_action.add_argument("--project", required=True, dest="project_id")
    project_action.add_argument("--action-id", required=True, dest="action_id")
    project_action.add_argument("--title", required=True)
    project_action.add_argument("--script-file", required=True, help="local .sh/.bash/.py file to publish")
    project_action.add_argument("--cwd", choices=("task", "project", "worktrees"), default="task", dest="cwd_mode")
    project_action.add_argument("--no-run-confirmation", action="store_true")
    project_action.add_argument("--input-prompt", help="require text in the confirmation dialog and pass it as WORKSTEP_ACTION_INPUT")
    add_json(project_action)

    task = subparsers.add_parser("task", help="manage tasks")
    task_sub = task.add_subparsers(dest="subcommand", required=True)
    from task_management_cli import add_task_management_parsers
    add_task_management_parsers(task_sub, add_json)
    task_list = task_sub.add_parser("list", help="list tasks of a project")
    task_list.add_argument("--project", required=True, dest="project_id", help="project id")
    task_list.add_argument("--archived", action="store_true", help="list archived tasks only")
    task_list.add_argument("--status", help="filter by exact task status")
    task_list.add_argument("--workflow", dest="workflow_id", help="filter by workflow id")
    add_json(task_list, list_output=True)
    task_get = task_sub.add_parser("get", help="get one task")
    task_get.add_argument("--project", required=True, dest="project_id", help="project id")
    task_get.add_argument("--task", required=True, dest="task_id", help="task id")
    add_json(task_get)
    for operation in ('history', 'reviews'):
        reader = task_sub.add_parser(operation, help=f'read task {operation}')
        reader.add_argument('--project', required=True, dest='project_id')
        reader.add_argument('--task', required=True, dest='task_id')
        if operation == 'history':
            reader.add_argument('--limit', type=int, default=50, choices=range(1, 301), metavar='1..300')
            reader.add_argument('--offset', type=int, default=0)
        add_json(reader)
    for action, help_text in (
        ("step-message", "inject a message into a running step"),
        ("step-stop", "request cancellation of one step"),
        ("step-handoff", "prepare smart context handoff without starting the step"),
        ("step-start", "start a step and downstream with a message (stops the old task runner)"),
    ):
        step_control = task_sub.add_parser(action, help=help_text)
        step_control.add_argument("--project", required=True, dest="project_id")
        step_control.add_argument("--task", required=True, dest="task_id")
        step_control.add_argument("--step", required=True, dest="step_key")
        if action not in {"step-stop", "step-handoff"}:
            step_control.add_argument("--content", required=True, help="step message")
        if action == "step-message":
            step_control.add_argument("--as-guidance", action="store_true", help="also retain for later attempts")
        if action == "step-start":
            step_control.add_argument("--handoff", choices=("smart",), help="authorize smart context handoff before starting")
            step_control.add_argument("--request-id", help="stable idempotency key; required with --handoff")
            step_control.add_argument("--reset-session", action="store_true", help="start a fresh engine session")
        add_json(step_control)
    task_create = task_sub.add_parser("create", help="create a task")
    task_create.add_argument("--project", required=True, dest="project_id", help="project id")
    task_create.add_argument("--title", required=True, help="task title")
    task_create.add_argument("--cwd", help="working directory (defaults to project path)")
    task_create.add_argument("--desc", dest="description", help="task description")
    task_create.add_argument("--workflow", dest="workflow_id", help="target workflow id")
    task_create.add_argument("--start-step", dest="start_step_key", help="workflow step key to start from")
    task_create.add_argument("--engine", dest="execution_engine_override", help="engine ID for steps without an explicit engine")
    task_create.add_argument("--no-auto-start", action="store_true", help="create without starting, regardless of workflow defaults")
    add_json(task_create)
    task_run = task_sub.add_parser("run", help="start an existing task")
    task_run.add_argument("--project", required=True, dest="project_id")
    task_run.add_argument("--task", required=True, dest="task_id")
    task_run.add_argument("--prompt", default="")
    add_json(task_run)
    task_repos = task_sub.add_parser("repos", help="list project Git repositories")
    task_repos.add_argument("--project", required=True, dest="project_id")
    add_json(task_repos)
    task_worktrees = task_sub.add_parser("worktrees", help="list a task's Git worktrees")
    task_worktrees.add_argument("--project", required=True, dest="project_id")
    task_worktrees.add_argument("--task", required=True, dest="task_id")
    add_json(task_worktrees)
    task_worktree_add = task_sub.add_parser("worktree-add", help="create a Git worktree for a task")
    task_worktree_add.add_argument("--project", required=True, dest="project_id")
    task_worktree_add.add_argument("--task", required=True, dest="task_id")
    task_worktree_add.add_argument("--repository", required=True, dest="repository_id")
    task_worktree_add.add_argument("--alias", required=True)
    task_worktree_add.add_argument("--base", default="HEAD", dest="base_ref")
    task_worktree_add.add_argument("--branch", dest="branch_name", help="new branch name (defaults to workstep/<task>/<alias>)")
    add_json(task_worktree_add)

    workflow = subparsers.add_parser("workflow", help="inspect project workflows")
    workflow_sub = workflow.add_subparsers(dest="subcommand", required=True)
    workflow_create = workflow_sub.add_parser("create", help="create a workflow from canvas JSON")
    workflow_create.add_argument("--project", required=True, dest="project_id")
    workflow_create.add_argument("--name", required=True)
    workflow_create.add_argument("--steps-file", required=True, help="UTF-8 JSON file containing nodes and connections")
    add_json(workflow_create)
    workflow_update = workflow_sub.add_parser("update", help="update an existing workflow name or canvas")
    workflow_update.add_argument("--project", required=True, dest="project_id")
    workflow_update.add_argument("--workflow", required=True, dest="workflow_id")
    workflow_update.add_argument("--name")
    workflow_update.add_argument("--steps-file", help="UTF-8 JSON file containing the complete canvas")
    add_json(workflow_update)
    workflow_list = workflow_sub.add_parser("list", help="list workflows of a project")
    workflow_list.add_argument("--project", required=True, dest="project_id", help="project id")
    add_json(workflow_list, list_output=True)
    workflow_get = workflow_sub.add_parser("get", help="get one workflow with its steps")
    workflow_get.add_argument("--project", required=True, dest="project_id", help="project id")
    workflow_get.add_argument("--workflow", required=True, dest="workflow_id", help="workflow id")
    add_json(workflow_get)
    workflow_buttons = workflow_sub.add_parser("quick-buttons", help="list workflow, stage and inherited project quick buttons")
    workflow_buttons.add_argument("--project", required=True, dest="project_id", help="project id")
    workflow_buttons.add_argument("--workflow", required=True, dest="workflow_id", help="workflow id")
    add_json(workflow_buttons)
    workflow_action = workflow_sub.add_parser("action-create", help="create a workflow Action shortcut")
    workflow_action.add_argument("--project", required=True, dest="project_id")
    workflow_action.add_argument("--workflow", required=True, dest="workflow_id")
    workflow_action.add_argument("--action-id", required=True, dest="action_id")
    workflow_action.add_argument("--title", required=True)
    workflow_action.add_argument("--script-file", required=True, help="local .sh/.bash/.py file to publish")
    workflow_action.add_argument("--cwd", choices=("task", "project", "worktrees"), default="task", dest="cwd_mode")
    workflow_action.add_argument("--no-run-confirmation", action="store_true", help="run button without a separate confirmation dialog")
    workflow_action.add_argument("--input-prompt", help="require text in the confirmation dialog and pass it as WORKSTEP_ACTION_INPUT")
    workflow_action.add_argument("--overwrite", action="store_true", help="replace the existing workflow Action with the same ID")
    add_json(workflow_action)

    channel = subparsers.add_parser("channel", help="send messages through channel bots")
    channel_sub = channel.add_subparsers(dest="subcommand", required=True)
    add_json(channel_sub.add_parser("list", help="list configured bots"), list_output=True)
    channel_sessions = channel_sub.add_parser("sessions", help="list active channel conversation recipients")
    channel_sessions.add_argument("--project", dest="project_id", required=True)
    add_json(channel_sessions)
    channel_bind = channel_sub.add_parser("bind", help="bind the current group session to a task")
    channel_bind.add_argument("--session", dest="session_id", required=True)
    channel_bind.add_argument("--project", dest="project_id", required=True)
    channel_bind.add_argument("--task", dest="task_id", required=True)
    add_json(channel_bind)
    channel_unbind = channel_sub.add_parser("unbind", help="remove a task's discussion-group binding")
    for option, field in (("project", "project_id"), ("task", "task_id"), ("bot", "bot_id"), ("group", "group_id")):
        channel_unbind.add_argument(f"--{option}", dest=field, required=True)
    channel_unbind.add_argument("--notify", action=argparse.BooleanOptionalAction, default=False,
                                help="send an unbind notice to the removed group")
    add_json(channel_unbind)
    channel_contacts = channel_sub.add_parser("contacts", help="search the bot's cached directory")
    channel_contacts.add_argument("--project", dest="project_id", required=True)
    channel_contacts.add_argument("--bot", dest="bot_id", required=True)
    channel_contacts.add_argument("--query", default="")
    channel_contacts.add_argument("--offset", type=int, default=0)
    channel_contacts.add_argument("--limit", type=int, default=50)
    add_json(channel_contacts)
    channel_send = channel_sub.add_parser("send", help="send a notification without starting an LLM turn")
    channel_send.add_argument("--project", dest="project_id", required=True)
    channel_send.add_argument("--text", default="")
    channel_send.add_argument("--image", action="append", default=[], help="local image file (repeatable)")
    channel_send.add_argument("--file", action="append", default=[], help="local file attachment (repeatable)")
    channel_send.add_argument("--bot", dest="bot_id")
    recipients = channel_send.add_mutually_exclusive_group(required=True)
    recipients.add_argument("--session", dest="session_id")
    recipients.add_argument("--user", dest="user_id")
    recipients.add_argument("--user-name", dest="user_name")
    recipients.add_argument("--contact", dest="contact_id")
    recipients.add_argument("--group", dest="group_id")
    add_json(channel_send)

    skill = subparsers.add_parser('skill', help='create skill drafts in the shared runtime workspace')
    skill_sub = skill.add_subparsers(dest='subcommand', required=True)
    add_json(skill_sub.add_parser('create'))

    skin = subparsers.add_parser("skin", help="create and manage declarative WorkStep skins")
    skin_sub = skin.add_subparsers(dest="subcommand", required=True)
    for action in ("list", "contract"):
        add_json(skin_sub.add_parser(action), list_output=action == "list")
    for action in ("validate", "register"):
        command = skin_sub.add_parser(action)
        command.add_argument("path")
        if action == "register": command.add_argument("--replace", action="store_true")
        add_json(command)
    for action in ("delete", "export"):
        command = skin_sub.add_parser(action)
        command.add_argument("skin_id")
        if action == "export": command.add_argument("--output", required=True)
        add_json(command)

    language = subparsers.add_parser("language", help="create and manage Runtime WorkStep language packs")
    language_sub = language.add_subparsers(dest="subcommand", required=True)
    for action in ("list", "contract"):
        add_json(language_sub.add_parser(action), list_output=action == "list")
    for action in ("validate", "register"):
        command = language_sub.add_parser(action)
        command.add_argument("path")
        if action == "register": command.add_argument("--replace", action="store_true")
        add_json(command)
    for action in ("delete", "export"):
        command = language_sub.add_parser(action)
        command.add_argument("pack_id")
        if action == "export": command.add_argument("--output", required=True)
        add_json(command)

    engine = subparsers.add_parser("engine", help="manage engines")
    engine_sub = engine.add_subparsers(dest="subcommand", required=True)
    add_json(engine_sub.add_parser("list", help="list installed LLM engines"), list_output=True)
    tested = engine_sub.add_parser("tested-models", help="list tested roundtable engine/model/provider choices")
    tested.add_argument("--project", dest="project_id", required=True)
    add_json(tested)
    models = engine_sub.add_parser('models', help='discover native or saved provider model IDs')
    models.add_argument('--engine', dest='engine_id', required=True)
    models.add_argument('--project', dest='project_id', default='')
    models.add_argument('--provider', dest='provider_id', default='')
    models.add_argument('--refresh', action='store_true')
    add_json(models)

    for action in ("inspect", "install", "validate", "register", "configure"):
        command = engine_sub.add_parser(action, help=f"{action} a custom engine Python file or package directory")
        command.add_argument("path")
        if action in {"install", "validate"}:
            command.add_argument("--no-wait", action="store_true", help="return operation ID immediately")
        if action == "register":
            command.add_argument("--replace", action="store_true")
        if action == "configure":
            command.add_argument("--config-file", required=True, help="JSON with values, clear, confirmed, provider_id and model")
        add_json(command)
    for action in ("disable", "enable", "rollback", "export"):
        command = engine_sub.add_parser(action)
        command.add_argument("engine_id")
        if action == "export":
            command.add_argument("--output", required=True)
        add_json(command)
    for action in ("operation", "stop"):
        command = engine_sub.add_parser(action)
        command.add_argument("operation_id")
        add_json(command)

    schedule = subparsers.add_parser("schedule", help="manage project schedules")
    schedule_sub = schedule.add_subparsers(dest="subcommand", required=True)

    schedule_list = schedule_sub.add_parser("list", help="list schedules")
    schedule_list.add_argument("--project", required=True, dest="project_id")
    schedule_list.add_argument("--target", choices=("project", "task", "session"), dest="target_type")
    schedule_list.add_argument("--task", dest="target_task_id")
    schedule_list.add_argument("--session", dest="target_session_id")
    add_json(schedule_list, list_output=True)
    schedule_get = schedule_sub.add_parser("get", help="get one schedule")
    schedule_get.add_argument("--project", required=True, dest="project_id")
    schedule_get.add_argument("--schedule", required=True, dest="schedule_id")
    add_json(schedule_get)

    notification_options = schedule_sub.add_parser("notification-options", help="list project notification destinations and task defaults")
    notification_options.add_argument("--project", required=True, dest="project_id")
    notification_options.add_argument("--task", dest="target_task_id")
    add_json(notification_options)
    retry_notification = schedule_sub.add_parser("retry-notification", help="retry only a failed occurrence notification")
    retry_notification.add_argument("--project", required=True, dest="project_id")
    retry_notification.add_argument("--schedule", required=True, dest="schedule_id")
    retry_notification.add_argument("--run", required=True, dest="run_id")
    add_json(retry_notification)

    def add_schedule_fields(target, *, creating: bool) -> None:
        target.add_argument("--project", required=True, dest="project_id")
        if not creating:
            target.add_argument("--schedule", required=True, dest="schedule_id")
        target.add_argument("--target", choices=("project", "task", "session"), dest="target_type")
        target.add_argument("--task", dest="target_task_id")
        target.add_argument("--session", dest="target_session_id")
        if creating:
            target.add_argument("--idempotency-key", help="stable source message or request key")
        target.add_argument("--notify", action=argparse.BooleanOptionalAction, default=None, help="notify channel when this occurrence finishes")
        target.add_argument("--notify-session", help="project channel session id")
        target.add_argument("--notify-bot", help="bot id for a task-bound group")
        target.add_argument("--notify-group", help="task-bound platform group id")
        target.add_argument("--stop-condition", choices=("manual", "task-terminal"))
        target.add_argument("--workflow", dest="workflow_id")
        target.add_argument("--name", required=creating)
        target.add_argument("--title")
        target.add_argument("--desc", dest="description")
        target.add_argument("--timezone", help="IANA timezone (default: UTC)")
        target.add_argument("--start-step")
        target.add_argument("--review-overrides", help="JSON object")
        target.add_argument(
            "--mode", choices=("static", "agent"),
            default="static" if creating else None,
        )
        target.add_argument("--instruction", help="agent-mode 生成指令")
        target.add_argument(
            "--candidates",
            help="agent-mode 候选流程 id，逗号分隔；缺省表示项目全部流程",
        )
        target.add_argument("--retry-count", type=int)
        target.add_argument(
            "--execution", choices=("workflow", "immediate", "manual"),
            default="workflow" if creating else None,
        )
        target.add_argument(
            "--overlap", choices=("skip", "parallel", "queue"),
            default="skip" if creating else None,
        )
        rule = target.add_mutually_exclusive_group(required=creating)
        rule.add_argument("--after", help="one-time relative delay, e.g. 30m or 2h")
        rule.add_argument("--at", help="one-time ISO date/time")
        rule.add_argument("--cron", help="five-field cron expression")
        rule.add_argument("--every-minutes", type=int)
        add_json(target)

    add_schedule_fields(schedule_sub.add_parser("create", help="create schedule"), creating=True)
    add_schedule_fields(schedule_sub.add_parser("update", help="update schedule"), creating=False)
    for action in ("pause", "resume", "delete"):
        command = schedule_sub.add_parser(action, help=f"{action} schedule")
        command.add_argument("--project", required=True, dest="project_id")
        command.add_argument("--schedule", required=True, dest="schedule_id")
        add_json(command)
    schedule_runs = schedule_sub.add_parser("runs", help="list schedule runs")
    schedule_runs.add_argument("--project", required=True, dest="project_id")
    schedule_runs.add_argument("--schedule", required=True, dest="schedule_id")
    schedule_runs.add_argument("--limit", type=int, default=50)
    schedule_runs.add_argument("--offset", type=int, default=0)
    add_json(schedule_runs)

    return parser


async def dispatch(args: argparse.Namespace, client: WorkstepClient | None = None) -> dict | list:
    """Filter, slice and project CLI output without changing the daemon contract."""
    result = await _dispatch(args, client)
    if isinstance(result, dict) and result.get("ok") is False:
        return result
    if args.command == 'memory' and args.subcommand != 'preferences' and not args.verbose:
        from cli_memory_output import compact
        return compact(result, args.subcommand, events=getattr(args, 'events', False), query=getattr(args, 'query', ''))
    fields = getattr(args, "fields", None)
    if args.subcommand != "list":
        if fields and isinstance(result, dict):
            return {field: result[field] for field in fields if field in result}
        return result
    key, summary_fields = LIST_FIELDS[args.command]
    if key and (not isinstance(result, dict) or key not in result):
        return result
    items = result[key] if key else result
    if not isinstance(items, list):
        return result
    filtered = False
    if args.command == "task":
        for option, field in (("status", "status"), ("workflow_id", "workflow_id")):
            value = getattr(args, option, None)
            if value is not None:
                items = [item for item in items if item.get(field) == value]
                filtered = True
    limit, offset = getattr(args, "limit", None), getattr(args, "offset", None)
    paginated = limit is not None or offset is not None
    total = len(items)
    start = offset or 0
    if paginated:
        items = items[start: start + limit if limit is not None else None]
    if fields is None and not getattr(args, "verbose", False):
        fields = summary_fields
    if fields is not None:
        items = [{field: item[field] for field in fields if field in item} for item in items]
    output = {**result, key: items} if key else items
    if paginated:
        if key is None:
            output = {"items": items}
        output.update(total=total, offset=start, remaining=max(0, total - start - len(items)))
    elif filtered and isinstance(output, dict) and "total" in output:
        output["total"] = total
    return output


async def _dispatch(args: argparse.Namespace, client: WorkstepClient | None = None) -> dict | list:
    """Resolve a parsed command to one tool call and return its JSON result."""
    client = client or WorkstepClient(base_url=args.url)
    command = args.command
    if command == 'session' and args.subcommand == 'archive':
        return await client.call('workstep_archive_chat_session', {
            'project_id': args.project_id, 'session_id': args.session_id, 'confirm': 'yes',
        })
    if command == 'message':
        if args.subcommand == 'send':
            return await client.call('workstep_send_message', {
                'project_id': args.project_id, 'session_id': args.session_id,
                'content': args.content, 'idempotency_key': args.idempotency_key,
                'confirm': 'yes',
            })
        return await client.call('workstep_get_message', {
            'session_id': args.session_id, 'message_id': args.message_id,
            **({'project_id': args.project_id} if args.project_id else {}),
        })
    if command == 'memory':
        if args.subcommand == 'preferences':
            return await client.call('workstep_memory_preferences', {
                'cursor': args.cursor, 'limit': args.limit, 'sender_id': args.sender_id, 'self_only': args.self_only,
                'sender_name': args.sender_name,
            })
        if args.subcommand == 'pending':
            return await client.call('workstep_memory_pending', {})
        fields = ('filter_project_id', 'filter_session_id', 'limit', 'memory_id', 'offset', 'events') if args.subcommand == 'read' else (
            'filter_project_id', 'filter_session_id', 'limit', 'query', 'cursor', 'snapshot', 'since', 'before', 'period', 'timezone_name', 'include_sources', 'source_chars', 'person', 'event', 'object', 'place', 'time', 'relation', 'knowledge_only')
        operation = 'search' if args.subcommand == 'history' else args.subcommand
        return await client.call('workstep_memory_' + operation, {
            key: getattr(args, key) for key in fields if getattr(args, key, None) is not None})
    if command in ('digital-hub', 'digital-person'):
        if args.subcommand == 'calendar':
            action = args.calendar_action
            if action=='targets':return await client.call('workstep_list_calendar_targets',{})
            if action=='operation':return await client.call('workstep_'+args.operation_action+'_calendar_operation',{'operation_id':args.operation_id,**({'confirm':'yes'} if args.operation_action!='get' else {})})
            if action in ('create-batch','delete-occurrences') or getattr(args,'target','internal')!='internal':
                import uuid
                from datetime import datetime,timedelta,timezone
                command={'action':{'create-batch':'create','delete-occurrences':'delete','list':'query','get':'query'}.get(action,action),'target_id':args.target,'request_id':getattr(args,'request_id',None) or str(uuid.uuid4()),'confirm':'yes'}
                for field in ('event_id','revision','timezone_name','starts_at','reminder_minutes','duration_minutes','origin_project_id','origin_session_id'):
                    if getattr(args,field,None) is not None:command[field]=getattr(args,field)
                if action in ('create','update','create-batch'):
                    command['content']=await asyncio.to_thread(Path(args.content_file).read_text,encoding='utf-8') if args.content_file else args.content
                if action=='create-batch':
                    command['schedule']={key:getattr(args,key) for key in ('start_date','end_date','time','timezone_name')}
                    command['exclude_dates']=[value for value in args.exclude_dates.split(',') if value]
                if action=='update':command['draft']={key:command[key] for key in ('content','starts_at','timezone_name','reminder_minutes')}
                if action=='delete-occurrences':command.update(plan_id=args.plan,dates=args.dates.split(','))
                if action=='list':command.update(since=args.since or datetime.now(timezone.utc).isoformat(),before=args.before or (datetime.now(timezone.utc)+timedelta(days=30)).isoformat())
                if action=='remind':raise ValueError('Use the system calendar reminder; WorkStep does not duplicate it')
                return await client.call('workstep_submit_calendar_operation',command)
            if action == 'list':
                return await client.call('workstep_list_digital_hub_calendar',{
                    key:getattr(args,key) for key in ('since','before','limit','offset') if getattr(args,key,None) is not None})
            arguments = {key:getattr(args,key) for key in ('event_id','revision','starts_at','timezone_name','reminder_minutes','request_id','early') if getattr(args,key,None) is not None}
            if action in ('create','update'):
                if args.content_file:
                    arguments['content'] = await asyncio.to_thread(Path(args.content_file).read_text,encoding='utf-8')
                else:
                    arguments['content'] = args.content
            if action != 'get':
                arguments['confirm'] = 'yes'
            return await client.call('workstep_'+action+'_digital_hub_calendar_event',arguments)
        if args.subcommand == 'identity':
            if args.identity_action == 'status':
                return await client.call('workstep_get_digital_hub_identity_setup', {})
            if args.identity_action == 'collect':
                return await client.call('workstep_set_digital_hub_identity', {
                    'action':'answer', 'revision':args.revision, 'confirm':'yes',
                    'answers':{key:getattr(args,key) for key in ('name','role','personality','duties') if getattr(args,key) is not None},
                })
            return await client.call('workstep_set_digital_hub_identity', {
                'action': args.identity_action, 'confirm': 'yes',
                **{key: getattr(args, key) for key in ('revision', 'field', 'value', 'skip')
                   if getattr(args, key, None) is not None},
            })
        if args.subcommand == 'voice':
            if args.voice_action == 'list':
                return await client.call('workstep_list_digital_hub_voices', {})
            return await client.call('workstep_select_digital_hub_voice', {
                'voice': args.voice, **({'model_id': args.model_id} if args.model_id else {}), 'confirm': 'yes',
            })
        if args.subcommand == 'info':
            return await client.call('workstep_get_digital_hub_info', {})
        if args.subcommand == 'remember':
            return await client.call('workstep_remember_digital_person_rule', {'rule': args.rule, 'confirm': 'yes'})
        if args.subcommand == 'standing-memory':
            if args.standing_memory_action == 'get':
                return await client.call('workstep_get_digital_hub_standing_memory', {})
            return await client.call('workstep_update_digital_hub_standing_memory',
                                     {'standing_agreements': args.content, 'confirm': 'yes'})
        if args.subcommand == 'check':
            return await client.call('workstep_check_digital_person', {'background': True, 'confirm': 'yes'})
        if args.subcommand == 'stop':
            return await client.call('workstep_stop_digital_person_check', {'confirm':'yes'})
        if args.subcommand in ('delegate-options', 'delegate-verify'):
            arguments = {key: getattr(args, key) for key in ('project_id', 'target_session_id')}
            if args.subcommand == 'delegate-verify':
                return await client.call('workstep_verify_delegation_combination', {
                    **arguments, 'engine': args.engine, 'model': args.model, 'confirm': 'yes'})
            return await client.call('workstep_list_delegation_combinations', arguments)
        if args.subcommand == 'delegations':
            return await client.call('workstep_list_digital_person_delegations', {
                key: getattr(args, key) for key in ('project_id', 'origin_session_id', 'delegation_id')
                if getattr(args, key, None) is not None})
        return await client.call('workstep_delegate_digital_person', {
            **{key: getattr(args, key) for key in ('project_id', 'title', 'instruction', 'origin_session_id', 'request_id', 'continuation_of', 'target_session_id', 'engine', 'model', 'workflow_id', 'target_task_id')
               if getattr(args, key) is not None}, 'confirm': 'yes'})
    if command == "context":
        from services.conversation_context import active_conversation_sender, current_conversation

        context = current_conversation()
        if 'message_id' not in context:
            return context
        project, session = context['project_id'], context['session_id']
        sender = active_conversation_sender(project, session)
        if not sender:
            sender = await client.call('workstep_memory_sender', {})
        if sender.get('ok') is False:
            return sender
        return {'project_id': project, 'session_id': session, **sender}

    if command == "channel":
        if args.subcommand == "list":
            return await client.call("workstep_list_channel_bots", {})
        if args.subcommand == "contacts":
            return await client.call("workstep_search_channel_contacts", {
                key: getattr(args, key) for key in ("bot_id", "project_id", "query", "offset", "limit")})
        if args.subcommand == "sessions":
            return await client.call("workstep_list_channel_sessions", {"project_id": args.project_id})
        if args.subcommand == "bind":
            return await client.call("workstep_bind_channel_group", {
                "session_id": args.session_id, "project_id": args.project_id,
                "task_id": args.task_id, "confirm": "yes",
            })
        if args.subcommand == "unbind":
            return await client.call("workstep_unbind_channel_group", {
                **{key: getattr(args, key) for key in ("project_id", "task_id", "bot_id", "group_id", "notify")},
                "confirm": "yes",
            })
        if (args.session_id and args.bot_id) or (not args.session_id and not args.bot_id):
            raise ValueError("Sending by session requires only --session; when specifying --user or --group, --bot must also be specified")
        arguments = {"project_id": args.project_id, "text": args.text, "confirm": "yes"}
        arguments.update({key: getattr(args, key) for key in ("session_id", "bot_id", "user_id", "group_id", "user_name", "contact_id") if getattr(args, key)})
        if not args.text.strip() and not args.image and not args.file:
            raise ValueError("Provide at least one of --text, --image, or --file")
        if len(args.image) + len(args.file) > 10:
            raise ValueError("Maximum of 10 attachments can be sent at a time")
        attachments = []
        for kind, paths in (("image", args.image), ("file", args.file)):
            for path in paths:
                import base64
                def read_attachment():
                    source = Path(path)
                    limit = (2 if kind == "image" else 20) * 1024 * 1024
                    with source.open("rb") as stream:
                        data = stream.read(limit + 1)
                    if not data or len(data) > limit:
                        raise ValueError("Attachment is empty or exceeds channel size limit")
                    return source.name, base64.b64encode(data).decode("ascii")
                name, encoded = await asyncio.to_thread(read_attachment)
                uploaded = await client.call("workstep_upload_channel_attachment", {
                    "project_id": args.project_id, "filename": name,
                    "data_url": "data:application/octet-stream;base64," + encoded, "confirm": "yes",
                })
                if uploaded.get("ok") is False:
                    return uploaded
                if not uploaded.get("url"):
                    return {"ok": False, "error": "Attachment upload did not return a path"}
                attachments.append({"kind": kind, "path": uploaded["url"]})
        if attachments:
            arguments["attachments"] = attachments
        return await client.call("workstep_send_channel_message", arguments)
    if command == "project":
        if args.subcommand == "list":
            return await client.call("workstep_list_projects", {})
        if args.subcommand == "quick-buttons":
            return await client.call("workstep_get_project_quick_buttons", {"project_id": args.project_id})
        if args.subcommand == "init":
            return await client.call(
                "workstep_create_project",
                {"path": args.path, "name": args.name, "confirm": "yes"},
            )
        if args.subcommand == "action-create":
            script_file = Path(args.script_file)
            script_content = await asyncio.to_thread(script_file.read_text, encoding="utf-8")
            result = await client.call("workstep_create_project_action", {
                "project_id": args.project_id,
                "action_id": args.action_id,
                "title": args.title,
                "script_path": script_file.name,
                "script_content": script_content,
                "cwd_mode": args.cwd_mode,
                "require_confirmation": not args.no_run_confirmation,
                "confirmation_input_prompt": args.input_prompt or "",
                "confirm": "yes",
            })
            if result.get("ok") is False and result.get("error") in {"Not Found", "Method Not Allowed"}:
                return await _create_project_action_on_existing_daemon(args, client, script_content)
            return result
    if command == "task":
        from task_management_cli import OPERATIONS, dispatch_task_management
        if args.subcommand in OPERATIONS:
            return await dispatch_task_management(args, client)
        step_operations = {
            "step-message": "workstep_send_step_message",
            "step-stop": "workstep_stop_step",
            "step-start": "workstep_start_step",
            "step-handoff": "workstep_handoff_step",
        }
        if args.subcommand in step_operations:
            arguments = {
                "project_id": args.project_id, "task_id": args.task_id,
                "step_key": args.step_key, "confirm": "yes",
            }
            if args.subcommand not in {"step-stop", "step-handoff"}:
                arguments["content"] = args.content
            if args.subcommand == "step-message":
                arguments["as_guidance"] = args.as_guidance
            if args.subcommand == "step-start":
                arguments["reset_session"] = args.reset_session
                if args.handoff:
                    arguments["handoff"] = args.handoff
                if args.request_id:
                    arguments["request_id"] = args.request_id
            return await client.call(step_operations[args.subcommand], arguments)
        if args.subcommand == "list":
            arguments = {"project_id": args.project_id}
            if args.archived:
                arguments["archived"] = True
            return await client.call(
                "workstep_list_tasks", arguments
            )
        if args.subcommand == "get":
            return await client.call(
                "workstep_get_task",
                {"project_id": args.project_id, "task_id": args.task_id},
            )
        if args.subcommand in ('history', 'reviews'):
            arguments = {'project_id': args.project_id, 'task_id': args.task_id}
            if args.subcommand == 'history':
                if args.offset < 0:
                    raise ValueError('--offset must be nonnegative')
                arguments.update(limit=args.limit, offset=args.offset)
            return await client.call(f'workstep_get_task_{args.subcommand}', arguments)
        if args.subcommand == "repos":
            return await client.call("workstep_list_git_repositories", {"project_id": args.project_id})
        if args.subcommand == "worktrees":
            return await client.call("workstep_get_task_workspace", {"project_id": args.project_id, "task_id": args.task_id})
        if args.subcommand == "worktree-add":
            return await client.call("workstep_add_task_worktree", {
                "project_id": args.project_id,
                "task_id": args.task_id,
                "repository_id": args.repository_id,
                "alias": args.alias,
                "base_ref": args.base_ref,
                "branch_name": args.branch_name,
                "confirm": "yes",
            })
        if args.subcommand == "run":
            return await client.call("workstep_run_task", {
                "project_id": args.project_id, "task_id": args.task_id,
                "prompt": args.prompt, "confirm": "yes",
            })
        if args.subcommand == "create":
            arguments: dict = {
                "project_id": args.project_id,
                "title": args.title,
                "confirm": "yes",
            }
            if args.cwd:
                arguments["cwd"] = args.cwd
            if args.description:
                arguments["description"] = args.description
            if args.workflow_id:
                arguments["workflow_id"] = args.workflow_id
            if args.start_step_key:
                arguments["start_step_key"] = args.start_step_key
            if args.execution_engine_override is not None:
                arguments["execution_engine_override"] = args.execution_engine_override
            if args.no_auto_start:
                arguments["auto_start"] = False
            return await client.call("workstep_create_task", arguments)
    if command == "workflow":
        arguments = {"project_id": args.project_id}
        if args.subcommand == "update":
            changes = {}
            if args.name is not None:
                changes["name"] = args.name
            if args.steps_file:
                steps = json.loads(await asyncio.to_thread(Path(args.steps_file).read_text, encoding="utf-8"))
                if not isinstance(steps, dict):
                    raise ValueError("Workflow steps must be a JSON object")
                changes["steps"] = steps
            if not changes:
                raise ValueError("Provide --name or --steps-file to update a workflow")
            return await client.call("workstep_update_workflow", {
                **arguments, "workflow_id": args.workflow_id, **changes, "confirm": "yes",
            })
        if args.subcommand == "create":
            steps = json.loads(await asyncio.to_thread(Path(args.steps_file).read_text, encoding="utf-8"))
            if not isinstance(steps, dict):
                raise ValueError("Workflow steps must be a JSON object")
            return await client.call("workstep_create_workflow", {
                **arguments, "name": args.name, "steps": steps, "confirm": "yes",
            })
        if args.subcommand == "list":
            return await client.call("workstep_list_workflows", arguments)
        if args.subcommand == "get":
            return await client.call(
                "workstep_get_workflow",
                {**arguments, "workflow_id": args.workflow_id},
            )
        if args.subcommand == "quick-buttons":
            workflow = await client.call("workstep_get_workflow", {**arguments, "workflow_id": args.workflow_id})
            if workflow.get("ok") is False:
                return workflow
            project_buttons = await client.call("workstep_get_project_quick_buttons", arguments)
            if project_buttons.get("ok") is False:
                return project_buttons
            steps = workflow.get("steps") or {}
            selected_ids = steps.get("projectQuickButtonIds")
            inherit_all = not isinstance(selected_ids, list) and steps.get("inheritProjectQuickButtons") is True
            inherited = [
                button for button in project_buttons["buttons"]
                if inherit_all or (isinstance(selected_ids, list) and button.get("id") in selected_ids)
            ]
            return {
                "project_id": args.project_id,
                "workflow_id": args.workflow_id,
                "workflow_buttons": steps.get("quickButtons", []),
                "stage_buttons": [
                    {"step_key": node.get("key", node.get("type", node.get("id"))),
                     "label": node.get("title"), "buttons": node["quickButtons"]}
                    for node in steps.get("nodes", steps.get("steps", []))
                    if isinstance(node, dict) and node.get("quickButtons")
                ],
                "project_button_ids": selected_ids if isinstance(selected_ids, list) else None,
                "inherit_all_project_buttons": inherit_all,
                "inherited_project_buttons": inherited,
            }
        if args.subcommand == "action-create":
            script_file = Path(args.script_file)
            script_content = await asyncio.to_thread(script_file.read_text, encoding="utf-8")
            return await client.call("workstep_create_workflow_action", {
                **arguments,
                "workflow_id": args.workflow_id,
                "action_id": args.action_id,
                "title": args.title,
                "script_path": script_file.name,
                "script_content": script_content,
                "cwd_mode": args.cwd_mode,
                "require_confirmation": not args.no_run_confirmation,
                "confirmation_input_prompt": args.input_prompt or "",
                "overwrite": args.overwrite,
                "confirm": "yes",
            })
    if command == 'skill':
        return await client.call('workstep_create_skill_draft', {'confirm': 'yes'})
    if command == "skin":
        action = args.subcommand
        arguments = {"confirm": "yes"}
        if hasattr(args, "path"):
            arguments["path"] = str(await asyncio.to_thread(Path(args.path).expanduser().resolve))
        if hasattr(args, "skin_id"): arguments["skin_id"] = args.skin_id
        if action == "register": arguments["replace"] = args.replace
        if action == "export": arguments["output"] = str(await asyncio.to_thread(Path(args.output).expanduser().resolve))
        return await client.call("workstep_skin_" + action, arguments)
    if command == "language":
        action = args.subcommand
        arguments = {"confirm": "yes"}
        if hasattr(args, "path"):
            arguments["path"] = str(await asyncio.to_thread(Path(args.path).expanduser().resolve))
        if hasattr(args, "pack_id"): arguments["pack_id"] = args.pack_id
        if action == "register": arguments["replace"] = args.replace
        if action == "export": arguments["output"] = str(await asyncio.to_thread(Path(args.output).expanduser().resolve))
        return await client.call("workstep_language_" + action, arguments)
    if command == "engine":
        action = args.subcommand
        if action == "list":
            return await client.call("workstep_list_engines", {})
        if action == "tested-models":
            return await client.call("workstep_list_tested_member_models", {"project_id": args.project_id})
        if action == 'models':
            return await client.call('workstep_list_engine_models', {
                key: getattr(args, key) for key in ('engine_id', 'project_id', 'provider_id', 'refresh')})
        arguments = {"confirm": "yes"}
        if hasattr(args, "path"):
            arguments["path"] = str(await asyncio.to_thread(Path(args.path).expanduser().resolve))
        if action == "inspect":
            return await client.call("workstep_custom_engine_inspect", arguments)
        if action == "configure":
            data = await asyncio.to_thread(Path(args.config_file).read_text, encoding="utf-8")
            payload = json.loads(data)
            if not isinstance(payload, dict) or set(payload) - {"values", "clear", "confirmed", "provider_id", "model"}:
                raise ValueError("Invalid configuration file field")
            return await client.call("workstep_custom_engine_configure", {**arguments, **payload})
        if action == "register":
            return await client.call("workstep_custom_engine_register", {**arguments, "replace": args.replace})
        if action in {"install", "validate"}:
            operation = await client.call("workstep_custom_engine_operation", {**arguments, "action": action})
            if operation.get("ok") is False or args.no_wait:
                return operation
            operation_id = operation["id"]
            try:
                while operation.get("status") == "running":
                    operation = await client.call("workstep_custom_engine_operation_get", {"operation_id": operation_id})
                    if operation.get("ok") is False:
                        return operation
                    if operation.get("status") == "running":
                        await asyncio.sleep(.5)
            except asyncio.CancelledError:
                await client.call("workstep_custom_engine_operation_stop", {"operation_id": operation_id, "confirm": "yes"})
                raise
            return operation.get("result") or {"ok": False, "operation": operation}
        if action in {"operation", "stop"}:
            return await client.call("workstep_custom_engine_operation_get" if action == "operation" else "workstep_custom_engine_operation_stop", {**arguments, "operation_id": args.operation_id})
        if action in {"disable", "enable"}:
            return await client.call("workstep_custom_engine_disable", {**arguments, "engine_id": args.engine_id, "disabled": action == "disable"})
        if action == "rollback":
            return await client.call("workstep_custom_engine_rollback", {**arguments, "engine_id": args.engine_id})
        if action == "export":
            return await client.call("workstep_custom_engine_export", {**arguments, "engine_id": args.engine_id, "output": str(Path(args.output).expanduser().resolve())})
    if command == "schedule":
        base = {"project_id": args.project_id}
        if args.subcommand == "list":
            return await client.call("workstep_list_schedules", {**base, **({"target_type":args.target_type} if args.target_type else {}), **({"task_id":args.target_task_id} if args.target_task_id else {}), **({"session_id":args.target_session_id} if args.target_session_id else {})})
        if args.subcommand == "get":
            return await client.call(
                "workstep_get_schedule", {**base, "schedule_id": args.schedule_id}
            )
        if args.subcommand in {"pause", "resume", "delete"}:
            return await client.call(
                f"workstep_{args.subcommand}_schedule",
                {**base, "schedule_id": args.schedule_id, "confirm": "yes"},
            )
        if args.subcommand == "notification-options":
            return await client.call("workstep_schedule_notification_options", {**base, **({"task_id":args.target_task_id} if args.target_task_id else {})})
        if args.subcommand == "retry-notification":
            return await client.call("workstep_retry_schedule_notification", {**base, "schedule_id":args.schedule_id, "run_id":args.run_id, "confirm":"yes"})
        if args.subcommand == "runs":
            return await client.call("workstep_list_schedule_runs", {
                **base, "schedule_id": args.schedule_id,
                "limit": args.limit, "offset": args.offset,
            })
        if args.subcommand in {"create", "update"}:
            arguments = dict(base)
            existing = None
            if args.subcommand == "update":
                arguments["schedule_id"] = args.schedule_id
            target_type = args.target_type
            if args.subcommand == "update" and not target_type:
                existing = await client.call("workstep_get_schedule", {**base, "schedule_id": args.schedule_id})
                target_type = existing.get("target_type", "project")
            target_type = target_type or "project"
            destination = None
            if args.notify_session and (args.notify_bot or args.notify_group):
                raise ValueError("--notify-session cannot be combined with --notify-bot/--notify-group")
            if bool(args.notify_bot) != bool(args.notify_group):
                raise ValueError("--notify-bot and --notify-group must be supplied together")
            if args.notify_session:
                destination = {"session_id": args.notify_session}
            elif args.notify_bot:
                destination = {"bot_id": args.notify_bot, "group_id": args.notify_group}
            if args.notify is False and destination:
                raise ValueError("--no-notify cannot include a notification destination")
            if args.notify is not None or destination:
                arguments["notification"] = {"enabled": args.notify is not False}
                if destination:
                    arguments["notification"]["target"] = destination
                elif args.notify and existing and existing.get("notification", {}).get("target"):
                    arguments["notification"]["target"] = existing["notification"]["target"]
            if args.target_type is not None:
                arguments["target_type"] = args.target_type
            if target_type == "project" and (args.target_task_id or args.stop_condition):
                raise ValueError("--task and --stop-condition require --target task")
            if args.target_session_id and target_type != "session":
                raise ValueError("--session requires --target session")
            if target_type == "session":
                if args.target_task_id or args.stop_condition or args.notify or destination:
                    raise ValueError("Conversation schedules use their own session and channel")
                if args.target_session_id is not None:
                    arguments["target_session_id"] = args.target_session_id
            if getattr(args, "idempotency_key", None):
                arguments["idempotency_key"] = args.idempotency_key
            if target_type in {"task", "session"}:
                arguments["target_type"] = target_type
                if args.target_task_id is not None:
                    arguments["target_task_id"] = args.target_task_id
                if args.instruction is not None:
                    arguments["instruction"] = args.instruction
                if args.stop_condition is not None:
                    arguments["stop_condition"] = args.stop_condition.replace("-", "_")
            mode = getattr(args, "mode", "static") or "static"
            if args.subcommand == "create" and target_type == "project" and mode != "agent" and not args.workflow_id:
                raise ValueError(
                    "--workflow is required when --mode is static (default)"
                )
            for source, target in (
                ("workflow_id", "workflow_id"), ("name", "name"),
                ("execution", "execution_mode"), ("overlap", "overlap_policy"),
            ):
                value = getattr(args, source, None)
                if value is not None:
                    arguments[target] = value
            if mode == "agent" and args.workflow_id is None:
                arguments["workflow_id"] = ""
            if args.after:
                arguments["rule"] = {"kind":"after", "delay":args.after, "timezone":args.timezone or "UTC"}
            elif args.every_minutes is not None:
                arguments["rule"] = {"kind":"minutes", "every": args.every_minutes, "timezone":args.timezone or "UTC"}
            elif args.at or args.cron:
                arguments["rule"] = {
                    "kind": "once" if args.at else "cron",
                    "run_at" if args.at else "expression": args.at or args.cron,
                    "timezone": args.timezone or "UTC",
                }
            elif args.subcommand == "update" and args.timezone:
                existing = await client.call("workstep_get_schedule", {
                    **base, "schedule_id": args.schedule_id,
                })
                arguments["rule"] = {
                    **existing.get("rule", {}), "timezone": args.timezone,
                }
            template = {}
            if args.title is not None:
                template["title"] = args.title
            if args.description is not None:
                template["description"] = args.description
            if args.start_step is not None:
                template["start_step_key"] = args.start_step
            if args.review_overrides is not None:
                template["review_overrides"] = json.loads(args.review_overrides)
            if mode != "static":
                template["mode"] = mode
            if args.instruction is not None:
                template["instruction"] = args.instruction
            if args.candidates is not None:
                template["candidate_workflow_ids"] = [
                    item.strip()
                    for item in args.candidates.split(",")
                    if item.strip()
                ]
            if args.retry_count is not None:
                template["retry_count"] = args.retry_count
            if target_type in {"task", "session"}:
                if args.subcommand == "create" and (not (args.target_session_id if target_type == "session" else args.target_task_id) or not args.instruction):
                    raise ValueError("A --task/--session target and --instruction are required")
                if args.workflow_id or args.title or args.description or args.start_step or args.review_overrides or args.candidates or args.retry_count is not None or mode != "static":
                    raise ValueError("Task schedules cannot contain project task creation options")
                template = {}
            if template:
                if args.subcommand == "update":
                    existing = existing or await client.call("workstep_get_schedule", {
                        **base, "schedule_id": args.schedule_id,
                    })
                    template = {**existing.get("task_template", {}), **template}
                arguments["task_template"] = template
            arguments["confirm"] = "yes"
            return await client.call(
                f"workstep_{args.subcommand}_schedule", arguments
            )
    return {
        "ok": False,
        "error": f"Unknown command: {command} {getattr(args, 'subcommand', '')}",
    }


def main(argv: list[str] | None = None, client: WorkstepClient | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = asyncio.run(dispatch(args, client))
    except Exception as exc:  # unexpected failures still exit non-zero
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    if (args.command == 'memory' and args.subcommand != 'preferences' and not args.json and not args.verbose
            and not getattr(args, 'events', False) and isinstance(result, dict) and result.get('ok') is not False):
        from cli_memory_output import render
        print(render(result, args.subcommand))
        return 0
    indent = None if getattr(args, "json", False) else 2
    print(json.dumps(result, ensure_ascii=False, indent=indent,
                     separators=(",", ":") if getattr(args, "json", False) else None))
    if isinstance(result, dict) and result.get("ok") is False:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
