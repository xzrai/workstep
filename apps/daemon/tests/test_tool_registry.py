"""WorkStep internal tool registry and HTTP client contracts."""

import json

import httpx
import pytest

from services.tool_registry import (
    TOOL_BY_NAME,
    WORKSTEP_TOOLS,
    WorkstepClient,
    tool_documentation,
)


def test_registry_defines_expected_tool_set():
    names = {tool.name for tool in WORKSTEP_TOOLS}
    assert names == {
        'workstep_list_calendar_targets',
        'workstep_submit_calendar_operation',
        'workstep_get_calendar_operation',
        'workstep_cancel_calendar_operation',
        'workstep_resume_calendar_operation',
        'workstep_list_digital_hub_calendar',
        'workstep_get_digital_hub_calendar_event',
        'workstep_create_digital_hub_calendar_event',
        'workstep_update_digital_hub_calendar_event',
        'workstep_delete_digital_hub_calendar_event',
        'workstep_remind_digital_hub_calendar_event',
        'workstep_get_digital_hub_identity_setup',
        'workstep_set_digital_hub_identity',
        "workstep_list_digital_hub_voices",
        "workstep_select_digital_hub_voice",
        "workstep_get_message",
        "workstep_send_message",
        "workstep_archive_chat_session",
        "workstep_check_digital_person",
        "workstep_get_digital_hub_info",
        "workstep_stop_digital_person_check",
        "workstep_remember_digital_person_rule",
        "workstep_get_digital_hub_standing_memory",
        "workstep_update_digital_hub_standing_memory",
        "workstep_delegate_digital_person",
        "workstep_list_digital_person_delegations",
        "workstep_list_projects",
        "workstep_get_project",
        "workstep_get_project_quick_buttons",
        "workstep_set_project_quick_buttons",
        "workstep_get_project_quick_buttons",
        "workstep_set_project_quick_buttons",
        "workstep_create_project_action",
        "workstep_list_workflows",
        "workstep_get_workflow",
        "workstep_create_workflow_action",
        "workstep_create_workflow",
        "workstep_update_workflow",
        "workstep_run_task",
        "workstep_update_task",
        "workstep_copy_task",
        "workstep_delete_task",
        "workstep_stop_task",
        "workstep_pause_task",
        "workstep_archive_task",
        "workstep_unarchive_task",
        "workstep_retry_task_message",
        "workstep_approve_task_review",
        "workstep_reject_task_review",
        "workstep_get_archive_experience",
        "workstep_prepare_archive_experience",
        "workstep_stop_archive_experience",
        "workstep_confirm_archive_experience",
        "workstep_list_tasks",
        "workstep_get_task",
        "workstep_get_task_history",
        "workstep_get_task_reviews",
        "workstep_send_step_message",
        "workstep_stop_step",
        "workstep_start_step",
        "workstep_handoff_step",
        "workstep_list_git_repositories",
        "workstep_get_task_workspace",
        "workstep_add_task_worktree",
        "workstep_list_engines",
        "workstep_list_engine_models",
        "workstep_list_tested_member_models",
        "workstep_list_delegation_combinations",
        "workstep_verify_delegation_combination",
        "workstep_skin_list",
        "workstep_language_list",
        "workstep_language_contract",
        "workstep_language_validate",
        "workstep_language_register",
        "workstep_language_export",
        "workstep_language_delete",

        "workstep_create_skill_draft",
        "workstep_skin_contract",
        "workstep_skin_validate",
        "workstep_skin_register",
        "workstep_skin_export",
        "workstep_skin_delete",
        "workstep_custom_engine_inspect",
        "workstep_custom_engine_configure",
        "workstep_custom_engine_operation",
        "workstep_custom_engine_operation_get",
        "workstep_custom_engine_operation_stop",
        "workstep_custom_engine_register",
        "workstep_custom_engine_export",
        "workstep_custom_engine_disable",
        "workstep_custom_engine_rollback",
        "workstep_list_channel_bots",
        "workstep_search_channel_contacts",
        "workstep_list_channel_sessions",
        "workstep_bind_channel_group",
        "workstep_unbind_channel_group",
        "workstep_send_channel_message",
        "workstep_upload_channel_attachment",
        "workstep_create_project",
        "workstep_create_task",
        "workstep_list_schedules",
        "workstep_get_schedule",
        "workstep_create_schedule",
        "workstep_schedule_notification_options",
        "workstep_retry_schedule_notification",
        "workstep_update_schedule",
        "workstep_pause_schedule",
        "workstep_resume_schedule",
        "workstep_delete_schedule",
        "workstep_list_schedule_runs",
    }
    by_name = {tool.name: tool for tool in WORKSTEP_TOOLS}
    assert by_name["workstep_list_projects"].read_only is True
    assert by_name["workstep_create_task"].read_only is False
    assert by_name["workstep_create_task"].method == "POST"
    assert by_name["workstep_create_task"].path == "/api/task/create"
    assert by_name["workstep_get_task"].path == "/api/task/{task_id}"
    assert by_name["workstep_list_workflows"].path == "/api/workflow/list"
    assert by_name["workstep_get_workflow"].path == "/api/workflow/{workflow_id}"
    assert by_name["workstep_create_project_action"].path == "/api/projects/{project_id}/actions"
    assert by_name["workstep_create_workflow_action"].path == "/api/workflow/{workflow_id}/actions"
    assert "workflow_id" in by_name["workstep_create_task"].body_params
    assert "start_step_key" in by_name["workstep_create_task"].body_params
    assert by_name["workstep_add_task_worktree"].read_only is False


