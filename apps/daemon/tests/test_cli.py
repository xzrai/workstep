"""WorkStep daemon CLI contracts (argparse, dispatch mapping, output)."""

import json

import httpx
import pytest

from cli import build_parser, dispatch, main
from services.tool_registry import WorkstepClient


@pytest.mark.parametrize("rename", [False, True])
def test_workflow_update_preserves_id_and_sends_canvas(tmp_path, capsys, rename):
    canvas = {"nodes": [{"id": 1, "type": "promote", "prompt": "推广"}], "connections": []}
    path = tmp_path / "canvas.json"
    path.write_text(json.dumps(canvas), encoding="utf-8")

    async def handler(request):
        assert request.method == "PUT"
        assert request.url.path == "/api/workflow/w1"
        assert request.url.params["project_id"] == "p1"
        expected = {"steps": canvas}
        if rename:
            expected["name"] = "推广循环"
        assert json.loads(request.content) == expected
        return httpx.Response(200, json={"id": "w1", **expected})

    args = ["workflow", "update", "--project", "p1", "--workflow", "w1",
            "--steps-file", str(path), "--json"]
    if rename:
        args += ["--name", "推广循环"]
    assert main(args, client=WorkstepClient(transport=httpx.MockTransport(handler))) == 0
    assert json.loads(capsys.readouterr().out)["id"] == "w1"


def test_workflow_update_requires_changes_before_request(capsys):
    async def handler(request):
        pytest.fail("Empty update must not send a request")

    assert main(["workflow", "update", "--project", "p1", "--workflow", "w1", "--json"],
                client=WorkstepClient(transport=httpx.MockTransport(handler))) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False


@pytest.mark.parametrize("content", ["[]", "null", "invalid JSON"])
def test_workflow_update_rejects_invalid_canvas_before_request(tmp_path, capsys, content):
    path = tmp_path / "canvas.json"
    path.write_text(content, encoding="utf-8")

    async def handler(request):
        pytest.fail("Invalid canvas must not send a request")

    assert main(["workflow", "update", "--project", "p1", "--workflow", "w1",
                 "--steps-file", str(path), "--json"],
                client=WorkstepClient(transport=httpx.MockTransport(handler))) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False


@pytest.mark.parametrize('operation', ['history', 'reviews'])
def test_task_diagnostics_read_remote_history_and_reviews(capsys, operation):
    async def handler(request):
        assert request.method == 'GET'
        assert request.url.path == f'/api/task/task-1/{operation}'
        assert request.url.params['project_id'] == 'remote:abc'
        if operation == 'history':
            assert request.url.params['limit'] == '100'
            assert request.url.params['offset'] == '20'
        return httpx.Response(200, json={operation: [{'id': 'record-1'}]})

    args = ['task', operation, '--project', 'remote:abc', '--task', 'task-1', '--json']
    if operation == 'history':
        args += ['--limit', '100', '--offset', '20']
    assert main(args, client=WorkstepClient(transport=httpx.MockTransport(handler))) == 0
    assert json.loads(capsys.readouterr().out) == {operation: [{'id': 'record-1'}]}


def test_task_list_filters_pages_and_selects_raw_fields(capsys):
    async def handler(request):
        assert request.url.params["archived"] == "true"
        return httpx.Response(200, json={"tasks": [
            {"id": "other", "status": "running", "workflow_id": "w2"},
            {"id": "done", "status": "completed", "workflow_id": "w1"},
            *[{"id": f"t{i}", "status": "running", "workflow_id": "w1",
               "description": f"detail {i}"} for i in range(3)],
        ], "source": "test"})

    assert main(["task", "list", "--project", "p", "--archived",
                 "--status", "running", "--workflow", "w1", "--offset", "1",
                 "--limit", "1", "--fields", "id,description", "--json"],
                client=WorkstepClient(transport=httpx.MockTransport(handler))) == 0
    assert json.loads(capsys.readouterr().out) == {
        "tasks": [{"id": "t1", "description": "detail 1"}], "source": "test",
        "total": 3, "offset": 1, "remaining": 1,
    }


@pytest.mark.parametrize("verbose", [False, True])
def test_list_fields_override_summary_and_verbose(capsys, verbose):
    async def handler(request):
        return httpx.Response(200, json={"projects": [{"id": "p", "description": "详情"}],
                                              "total": 40, "offset": 10})

    args = ["project", "list", "--fields", "id,description,missing", "--json"]
    assert main(args + (["--verbose"] if verbose else []),
                client=WorkstepClient(transport=httpx.MockTransport(handler))) == 0
    assert capsys.readouterr().out.strip() == (
        '{"projects":[{"id":"p","description":"详情"}],"total":40,"offset":10}'
    )


@pytest.mark.parametrize("offset", [0, 20])
def test_array_list_pagination_reports_empty_and_remaining(capsys, offset):
    async def handler(request):
        return httpx.Response(200, json=[{"id": "bot", "config": "large"}])

    assert main(["channel", "list", "--limit", "1", "--offset", str(offset), "--json"],
                client=WorkstepClient(transport=httpx.MockTransport(handler))) == 0
    assert json.loads(capsys.readouterr().out) == {
        "items": [{"id": "bot"}] if offset == 0 else [],
        "total": 1, "offset": offset, "remaining": 0,
    }


def test_get_fields_and_errors_remain_visible(capsys):
    async def handler(request):
        return httpx.Response(200, json={"id": "t", "description": "long", "status": "running"})

    args = ["task", "get", "--project", "p", "--task", "t", "--fields", "id,status", "--json"]
    assert main(args, client=WorkstepClient(transport=httpx.MockTransport(handler))) == 0
    assert json.loads(capsys.readouterr().out) == {"id": "t", "status": "running"}

    async def failed(request):
        return httpx.Response(200, json={"ok": False, "error": "failure", "detail": "keep"})

    assert main(args, client=WorkstepClient(transport=httpx.MockTransport(failed))) == 1
    assert json.loads(capsys.readouterr().out) == {"ok": False, "error": "failure", "detail": "keep"}


