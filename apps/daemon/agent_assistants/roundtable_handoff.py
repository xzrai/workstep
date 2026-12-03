"""Create manual workflow tasks from a shared board or a legacy plan."""

import asyncio

from agent_assistants import roundtable_evidence as evidence
from agent_assistants import roundtable_store as store
from models import ChatMessage
from services.config import DEFAULT_EXECUTION_ENGINE, config_store
from services.messages import current_actor_task_fields
from services.task_creation import create_project_task


class PlanUnavailable(ValueError):
    """The plan must be refreshed before it can be handed off."""


def plan_view(project, project_id, session_id, plan_id):
    session, _, state = store.load(project_id, session_id)
    for topic in state["topics"].values():
        latest = topic.get("plan")
        plans = ([latest] if latest else []) + topic.get("past_plans", [])
        plan = next((candidate for candidate in plans if candidate["id"] == plan_id), None)
        if plan is None:
            continue
        current = not session.archived and state["topic_id"] == topic["id"] and plan is latest
        fresh = current and all(_source_current(project, session_id, source) for source in plan.get("sources", []))
        return {
            "id": plan_id, "title": topic["title"], "content": plan["content"],
            "status": "current" if fresh else "stale",
        }
    raise ValueError("Roundtable plan not found")


def _source_current(project, session_id, source):
    if source.get("message_id"):
        row = ChatMessage.get_or_none(
            (ChatMessage.session == session_id) & (ChatMessage.id == source["message_id"]),
        )
        content = row.content if row is not None else None
    else:
        content = evidence.read_file(project.path, source["locator"])
    return content is not None and evidence.version(content) == source["version"]


async def handoff(project_manager, task_service, event_bus, project_id, session_id, source_id, workflow_id, *, board=None):
    def check(project):
        if board is None:
            document = plan_view(project, project_id, session_id, source_id)
            if document["status"] != "current":
                raise PlanUnavailable("Roundtable plan needs review")
        else:
            session, _, state = store.load(project_id, session_id)
            topic = state["topics"].get(source_id)
            if session.archived or not topic or source_id != state["topic_id"]:
                raise PlanUnavailable("Roundtable board is no longer active")
            content = topic.get("board") or topic.get("summary") or ""
            sources = topic.get("board_sources", topic.get("summary_sources", []))
            if content != board or not content.strip() or not all(
                _source_current(project, session_id, source) for source in sources
            ):
                raise PlanUnavailable("Roundtable board needs review")
            document = {"title": topic["title"], "content": content}
        workflow = project.workflow_by_id(workflow_id)
        if not workflow or workflow.get("archived") or workflow.get("debug_source_id"):
            raise ValueError("Workflow not found")
        return document

    document = await project_manager.run_db(project_id, check)
    engine = await asyncio.to_thread(config_store.get_execution_default_engine)

    def verify_at_commit(_task):
        # The shared task service runs this callback inside the creation transaction.
        project = project_manager.get_project_by_id(project_id)
        if check(project) != document:
            raise PlanUnavailable("Roundtable content changed")

    result = await create_project_task(
        project_manager=project_manager, task_service=task_service, workflow_runtime=None,
        project_id=project_id, title=document["title"], description=document["content"],
        workflow_id=workflow_id, engine=engine or DEFAULT_EXECUTION_ENGINE,
        execution_mode="manual", creator_fields=current_actor_task_fields(),
        on_persisted=verify_at_commit,
    )
    await event_bus.publish({
        "type": "CUSTOM", "name": "workstep.task_created", "channel": "task_board",
        "project_id": project_id, "value": {"task": {k: v for k, v in result.task.items() if k != "cwd"}},
    })
    return {"task_id": result.task["id"]}