@pytest.mark.anyio
@pytest.mark.parametrize(("operation", "action", "extra", "body"), [
    ("workstep_send_step_message", "message", {"content": "补充要求", "as_guidance": True},
     {"content": "补充要求", "as_guidance": True}),
    ("workstep_stop_step", "cancel", {}, {}),
    ("workstep_start_step", "resume", {"content": "执行新要求", "reset_session": True},
     {"content": "执行新要求", "reset_step": True, "allow_pending": True}),
    ("workstep_start_step", "resume", {"content": "继续", "reset_session": False},
     {"content": "继续", "reset_step": False, "allow_pending": True}),
])
async def test_stage_tools_require_confirmation_and_use_existing_routes(operation, action, extra, body):
    calls = []

    async def handler(request):
        calls.append((request.method, request.url.path, dict(request.url.params),
                      json.loads(request.content) if request.content else {}))
        return httpx.Response(200, json={"status": "queued"})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    arguments = {"project_id": "p", "task_id": "t", "step_key": "A", **extra}
    rejected = await client.call(operation, arguments)
    assert rejected["ok"] is False
    assert calls == []
    assert await client.call(operation, {**arguments, "confirm": "yes"}) == {"status": "queued"}
    assert calls == [("POST", f"/api/task/t/step/A/{action}", {"project_id": "p"}, body)]


@pytest.mark.anyio
async def test_stage_tool_reports_unsupported_injection_without_starting_step():
    calls = []

    async def handler(request):
        calls.append(request.url.path)
        return httpx.Response(409, json={"detail": "This engine does not support message injection during execution"})

    result = await WorkstepClient(transport=httpx.MockTransport(handler)).call(
        "workstep_send_step_message",
        {"project_id": "p", "task_id": "t", "step_key": "A", "content": "补充", "confirm": "yes"},
    )
    assert result["ok"] is False
    assert 'This engine does not support message injection during execution' in result["error"]
    assert calls == ["/api/task/t/step/A/message"]


@pytest.mark.anyio
async def test_client_create_workflow_action_requires_confirmation():
    calls = []

    async def handler(request):
        calls.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"action_id": "start-services"})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    args = {
        "project_id": "p", "workflow_id": "w", "action_id": "start-services",
        "title": "启动服务", "script_path": "start.sh",
        "script_content": "#!/bin/bash\necho ready\n",
    }
    rejected = await client.call("workstep_create_workflow_action", args)
    assert rejected["ok"] is False
    assert calls == []
    await client.call("workstep_create_workflow_action", {**args, "confirm": "yes"})
    assert calls == [("POST", "/api/workflow/w/actions", {
        "action_id": "start-services", "title": "启动服务",
        "script_path": "start.sh", "script_content": args["script_content"],
    })]