@pytest.mark.parametrize("extra", [["--limit", "0"], ["--limit", "-1"],
                                   ["--offset", "-1"], ["--fields", ""],
                                   ["--fields", "id,,name"], ["--fields", "steps.nodes"]])
def test_invalid_output_options_rejected_before_request(extra):
    with pytest.raises(SystemExit):
        build_parser().parse_args(["project", "list", *extra])


@pytest.mark.parametrize("command,key", [
    ("project", "projects"), ("workflow", "workflows"), ("task", "tasks"),
    ("engine", "engines"), ("schedule", "schedules"), ("channel", None),
    ("skin", None), ("language", None),
])
def test_all_list_commands_support_output_controls_and_preserve_errors(capsys, command, key):
    async def handler(request):
        items = [{"id": "a", "extra": "keep"}, {"id": "b"}]
        return httpx.Response(200, json={key: items} if key else items)

    args = [command, "list", "--fields", "id,extra", "--offset", "1", "--json"]
    if command in {"workflow", "task", "schedule"}:
        args += ["--project", "p"]
    assert main(args, client=WorkstepClient(transport=httpx.MockTransport(handler))) == 0
    assert json.loads(capsys.readouterr().out) == {
        key or "items": [{"id": "b"}], "total": 2, "offset": 1, "remaining": 0,
    }

    async def failed(request):
        return httpx.Response(200, json={"ok": False, "error": "keep"})

    assert main(args, client=WorkstepClient(transport=httpx.MockTransport(failed))) == 1
    assert json.loads(capsys.readouterr().out) == {"ok": False, "error": "keep"}


def test_task_filter_empty_result_updates_total(capsys):
    async def handler(request):
        assert "archived" not in request.url.params
        return httpx.Response(200, json={"tasks": [{"id": "t", "status": "done"}], "total": 1})

    assert main(["task", "list", "--project", "p", "--status", "running", "--json"],
                client=WorkstepClient(transport=httpx.MockTransport(handler))) == 0
    assert json.loads(capsys.readouterr().out) == {"tasks": [], "total": 0}


@pytest.mark.anyio
async def test_cli_stage_controls_stop_then_start_and_inject():
    calls = []

    async def handler(request):
        calls.append((request.url.path, json.loads(request.content) if request.content else {}))
        return httpx.Response(200, json={"cancelled": True, "status": "queued"})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    parser = build_parser()
    common = ["--project", "p", "--task", "t"]
    for arguments in (
        ["task", "step-stop", *common, "--step", "A"],
        ["task", "step-start", *common, "--step", "B", "--content", "新要求", "--reset-session"],
        ["task", "step-message", *common, "--step", "B", "--content", "再补充", "--as-guidance"],
    ):
        result = await dispatch(parser.parse_args(arguments), client)
        assert result["status"] == "queued"
    assert calls == [
        ("/api/task/t/step/A/cancel", {}),
        ("/api/task/t/step/B/resume", {"content": "新要求", "reset_step": True, "allow_pending": True}),
        ("/api/task/t/step/B/message", {"content": "再补充", "as_guidance": True}),
    ]


def test_parser_resolves_subcommands():
    parser = build_parser()

    args = parser.parse_args(["project", "list"])
    assert (args.command, args.subcommand) == ("project", "list")
    assert args.json is False

    args = parser.parse_args(
        ["project", "init", "/tmp/demo", "--name", "demo", "--json"]
    )
    assert (args.command, args.subcommand) == ("project", "init")
    assert args.path == "/tmp/demo"
    assert args.name == "demo"
    assert args.json is True

    args = parser.parse_args(["task", "list", "--project", "p1"])
    assert (args.command, args.subcommand) == ("task", "list")
    assert args.project_id == "p1"

    args = parser.parse_args(["task", "get", "--project", "p1", "--task", "t1"])
    assert (args.command, args.subcommand) == ("task", "get")
    assert args.task_id == "t1"
    args = parser.parse_args(["task", "worktree-add", "--project", "p1", "--task", "t1", "--repository", "r1", "--alias", "api"])
    assert (args.repository_id, args.alias, args.base_ref) == ("r1", "api", "HEAD")
    args = parser.parse_args(["task", "worktree-add", "--project", "p1", "--task", "t1", "--repository", "r1", "--alias", "api", "--base", "release", "--branch", "feature/api"])
    assert (args.base_ref, args.branch_name) == ("release", "feature/api")

    args = parser.parse_args(
        [
            "task", "create", "--project", "p1", "--title", "标题",
            "--cwd", "/w", "--desc", "说明", "--workflow", "w1",
            "--start-step", "research",
        ]
    )
    assert (args.command, args.subcommand) == ("task", "create")
    assert args.title == "标题"
    assert args.cwd == "/w"
    assert args.description == "说明"
    assert args.workflow_id == "w1"
    assert args.start_step_key == "research"

    args = parser.parse_args([
        "workflow", "action-create", "--project", "p1", "--workflow", "w1",
        "--action-id", "start-services", "--title", "启动服务",
        "--script-file", "/tmp/start.sh", "--cwd", "task", "--overwrite",
        "--input-prompt", "请输入 Commit 消息",
    ])
    assert (args.command, args.subcommand, args.action_id) == ("workflow", "action-create", "start-services")
    assert args.overwrite is True
    assert args.input_prompt == "请输入 Commit 消息"

    args = parser.parse_args([
        "project", "action-create", "--project", "p1",
        "--action-id", "restart", "--title", "重启服务",
        "--script-file", "/tmp/restart.sh",
    ])
    assert (args.command, args.subcommand, args.action_id) == ("project", "action-create", "restart")

    args = parser.parse_args(["project", "quick-buttons", "--project", "p1", "--json"])
    assert (args.command, args.subcommand, args.project_id, args.json) == ("project", "quick-buttons", "p1", True)

    args = parser.parse_args(["workflow", "quick-buttons", "--project", "p1", "--workflow", "w1", "--json"])
    assert (args.command, args.subcommand, args.workflow_id, args.json) == ("workflow", "quick-buttons", "w1", True)

    args = parser.parse_args(["workflow", "list", "--project", "p1"])
    assert (args.command, args.subcommand) == ("workflow", "list")

    args = parser.parse_args([
        "workflow", "get", "--project", "p1", "--workflow", "w1",
    ])
    assert (args.command, args.subcommand) == ("workflow", "get")
    assert args.workflow_id == "w1"

    args = parser.parse_args(["engine", "list"])
    assert (args.command, args.subcommand) == ("engine", "list")
    args = parser.parse_args(["engine", "tested-models", "--project", "p1"])
    assert (args.subcommand, args.project_id) == ("tested-models", "p1")


@pytest.mark.anyio
async def test_dispatch_create_workflow_action_posts_script(tmp_path):
    script = tmp_path / "start.sh"
    script.write_text("#!/bin/bash\necho ready\n")
    captured = {}

    async def handler(request):
        captured["method"] = request.method
        captured["path"] = request.url.path
        captured["query"] = dict(request.url.params)
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"action_id": "start-services"})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    result = await dispatch(build_parser().parse_args([
        "workflow", "action-create", "--project", "p1", "--workflow", "w1",
        "--action-id", "start-services", "--title", "启动服务",
        "--script-file", str(script), "--cwd", "task",
        "--input-prompt", "请输入 Commit 消息",
    ]), client)
    assert result["action_id"] == "start-services"
    assert (captured["method"], captured["path"]) == ("POST", "/api/workflow/w1/actions")
    assert captured["query"] == {"project_id": "p1"}
    assert captured["body"]["script_content"] == script.read_text()
    assert captured["body"]["require_confirmation"] is True
    assert captured["body"]["confirmation_input_prompt"] == "请输入 Commit 消息"


@pytest.mark.anyio
async def test_dispatch_overwrites_workflow_action_only_when_explicit(tmp_path):
    script = tmp_path / "start.sh"
    script.write_text("#!/bin/bash\necho updated\n")
    bodies = []

    async def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"overwritten": bodies[-1].get("overwrite", False)})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    base = ["workflow", "action-create", "--project", "p1", "--workflow", "w1",
            "--action-id", "start", "--title", "启动", "--script-file", str(script)]
    await dispatch(build_parser().parse_args(base), client)
    await dispatch(build_parser().parse_args([*base, "--overwrite"]), client)
    assert bodies[0]["overwrite"] is False
    assert bodies[1]["overwrite"] is True


@pytest.mark.anyio
async def test_dispatch_create_project_action_posts_script(tmp_path):
    script = tmp_path / "restart.sh"
    script.write_text("#!/bin/bash\necho restarted\n")
    captured = {}

    async def handler(request):
        captured["method"] = request.method
        captured["path"] = request.url.path
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"action_id": "restart"})

    result = await dispatch(build_parser().parse_args([
        "project", "action-create", "--project", "p1",
        "--action-id", "restart", "--title", "重启服务",
        "--script-file", str(script),
    ]), WorkstepClient(transport=httpx.MockTransport(handler)))
    assert result["action_id"] == "restart"
    assert (captured["method"], captured["path"]) == ("POST", "/api/projects/p1/actions")
    assert captured["body"]["script_content"] == script.read_text()


@pytest.mark.anyio
async def test_dispatch_reads_project_quick_buttons():
    async def handler(request):
        assert request.method == "GET"
        assert request.url.path == "/api/chat-sessions/quick-buttons"
        assert dict(request.url.params) == {"project_id": "p1"}
        return httpx.Response(200, json={"buttons": [{"id": "restart", "kind": "action", "label": "重启"}]})

    result = await dispatch(build_parser().parse_args([
        "project", "quick-buttons", "--project", "p1",
    ]), WorkstepClient(transport=httpx.MockTransport(handler)))
    assert result["buttons"][0]["id"] == "restart"