@pytest.mark.anyio
async def test_client_creates_task_worktree_only_with_confirmation():
    calls = []

    async def handler(request):
        calls.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"path": "/project/.workstep/worktrees/t", "worktrees": []})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    arguments = {"project_id": "p", "task_id": "t", "repository_id": "repo", "alias": "api"}
    rejected = await client.call("workstep_add_task_worktree", arguments)
    assert rejected["ok"] is False
    assert calls == []
    await client.call("workstep_add_task_worktree", {**arguments, "confirm": "yes"})
    assert calls == [("POST", "/api/git/projects/p/tasks/t/worktrees", {"repository_id": "repo", "alias": "api"})]


def test_registry_lookup_and_documentation():
    assert TOOL_BY_NAME["workstep_list_projects"].description
    docs = tool_documentation()
    for tool in WORKSTEP_TOOLS:
        assert tool.name in docs
        assert tool.description in docs
    assert "confirm" in docs


@pytest.mark.anyio
async def test_client_reads_project_list():
    captured = {}

    async def handler(request):
        captured["method"] = request.method
        captured["url"] = str(request.url)
        return httpx.Response(200, json={"projects": []})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    result = await client.call("workstep_list_projects", {})
    assert result == {"projects": []}
    assert captured["method"] == "GET"
    assert captured["url"].endswith("/api/project/list")


@pytest.mark.anyio
async def test_client_forwards_packaged_desktop_token(monkeypatch):
    captured = {}

    async def handler(request):
        captured["token"] = request.headers.get("x-workstep-desktop-token")
        return httpx.Response(200, json={"projects": []})

    monkeypatch.setenv("WORKSTEP_DESKTOP_TOKEN", "desktop-secret")
    client = WorkstepClient(transport=httpx.MockTransport(handler))

    await client.call("workstep_list_projects", {})

    assert captured["token"] == "desktop-secret"


@pytest.mark.anyio
async def test_client_get_project_filters_by_id():
    async def handler(request):
        return httpx.Response(200, json={"projects": [
            {"id": "proj-a", "name": "A", "path": "/tmp/a"},
            {"id": "proj-b", "name": "B", "path": "/tmp/b"},
        ]})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    result = await client.call("workstep_get_project", {"project_id": "proj-b"})
    assert result["id"] == "proj-b"
    assert result["name"] == "B"


@pytest.mark.anyio
async def test_client_get_project_missing_returns_error():
    async def handler(request):
        return httpx.Response(200, json={"projects": []})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    result = await client.call("workstep_get_project", {"project_id": "nope"})
    assert result["ok"] is False
    assert "error" in result


@pytest.mark.anyio
async def test_client_get_task_builds_path_and_query():
    captured = {}

    async def handler(request):
        captured["url"] = str(request.url)
        return httpx.Response(200, json={"id": "task-1", "title": "T"})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    result = await client.call(
        "workstep_get_task", {"project_id": "p1", "task_id": "task-1"}
    )
    assert result["id"] == "task-1"
    assert "/api/task/task-1" in captured["url"]
    assert "project_id=p1" in captured["url"]


@pytest.mark.anyio
async def test_client_lists_and_gets_project_workflows():
    calls = []

    async def handler(request):
        calls.append((request.url.path, dict(request.url.params)))
        return httpx.Response(200, json={"workflows": []})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    await client.call("workstep_list_workflows", {"project_id": "p1"})
    await client.call("workstep_get_workflow", {
        "project_id": "p1", "workflow_id": "w1",
    })

    assert calls == [
        ("/api/workflow/list", {"project_id": "p1"}),
        ("/api/workflow/w1", {"project_id": "p1"}),
    ]