@pytest.mark.anyio
async def test_dispatch_reads_workflow_quick_buttons_with_selected_project_buttons():
    calls = []

    async def handler(request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/workflow/w1":
            return httpx.Response(200, json={"id": "w1", "steps": {
                "projectQuickButtonIds": ["restart"],
                "quickButtons": [{"id": "local", "kind": "display", "label": "说明"}],
                "nodes": [{"key": "build", "title": "开发", "quickButtons": [{"id": "stage", "kind": "prompt", "label": "检查"}]}],
            }})
        return httpx.Response(200, json={"buttons": [
            {"id": "restart", "kind": "action", "label": "重启"},
            {"id": "review", "kind": "prompt", "label": "评审"},
        ]})

    result = await dispatch(build_parser().parse_args([
        "workflow", "quick-buttons", "--project", "p1", "--workflow", "w1",
    ]), WorkstepClient(transport=httpx.MockTransport(handler)))
    assert calls == [("GET", "/api/workflow/w1"), ("GET", "/api/chat-sessions/quick-buttons")]
    assert [button["id"] for button in result["workflow_buttons"]] == ["local"]
    assert result["stage_buttons"][0]["step_key"] == "build"
    assert [button["id"] for button in result["inherited_project_buttons"]] == ["restart"]
    assert result["project_button_ids"] == ["restart"]


@pytest.mark.anyio
async def test_dispatch_reads_legacy_inherit_all_project_quick_buttons():
    async def handler(request):
        if request.url.path == "/api/workflow/w1":
            return httpx.Response(200, json={"id": "w1", "steps": {"inheritProjectQuickButtons": True}})
        return httpx.Response(200, json={"buttons": [{"id": "restart"}, {"id": "review"}]})

    result = await dispatch(build_parser().parse_args([
        "workflow", "quick-buttons", "--project", "p1", "--workflow", "w1",
    ]), WorkstepClient(transport=httpx.MockTransport(handler)))
    assert result["project_button_ids"] is None
    assert result["inherit_all_project_buttons"] is True
    assert [button["id"] for button in result["inherited_project_buttons"]] == ["restart", "review"]


@pytest.mark.anyio
async def test_project_action_create_uses_existing_daemon_quick_button_api(tmp_path):
    script = tmp_path / "restart.py"
    script.write_text("print('ready')\n")
    calls = []

    async def handler(request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/projects/p1/actions":
            return httpx.Response(405, json={"detail": "Method Not Allowed"})
        if request.url.path == "/api/project/list":
            return httpx.Response(200, json={"projects": [{"id": "p1", "path": str(tmp_path)}]})
        if request.method == "GET":
            return httpx.Response(200, json={"buttons": [{"id": "existing", "label": "保留", "prompt": "x"}]})
        body = json.loads(request.content)
        assert [button["id"] for button in body["buttons"]] == ["existing", "restart"]
        return httpx.Response(200, json={"buttons": body["buttons"]})

    result = await dispatch(build_parser().parse_args([
        "project", "action-create", "--project", "p1", "--action-id", "restart",
        "--title", "重启", "--script-file", str(script), "--cwd", "project",
    ]), WorkstepClient(transport=httpx.MockTransport(handler)))
    assert result["action_id"] == "restart"
    assert calls[-1] == ("PUT", "/api/chat-sessions/quick-buttons")
    assert (tmp_path / result["script_path"]).read_text() == script.read_text()


def test_parser_requires_subcommand():
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args([])
    with pytest.raises(SystemExit):
        parser.parse_args(["project"])


def test_engine_tested_models_prints_full_model_descriptions(capsys):
    choice = {"engine": "codex", "model": "gpt-tested", "provider_id": "provider-a",
              "provider_name": "Provider A", "description": "Complex coding and planning"}

    async def handler(request):
        assert request.url.path == "/api/engine/tested-models"
        assert request.url.params["project_id"] == "p1"
        return httpx.Response(200, json={"items": [choice]})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    assert main(["engine", "tested-models", "--project", "p1", "--json"], client=client) == 0
    assert json.loads(capsys.readouterr().out) == {"items": [choice]}


@pytest.mark.anyio
async def test_dispatch_maps_commands_to_tools():
    calls = []

    async def handler(request):
        calls.append((request.method, request.url.path, dict(request.url.params)))
        return httpx.Response(200, json={})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    parser = build_parser()

    await dispatch(parser.parse_args(["project", "list"]), client)
    assert calls[-1] == ("GET", "/api/project/list", {})

    await dispatch(
        parser.parse_args(["project", "init", "/tmp/x", "--name", "n"]),
        client,
    )
    assert calls[-1][:2] == ("POST", "/api/project/init")

    await dispatch(parser.parse_args(["task", "list", "--project", "p1"]), client)
    assert calls[-1] == ("GET", "/api/task/list", {"project_id": "p1"})

    await dispatch(
        parser.parse_args(["task", "get", "--project", "p1", "--task", "t1"]),
        client,
    )
    assert calls[-1][:2] == ("GET", "/api/task/t1")
    await dispatch(parser.parse_args(["task", "repos", "--project", "p1"]), client)
    assert calls[-1][:2] == ("GET", "/api/git/projects/p1/repositories")
    await dispatch(parser.parse_args(["task", "worktrees", "--project", "p1", "--task", "t1"]), client)
    assert calls[-1][:2] == ("GET", "/api/git/projects/p1/tasks/t1/workspace")

    await dispatch(parser.parse_args(["engine", "list"]), client)
    assert calls[-1] == ("GET", "/api/engine/list", {})
    await dispatch(parser.parse_args(["engine", "tested-models", "--project", "p1"]), client)
    assert calls[-1] == ("GET", "/api/engine/tested-models", {"project_id": "p1"})

    await dispatch(parser.parse_args(["workflow", "list", "--project", "p1"]), client)
    assert calls[-1] == ("GET", "/api/workflow/list", {"project_id": "p1"})

    await dispatch(
        parser.parse_args([
            "workflow", "get", "--project", "p1", "--workflow", "w1",
        ]),
        client,
    )
    assert calls[-1] == ("GET", "/api/workflow/w1", {"project_id": "p1"})


@pytest.mark.anyio
async def test_dispatch_create_task_posts_title_with_confirm():
    captured = {}

    async def handler(request):
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"id": "t1", "title": "T"})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    result = await dispatch(
        build_parser().parse_args(
            [
                "task", "create", "--project", "p1", "--title", "T",
                "--cwd", "/w", "--workflow", "w1", "--start-step", "research",
            ]
        ),
        client,
    )
    assert result["id"] == "t1"
    assert captured["body"]["title"] == "T"
    assert captured["body"]["workflow_id"] == "w1"
    assert captured["body"]["start_step_key"] == "research"
    assert "confirm" not in captured["body"]


@pytest.mark.anyio
async def test_dispatch_create_task_defaults_cwd_to_project_path():
    async def handler(request):
        if request.url.path == "/api/project/list":
            return httpx.Response(200, json={"projects": [
                {"id": "p1", "path": "/tmp/project-a"}
            ]})
        body = json.loads(request.content)
        return httpx.Response(200, json={"id": "t1", "cwd": body["cwd"]})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    result = await dispatch(
        build_parser().parse_args(
            ["task", "create", "--project", "p1", "--title", "T"]
        ),
        client,
    )
    assert result["cwd"] == "/tmp/project-a"


@pytest.mark.parametrize("json_output", [False, True])
@pytest.mark.parametrize("verbose", [False, True])
def test_project_list_summary_and_verbose_output(capsys, json_output, verbose):
    summary = {
        "id": "p1", "name": "项目", "path": "/tmp/project",
        "type": "remote", "connection_status": "disconnected",
    }
    project = {
        **summary, "steps": {"nodes": [{"prompt": "完整提示词"}]},
        "workflows": [{"id": "w1"}], "endpoint": "ws://host/ws",
        "access_status": "active", "future_field": "extra",
    }
    payload = {"projects": [project, {"id": "p2", "name": "本地项目"}]}

    async def handler(request):
        assert request.url.path == "/api/project/list"
        return httpx.Response(200, json=payload)

    arguments = ["project", "list"]
    if json_output:
        arguments.append("--json")
    if verbose:
        arguments.append("--verbose")
    client = WorkstepClient(transport=httpx.MockTransport(handler))
    assert main(arguments, client=client) == 0
    out = capsys.readouterr().out.strip()
    assert json.loads(out) == (payload if verbose else {
        "projects": [summary, {"id": "p2", "name": "本地项目"}],
    })
    assert ("\n" not in out) == json_output


@pytest.mark.parametrize("command", ["project", "workflow", "task", "engine", "schedule", "channel"])
def test_list_preserves_errors(capsys, command):
    async def handler(request):
        return httpx.Response(500, json={"detail": "项目列表读取失败"})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    arguments = [command, "list", "--json"]
    if command in {"workflow", "task", "schedule"}:
        arguments += ["--project", "p1"]
    assert main(arguments, client=client) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False
    assert "项目列表读取失败" in out["error"]


@pytest.mark.parametrize("verbose", [False, True])
@pytest.mark.parametrize("command,key,summary", [
    ("workflow", "workflows", {"id": "w1", "name": "流程", "is_default": True,
                               "deleted": False, "running": False, "failed": True, "nodeCount": 3}),
    ("task", "tasks", {"id": "t1", "title": "任务", "status": "running",
                       "workflow_id": "w1", "created_at": "2026-10-03"}),
    ("engine", "engines", {"id": "codex", "installed": True, "configured": True,
                           "version": "1", "mode": "cli", "default_model": "model"}),
    ("schedule", "schedules", {"id": "s1", "name": "每天执行", "status": "active",
                               "workflow_id": "w1", "summary": "每天 9 点", "next_run_at": None}),
    ("channel", None, {"id": "b1", "name": "机器人", "platform": "wecom",
                       "enabled": True, "status": "connected"}),
])
def test_other_lists_return_summaries(capsys, verbose, command, key, summary):
    item = {**summary, "steps": {"nodes": [{"prompt": "长提示词"}]},
            "description": "长描述", "config": {"fields": ["配置表单"]},
            "task_template": {"instruction": "完整生成指令"}, "future_field": "extra"}
    payload = {key: [item], "total": 1, "offset": 0} if key else [item]

    async def handler(request):
        return httpx.Response(200, json=payload)

    arguments = [command, "list", "--json"]
    if command in {"task", "workflow", "schedule"}:
        arguments += ["--project", "p1"]
    if verbose:
        arguments.append("--verbose")
    client = WorkstepClient(transport=httpx.MockTransport(handler))
    assert main(arguments, client=client) == 0
    result = json.loads(capsys.readouterr().out)
    expected = {key: [summary], "total": 1, "offset": 0} if key else [summary]
    assert result == (payload if verbose else expected)


@pytest.mark.parametrize("command,selector", [("task", "--task"), ("workflow", "--workflow"), ("schedule", "--schedule")])
def test_detail_commands_keep_full_response(capsys, command, selector):
    payload = {"id": "item", "description": "完整描述", "steps": {"nodes": [{"prompt": "提示词"}]},
               "task_template": {"instruction": "生成指令"}}

    async def handler(request):
        return httpx.Response(200, json=payload)

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    assert main([command, "get", "--project", "p1", selector, "item", "--json"], client=client) == 0
    assert json.loads(capsys.readouterr().out) == payload


def test_main_json_compact_output(capsys):
    async def handler(request):
        return httpx.Response(200, json={"projects": [{"id": "p1", "name": "P"}]})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    code = main(["project", "list", "--json"], client=client)
    out = capsys.readouterr().out.strip()
    assert code == 0
    assert json.loads(out) == {"projects": [{"id": "p1", "name": "P"}]}
    assert "\n" not in out


def test_main_pretty_json_by_default(capsys):
    async def handler(request):
        return httpx.Response(200, json={"projects": []})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    code = main(["project", "list"], client=client)
    out = capsys.readouterr().out
    assert code == 0
    assert json.loads(out) == {"projects": []}
    assert "\n" in out


def test_main_surfaces_errors_with_nonzero_exit(capsys):
    async def handler(request):
        return httpx.Response(500, json={"detail": "boom"})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    code = main(["project", "init", "/tmp/x"], client=client)
    out = json.loads(capsys.readouterr().out)
    assert code == 1
    assert out["ok"] is False
    assert "boom" in out["error"]


@pytest.mark.parametrize('target, body', [
    (['--session', 's1'], {'session_id': 's1'}),
    (['--bot', 'b1', '--user', 'u1'], {'bot_id': 'b1', 'user_id': 'u1'}),
    (['--bot', 'b1', '--group', 'g1'], {'bot_id': 'b1', 'group_id': 'g1'}),
    (['--bot', 'b1', '--user-name', '张三'], {'bot_id': 'b1', 'user_name': '张三'}),
    (['--bot', 'b1', '--contact', 'u2'], {'bot_id': 'b1', 'contact_id': 'u2'}),
])
async def test_cli_channel_send_routes_target_without_triggering_llm(target, body):
    def handler(request):
        assert request.method == 'POST'
        assert request.url.path == '/api/channel-bots/send'
        assert json.loads(request.content) == {'project_id': 'p1', 'text': '任务完成', **body}
        return httpx.Response(200, json={'ok': True, 'sent': True})
    client = WorkstepClient(transport=httpx.MockTransport(handler))
    args = build_parser().parse_args(['channel', 'send', '--project', 'p1', '--text', '任务完成', *target, '--json'])
    assert await dispatch(args, client) == {'ok': True, 'sent': True}


async def test_cli_channel_discovery_and_send_failure(capsys):
    def handler(request):
        if request.url.path == '/api/channel-bots':
            return httpx.Response(200,json=[{'id':'b1','name':'Echo'}])
        if request.url.path == '/api/channel-bots/sessions':
            assert request.url.params['project_id'] == 'p1'
            return httpx.Response(200,json={'sessions':[]})
        return httpx.Response(502,json={'detail':'发送失败'})
    client = WorkstepClient(transport=httpx.MockTransport(handler))
    assert await dispatch(build_parser().parse_args(['channel','list']),client) == [{'id':'b1','name':'Echo'}]
    assert await dispatch(build_parser().parse_args(['channel','sessions','--project','p1']),client) == {'sessions':[]}
    result = await dispatch(build_parser().parse_args(['channel','send','--project','p1','--session','s1','--text','消息']),client)
    assert result['ok'] is False