@pytest.mark.anyio
async def test_client_create_task_posts_body_with_confirm():
    captured = {}

    async def handler(request):
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"id": "task-new", "title": "T"})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    result = await client.call("workstep_create_task", {
        "project_id": "p1",
        "title": "新任务",
        "cwd": "/tmp/p1",
        "workflow_id": "w1",
        "start_step_key": "research",
        "confirm": "yes",
    })
    assert result["id"] == "task-new"
    assert captured["method"] == "POST"
    assert "project_id=p1" in captured["url"]
    assert captured["body"]["title"] == "新任务"
    assert captured["body"]["cwd"] == "/tmp/p1"
    assert captured["body"]["workflow_id"] == "w1"
    assert captured["body"]["start_step_key"] == "research"
    assert "confirm" not in captured["body"]


@pytest.mark.anyio
async def test_client_create_task_defaults_cwd_to_project_path():
    async def handler(request):
        if request.url.path == "/api/project/list":
            return httpx.Response(200, json={"projects": [
                {"id": "p1", "path": "/tmp/project-a"}
            ]})
        body = json.loads(request.content)
        return httpx.Response(200, json={"id": "task-new", "cwd": body["cwd"]})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    result = await client.call("workstep_create_task", {
        "project_id": "p1",
        "title": "新任务",
        "confirm": "yes",
    })
    assert result["cwd"] == "/tmp/project-a"


@pytest.mark.anyio
async def test_client_mutating_tool_requires_confirm():
    client = WorkstepClient(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    result = await client.call("workstep_create_task", {
        "project_id": "p1",
        "title": "T",
    })
    assert result["ok"] is False
    assert "confirm" in result["error"]


@pytest.mark.anyio
async def test_client_rejects_unknown_operation():
    client = WorkstepClient(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    result = await client.call("workstep_delete_everything", {})
    assert result["ok"] is False


@pytest.mark.anyio
async def test_client_surfaces_http_errors():
    async def handler(request):
        return httpx.Response(400, json={"detail": "任务名称不能为空"})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    result = await client.call("workstep_create_project", {
        "path": "/tmp/x",
        "confirm": "yes",
    })
    assert result["ok"] is False
    assert "任务名称不能为空" in result["error"]


async def test_channel_notification_requires_explicit_tool_confirmation():
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"ok": True, "sent": True})
    client = WorkstepClient(transport=httpx.MockTransport(handler))
    arguments = {"project_id": "p", "session_id": "s", "text": "通知"}
    result = await client.call("workstep_send_channel_message", arguments)
    assert result["ok"] is False
    assert not calls
    assert (await client.call("workstep_send_channel_message", {**arguments, "confirm": "yes"}))["sent"] is True


@pytest.mark.anyio
async def test_bind_channel_group_requires_confirmation_and_current_session():
    requests = []
    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={'group_id':'g1','task_id':'t1'})
    client = WorkstepClient(transport=httpx.MockTransport(handler))
    args = {'session_id':'s1','project_id':'p1','task_id':'t1'}
    assert (await client.call('workstep_bind_channel_group', args))['ok'] is False
    assert requests == []
    result = await client.call('workstep_bind_channel_group', {**args,'confirm':'yes'})
    assert result['group_id'] == 'g1'
    assert requests[0].url.path == '/api/channel-bots/sessions/s1/bind-task'
    assert json.loads(requests[0].content) == {'project_id':'p1','task_id':'t1'}


@pytest.mark.anyio
async def test_unbind_channel_group_requires_confirmation_and_preserves_exact_id():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={'deleted': True, 'notification': 'sent'})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    args = {'project_id': 'p1', 'task_id': 't1', 'bot_id': 'b1', 'group_id': 'room?name', 'notify': True}
    assert (await client.call('workstep_unbind_channel_group', args))['ok'] is False
    assert (await client.call('workstep_unbind_channel_group', {**args, 'group_id': '..', 'confirm': 'yes'}))['ok'] is False
    assert not requests
    result = await client.call('workstep_unbind_channel_group', {**args, 'confirm': 'yes'})
    assert result['notification'] == 'sent'
    assert requests[0].url.path == '/api/task/t1/discussion-groups/b1/room?name'
    assert dict(requests[0].url.params) == {'project_id': 'p1', 'notify': 'true'}