@pytest.mark.parametrize('target', [[], ['--user','u'], ['--session','s','--user','u'], ['--bot','b','--user','u','--group','g']])
def test_cli_channel_send_rejects_ambiguous_targets(target, capsys):
    try:
        code = main(['channel','send','--project','p','--text','通知',*target])
    except SystemExit as exc:
        code = exc.code
    assert code != 0


async def test_cli_channel_bind_uses_session_and_task_ids():
    def handler(request):
        assert request.method == 'POST'
        assert request.url.path == '/api/channel-bots/sessions/session-1/bind-task'
        assert json.loads(request.content) == {'project_id': 'p1', 'task_id': 't1'}
        return httpx.Response(200, json={'bot_id':'b1','group_id':'g1','project_id':'p1','task_id':'t1'})
    client = WorkstepClient(transport=httpx.MockTransport(handler))
    args = build_parser().parse_args(['channel','bind','--session','session-1','--project','p1','--task','t1','--json'])
    assert (await dispatch(args, client))['group_id'] == 'g1'


@pytest.mark.parametrize('action, suffix, fields', [
    ('archive', '/archive', {'task_id': 'task-1'}),
    ('archive-confirm', '/task-1/archive-experience/confirm', {'experience': 'lesson'}),
])
async def test_cli_archive_notify_carries_current_coordinator_turn(monkeypatch, action, suffix, fields):
    from services.coordinator_source import COORDINATOR_TURN_ENV, COORDINATOR_TURN_HEADER

    monkeypatch.setenv(COORDINATOR_TURN_ENV, 'current-turn')
    def handler(request):
        assert request.url.path == f'/api/task{suffix}'
        assert request.headers[COORDINATOR_TURN_HEADER] == 'current-turn'
        assert json.loads(request.content) == {**fields, 'notify': True}
        return httpx.Response(200, json={'archived': True, 'notification': 'sent'})

    options = ['--experience', 'lesson'] if action == 'archive-confirm' else []
    args = build_parser().parse_args(['task', action, '--project', 'project-1', '--task', 'task-1', '--notify', *options])
    assert (await dispatch(args, WorkstepClient(transport=httpx.MockTransport(handler))))['notification'] == 'sent'


@pytest.mark.parametrize('flags, notification', [([], 'false'), (['--notify'], 'true'), (['--no-notify'], 'false')])
async def test_cli_channel_unbind_passes_notification_choice(flags, notification):
    def handler(request):
        assert request.method == 'DELETE'
        assert request.url.path == '/api/task/t1/discussion-groups/b1/g1'
        assert dict(request.url.params) == {'project_id': 'p1', 'notify': notification}
        return httpx.Response(200, json={'deleted': True})

    args = build_parser().parse_args([
        'channel', 'unbind', '--project', 'p1', '--task', 't1', '--bot', 'b1', '--group', 'g1', '--json', *flags,
    ])
    assert await dispatch(args, WorkstepClient(transport=httpx.MockTransport(handler))) == {'deleted': True}


@pytest.mark.anyio
@pytest.mark.parametrize('timing', [['--at', '2099-01-01T09:00:00+08:00'], ['--cron', '0 9 * * *']])
async def test_cli_schedule_default_timezone_is_valid_iana(timing):
    from services.schedule_rules import preview_rule

    async def handler(request):
        body = json.loads(request.content)
        assert body['rule']['timezone'] == 'UTC'
        preview_rule(body['rule'])
        return httpx.Response(200, json={'id': 'rule', **body})

    args = build_parser().parse_args(['schedule', 'create', '--project', 'p', '--target', 'task',
        '--task', 't', '--name', '时区验证', '--instruction', '汇报', *timing])
    await dispatch(args, WorkstepClient(transport=httpx.MockTransport(handler)))


@pytest.mark.anyio
async def test_cli_task_schedule_create_and_update_do_not_create_templates():
    calls = []
    async def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json={"target_type":"task", "target_task_id":"t", "instruction":"旧指令"})
        body = json.loads(request.content)
        calls.append(body)
        return httpx.Response(200, json={"id":"rule", **body})
    client = WorkstepClient(transport=httpx.MockTransport(handler))
    parser = build_parser()
    created = await dispatch(parser.parse_args(["schedule","create","--project","p","--target","task","--task","t","--name","汇报","--instruction","汇报进度并通过 CLI 发送","--every-minutes","10","--stop-condition","task-terminal"]), client)
    assert created["target_task_id"] == "t"
    assert calls[0]["rule"] == {"kind":"minutes","every":10,"timezone":"UTC"}
    assert calls[0]["stop_condition"] == "task_terminal"
    assert "task_template" not in calls[0]
    await dispatch(parser.parse_args(["schedule","update","--project","p","--schedule","rule","--instruction","检查风险"]), client)
    assert calls[1]["instruction"] == "检查风险"
    assert "task_template" not in calls[1]


@pytest.mark.anyio
@pytest.mark.parametrize('flags, expected', [
    (['--notify-session','session'], {'enabled':True,'target':{'session_id':'session'}}),
    (['--notify-bot','bot','--notify-group','group'], {'enabled':True,'target':{'bot_id':'bot','group_id':'group'}}),
    (['--no-notify'], {'enabled':False}),
    (['--notify'], {'enabled':True}),
])
async def test_cli_schedule_notification_configuration(flags, expected):
    async def handler(request):
        body=json.loads(request.content)
        assert body['notification']==expected
        return httpx.Response(200,json={'id':'rule',**body})
    args=build_parser().parse_args(['schedule','create','--project','p','--target','task','--task','t','--name','汇报','--instruction','汇报','--every-minutes','10',*flags])
    await dispatch(args,WorkstepClient(transport=httpx.MockTransport(handler)))

@pytest.mark.anyio
@pytest.mark.parametrize('flags', [ ['--notify-bot','b'], ['--notify-session','s','--notify-bot','b','--notify-group','g'], ['--no-notify','--notify-session','s'] ])
async def test_cli_schedule_notification_rejects_ambiguous_targets(flags):
    args=build_parser().parse_args(['schedule','create','--project','p','--target','task','--task','t','--name','汇报','--instruction','汇报','--every-minutes','10',*flags])
    with pytest.raises(ValueError):
        await dispatch(args,WorkstepClient())


@pytest.mark.anyio
async def test_cli_schedule_notification_discovery_retry_and_update_preserves_target():
    calls=[]
    async def handler(request):
        calls.append((request.method,request.url.path))
        if request.url.path=='/api/schedule/notification-options':
            assert request.url.params['task_id']=='t'
            return httpx.Response(200,json={'choices':[],'default':{'enabled':False}})
        if request.method=='GET':
            return httpx.Response(200,json={'target_type':'task','notification':{'enabled':True,'target':{'session_id':'s'}}})
        if request.method=='PATCH':
            body=json.loads(request.content);assert body['notification']=={'enabled':True,'target':{'session_id':'s'}}
        return httpx.Response(200,json={'ok':True})
    client=WorkstepClient(transport=httpx.MockTransport(handler));parser=build_parser()
    await dispatch(parser.parse_args(['schedule','notification-options','--project','p','--task','t']),client)
    await dispatch(parser.parse_args(['schedule','retry-notification','--project','p','--schedule','rule','--run','run']),client)
    await dispatch(parser.parse_args(['schedule','update','--project','p','--schedule','rule','--notify']),client)
    assert ('POST','/api/schedule/rule/runs/run/notification/retry') in calls


async def test_cli_channel_contacts_uses_cached_search_tool():
    def handler(request):
        assert request.method == 'GET'
        assert request.url.path == '/api/channel-bots/b1/contacts'
        assert request.url.params['project_id'] == 'p1'
        assert request.url.params['query'] == '张三'
        return httpx.Response(200, json={'contacts': [], 'total': 0})
    client = WorkstepClient(transport=httpx.MockTransport(handler))
    args = build_parser().parse_args(['channel','contacts','--project','p1','--bot','b1','--query','张三'])
    assert await dispatch(args, client) == {'contacts': [], 'total': 0}

@pytest.mark.parametrize('title', [None, '修复登录'])
async def test_digital_person_delegation_cli_uses_tracked_runtime(title):
    async def handler(request):
        assert request.url.path == '/api/digital-person/delegate'
        expected = {'project_id':'p','instruction':'修复问题','origin_session_id':'s','request_id':'message-1'}
        if title is not None:
            expected['title'] = title
        assert json.loads(request.content) == expected
        return httpx.Response(200,json={'session_id':'worker','status':'running'})
    argv = ['digital-person','delegate','--project','p','--instruction','修复问题','--session','s','--idempotency-key','message-1','--json']
    if title is not None:
        argv.extend(['--title', title])
    args = build_parser().parse_args(argv)
    result=await dispatch(args,client=WorkstepClient(transport=httpx.MockTransport(handler)))
    assert result['session_id']=='worker'


async def test_digital_person_cli_discovers_and_continues_delegation():
    def handler(request):
        if request.method == 'GET':
            assert request.url.path == '/api/digital-person/delegations'
            assert dict(request.url.params) == {'project_id': 'p', 'origin_session_id': 's'}
            return httpx.Response(200, json={'items': [{'id': 'prior'}]})
        assert request.url.path == '/api/digital-person/delegate'
        assert json.loads(request.content) == {
            'project_id': 'p', 'origin_session_id': 's', 'instruction': '追加要求',
            'request_id': 'follow-up', 'continuation_of': 'prior',
        }
        return httpx.Response(200, json={'session_id': 'worker', 'status': 'queued'})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    parser = build_parser()
    listed = await dispatch(parser.parse_args(['digital-person', 'delegations', '--project', 'p', '--session', 's']), client)
    result = await dispatch(parser.parse_args([
        'digital-person', 'delegate', '--project', 'p', '--session', 's', '--instruction', '追加要求',
        '--idempotency-key', 'follow-up', '--continue-from', listed['items'][0]['id'],
    ]), client)
    assert result == {'session_id': 'worker', 'status': 'queued'}


async def test_existing_delegation_on_old_daemon_does_not_create_a_new_conversation():
    def handler(request):
        assert request.url.path == '/api/digital-person/delegate/existing'
        assert json.loads(request.content)['target_session_id'] == 'existing'
        return httpx.Response(404, json={'detail': 'Not Found'})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    args = build_parser().parse_args([
        'digital-person', 'delegate', '--project', 'p', '--session', 'origin',
        '--target-session', 'existing', '--instruction', '追加要求', '--idempotency-key', 'adopt',
    ])
    assert await dispatch(args, client) == {'ok': False, 'error': 'Not Found'}


@pytest.mark.parametrize(('flags', 'expected'), [
    (['--workflow', 'flow'], {'workflow_id': 'flow'}),
    (['--target-task', 'task'], {'target_task_id': 'task'}),
    (['--target-task', 'task', '--continue-from', 'prior'], {'target_task_id': 'task', 'continuation_of': 'prior'}),
])
async def test_workflow_delegation_cli_preserves_target(flags, expected):
    def handler(request):
        assert request.url.path == '/api/digital-person/delegate'
        body = json.loads(request.content)
        assert all(body[key] == value for key, value in expected.items())
        return httpx.Response(200, json={'id': 'delegation', 'task_id': 'task', 'status': 'running'})
    args = build_parser().parse_args([
        'digital-hub', 'delegate', '--project', 'p', '--session', 'origin', '--instruction', '开发',
        '--idempotency-key', 'workflow-work', *flags,
    ])
    result = await dispatch(args, WorkstepClient(transport=httpx.MockTransport(handler)))
    assert result['task_id'] == 'task'


@pytest.mark.parametrize(('selector', 'session_args', 'query'), [
    ([], [], {}),
    ([], ['--session', 'current'], {'origin_session_id': 'current'}),
    (['--id', 'prior'], [], {'delegation_id': 'prior'}),
    (['--project', 'p'], [], {'project_id': 'p'}),
    (['--id', 'prior'], ['--session', 's'], {'delegation_id': 'prior', 'origin_session_id': 's'}),
])
async def test_digital_person_cli_queries_delegations(selector, session_args, query, monkeypatch):
    monkeypatch.setenv('WORKSTEP_SESSION_ID', 'current')

    def handler(request):
        assert request.method == 'GET'
        assert request.url.path == '/api/digital-person/delegations'
        assert dict(request.url.params) == query
        return httpx.Response(200, json={'items': [{'id': 'prior', 'result': '核对通过'}]})

    client = WorkstepClient(transport=httpx.MockTransport(handler))
    args = build_parser().parse_args(['digital-person', 'delegations', *selector, *session_args])
    result = await dispatch(args, client)
    assert result['items'][0]['result'] == '核对通过'


@pytest.mark.parametrize('resource', ['digital-hub', 'digital-person'])
def test_digital_hub_info_returns_identity_and_statistics(resource, capsys):
    identity = {'name': '小研', 'level': 3, 'experience': 40,
                'next_level_experience': 90, 'skills': [{'id': 'workstep-cli', 'name': 'workstep-cli'}]}
    def handler(request):
        assert request.method == 'GET'
        assert request.url.path == '/api/digital-person/info'
        assert not request.content
        return httpx.Response(200, json=identity)
    assert main([resource, 'info', '--json'], client=WorkstepClient(transport=httpx.MockTransport(handler))) == 0
    assert json.loads(capsys.readouterr().out) == identity


def test_digital_person_stop_uses_existing_host_endpoint(capsys):
    async def handler(request):
        assert request.method=='POST' and request.url.path=='/api/digital-person/check/stop'
        return httpx.Response(200,json={'stopped':True})
    assert main(['digital-person','stop','--json'],client=WorkstepClient(transport=httpx.MockTransport(handler)))==0
    assert json.loads(capsys.readouterr().out)=={'stopped':True}


def test_digital_person_remember_sends_only_the_requested_rule(capsys):
    async def handler(request):
        assert request.method == 'POST' and request.url.path == '/api/digital-person/standing-memory'
        assert json.loads(request.content) == {'rule': '先看原型'}
        return httpx.Response(200, json={'saved': True, 'added': True})

    assert main(['digital-person', 'remember', '--rule', '先看原型', '--json'],
                client=WorkstepClient(transport=httpx.MockTransport(handler))) == 0
    assert json.loads(capsys.readouterr().out) == {'saved': True, 'added': True}


def test_digital_person_standing_memory_get(capsys):
    content = '  ## 画像\n' + '记' * 7989 + '\n  '

    async def handler(request):
        assert request.method == 'GET' and request.url.path == '/api/digital-person/standing-memory'
        return httpx.Response(200, json={'standing_agreements': content})

    assert main(['digital-hub', 'standing-memory', 'get', '--json'],
                client=WorkstepClient(transport=httpx.MockTransport(handler))) == 0
    assert json.loads(capsys.readouterr().out) == {'standing_agreements': content}


@pytest.mark.parametrize('content', ['  ## 更新后的画像\n\n- 约定\n  ', '', '  '])
def test_digital_person_standing_memory_set(capsys, content):
    async def handler(request):
        assert request.method == 'PUT' and request.url.path == '/api/digital-person/standing-memory'
        assert json.loads(request.content) == {'standing_agreements': content}
        return httpx.Response(200, json={'saved': True, 'standing_agreements': content})

    assert main(['digital-hub', 'standing-memory', 'set', '--content', content, '--json'],
                client=WorkstepClient(transport=httpx.MockTransport(handler))) == 0
    assert json.loads(capsys.readouterr().out) == {'saved': True, 'standing_agreements': content}


def test_digital_person_check_uses_existing_host_endpoint(capsys):
    result = {'status': 'accepted'}
    async def handler(request):
        assert request.method == 'POST' and request.url.path == '/api/digital-person/check'
        assert request.url.params['background'] == 'true'
        assert request.extensions['timeout']['read'] == 30.0
        return httpx.Response(200, json=result)
    assert main(['digital-person', 'check', '--json'], client=WorkstepClient(transport=httpx.MockTransport(handler))) == 0
    assert json.loads(capsys.readouterr().out) == result


@pytest.mark.parametrize('detail', ['数字人主动检查未开启', '已有检查正在进行'])
def test_digital_person_check_reports_rejection(capsys, detail):
    async def handler(request):
        return httpx.Response(409, json={'detail': detail})
    assert main(['digital-person', 'check', '--json'], client=WorkstepClient(transport=httpx.MockTransport(handler))) == 1
    assert json.loads(capsys.readouterr().out)['error'] == detail


async def test_digital_person_check_tool_requires_explicit_confirmation():
    async def handler(request):
        pytest.fail('unconfirmed check must not reach the daemon')
    result = await WorkstepClient(transport=httpx.MockTransport(handler)).call('workstep_check_digital_person')
    assert result['ok'] is False
    assert "confirm='yes'" in result['error']


@pytest.mark.parametrize("operation", ["step-handoff", "step-start"])
def test_cli_smart_step_handoff_transport(operation, capsys):
    async def handler(request):
        body = json.loads(request.content or "{}")
        assert request.url.path == "/api/task/t/step/merge/" + ("handoff" if operation == "step-handoff" else "resume")
        if operation == "step-start":
            assert body["handoff"] == "smart"
            assert body["request_id"] == "same-request"
            assert body["allow_pending"] is True
        return httpx.Response(200, json={"status": "prepared"})
    args = ["task", operation, "--project", "p", "--task", "t", "--step", "merge", "--json"]
    if operation == "step-start":
        args += ["--content", "继续合并", "--handoff", "smart", "--request-id", "same-request"]
    assert main(args, client=WorkstepClient(transport=httpx.MockTransport(handler))) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "prepared"


def test_cli_retry_with_smart_handoff(capsys):
    async def handler(request):
        assert request.url.path == "/api/task/t/messages/failed/retry"
        assert json.loads(request.content) == {"handoff": "smart"}
        return httpx.Response(200, json={"status": "queued"})
    assert main(["task", "retry", "--project", "p", "--task", "t", "--message", "failed",
                 "--handoff", "smart", "--json"], client=WorkstepClient(transport=httpx.MockTransport(handler))) == 0
