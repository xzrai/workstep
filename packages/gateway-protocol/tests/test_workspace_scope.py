import pytest
from workstep_gateway_protocol.project_scope import project_http_route_allowed


@pytest.mark.parametrize('path', ['/', '/tasks', '/chat', '/canvas', '/statistics',
                                  '/file-preview', '/favicon.svg', '/assets/app-Ab12.js',
                                  '/assets/styles.css', '/static/favicon.svg'])
def test_project_ticket_can_load_existing_workspace_pages_and_assets(path):
    assert project_http_route_allowed('GET', path, [], 'project-1')


@pytest.mark.parametrize('level', ['read', 'edit'])
@pytest.mark.parametrize('path', ['/assets/app-Ab12.js', '/assets/styles.css', '/static/favicon.svg'])
def test_workspace_assets_accept_gateway_revision_only(level, path):
    allowed = project_http_route_allowed
    revision = [('_workstep_asset', '0457af26fe899a12')]
    assert allowed('GET', path, revision, 'project-1', access_level=level)
    for query in ([('_workstep_asset', '')], [('_workstep_asset', 'invalid')],
                  [*revision, *revision], [*revision, ('project_id', 'private')],
                  [('unexpected', '1')]):
        assert not allowed('GET', path, query, 'project-1', access_level=level)
    for private in ('/assets/../secret.js', '/assets/.env', '/api/system/settings'):
        assert not allowed('GET', private, revision, 'project-1', access_level=level)
    assert not allowed('POST', path, revision, 'project-1', access_level=level)


@pytest.mark.parametrize('method,path', [('POST', '/tasks'), ('GET', '/admin'),
    ('GET', '/assets/.env'), ('GET', '/assets/../secret.js'), ('GET', '/landing'),
    ('GET', '/api/project/list'), ('GET', '/api/system/settings')])
def test_workspace_loading_does_not_open_global_or_private_routes(method, path):
    assert not project_http_route_allowed(method, path, [], 'project-1', access_level='edit')


@pytest.mark.parametrize('path', ['/api/engine/list', '/api/engine/tested-models', '/api/engine/execution/config',
    '/api/engine/coordinator/config', '/api/assistant/list', '/api/provider/list',
    '/api/engine/codex/models', '/api/engine/codex_sdk/quota'])
def test_workspace_catalog_is_project_bound(path):
    allowed = project_http_route_allowed
    assert allowed('GET', path, [('project_id', 'visible')], 'visible')
    assert not allowed('GET', path, [], 'visible')
    assert not allowed('GET', path, [('project_id', 'private')], 'visible')
    assert not allowed('GET', path, [('project_id', 'visible'), ('project_id', 'visible')], 'visible')
    assert not allowed('GET', path, [('project_id', 'visible'), ('refresh', '1')], 'visible')
    assert not allowed('PUT', path, [('project_id', 'visible')], 'visible', access_level='edit')


@pytest.mark.parametrize('level', ['read', 'edit'])
def test_unified_engine_quota_route_is_project_bound_and_supports_refresh(level):
    allowed = project_http_route_allowed
    path = '/api/engine/quota'
    assert allowed('GET', path, [('project_id', 'visible')], 'visible', access_level=level)
    for flag in ('1', '0', 'true', 'false', 'True', 'False'):
        assert allowed('GET', path, [('project_id', 'visible'), ('refresh', flag)], 'visible', access_level=level)
    for invalid in ([], [('project_id', 'private')], [('project_id', 'visible'), ('project_id', 'visible')],
                    [('project_id', 'visible'), ('refresh', 'yes')],
                    [('project_id', 'visible'), ('refresh', '1'), ('refresh', '1')],
                    [('project_id', 'visible'), ('extra', '1')]):
        assert not allowed('GET', path, invalid, 'visible', access_level=level)
    assert not allowed('POST', path, [('project_id', 'visible')], 'visible', access_level='edit')


@pytest.mark.parametrize('level', ['read', 'edit'])
def test_project_session_history_allows_pagination(level):
    allowed = project_http_route_allowed
    query = [('project_id', 'visible'), ('limit', '300'), ('offset', '0')]
    assert allowed('GET', '/api/chat-sessions/session-1', query, 'visible', access_level=level)
    assert allowed('GET', '/api/chat-sessions/session-1', query[:-1] + [('offset', '300')], 'visible', access_level=level)
    assert not allowed('GET', '/api/chat-sessions/session-1', [('project_id', 'private'), *query[1:]], 'visible', access_level=level)
    assert not allowed('GET', '/api/chat-sessions/session-1', [*query, ('project_id', 'visible')], 'visible', access_level=level)
    assert not allowed('GET', '/api/chat-sessions/session-1', [*query, ('offset', '1')], 'visible', access_level=level)
    assert not allowed('GET', '/api/chat-sessions/session-1', [*query, ('unexpected', '1')], 'visible', access_level=level)
    assert not allowed('POST', '/api/chat-sessions/session-1', query, 'visible', access_level=level)


@pytest.mark.parametrize("path", ["/api/chat-sessions/session-1/execution-config",
                                  "/api/chat-sessions/session-1/roundtable/drafts/draft-1"])
def test_shared_chat_edits_are_project_scoped_and_readers_cannot_write(path):
    allowed = project_http_route_allowed
    query = [('project_id', 'visible')]
    for level in ['read', 'edit']:
        assert allowed('GET', path, query, 'visible', access_level=level) == path.endswith('/execution-config')
        assert not allowed('GET', path, [('project_id', 'private')], 'visible', access_level=level)
        assert not allowed('GET', path, query + query, 'visible', access_level=level)
    assert allowed('PATCH', path, query, 'visible', access_level='edit')
    assert not allowed('PATCH', path, query, 'visible', access_level='read')
    assert not allowed('PATCH', path, [('project_id', 'private')], 'visible', access_level='edit')


@pytest.mark.parametrize("method,path", [
    ("POST", "/api/chat-sessions/session-1/roundtable/members"),
    ("DELETE", "/api/chat-sessions/session-1/roundtable/members/member-1"),
])
def test_roundtable_member_management_requires_matching_project_edit_scope(method, path):
    allowed = project_http_route_allowed
    assert allowed(method, path, [("project_id", "visible")], "visible", access_level="edit")
    assert not allowed(method, path, [("project_id", "visible")], "visible", access_level="read")
    assert not allowed(method, path, [("project_id", "private")], "visible", access_level="edit")


@pytest.mark.parametrize('path', ['/api/task/task-1/history', '/api/project-actions/sessions/session-1'])
def test_project_workspace_history_and_action_catalog_routes(path):
    query = [('project_id', 'visible')]
    if path.endswith('/history'): query += [('limit', '300'), ('offset', '0')]
    assert project_http_route_allowed('GET', path, query, 'visible')
    assert not project_http_route_allowed('GET', path, [('project_id', 'private'), *query[1:]], 'visible')
    assert not project_http_route_allowed('GET', path, [*query, ('unknown', '1')], 'visible')
    assert not project_http_route_allowed('GET', path, [*query, ('project_id', 'visible')], 'visible')


def test_session_action_run_is_edit_only_and_project_bound():
    path = '/api/project-actions/sessions/session-1/run'
    query = [('project_id', 'visible')]
    assert project_http_route_allowed('POST', path, query, 'visible', access_level='edit')
    assert not project_http_route_allowed('POST', path, query, 'visible', access_level='read')
    assert not project_http_route_allowed('POST', path, [('project_id', 'private')], 'visible', access_level='edit')


@pytest.mark.parametrize('method,path,extra', [
 ('GET','/api/skills',[]), ('POST','/api/skills/rescan',[]),
 ('GET','/api/templates/list',[]), ('GET','/api/templates/development',[]),
 ('GET','/api/tasks/task-1/actions',[('step_key','build')]),
 ('POST','/api/tasks/task-1/actions/run',[]), ('GET','/api/action-runs/run-1',[]),
 ('POST','/api/action-runs/run-1/stop',[]),
 ('GET','/api/workflow/generate/history',[('workflow_id','flow-1')]),
 ('POST','/api/workflow/generate/chat',[]),
 ('DELETE','/api/workflow/generate/history',[('workflow_id','flow-1')]),
 ('POST','/api/task-draft/chat',[]), ('POST','/api/task-draft/session-1/stop',[]),
 ('POST','/api/project/save-steps',[('workflow_id','flow-1')]),
 ('GET','/api/schedule/notification-options',[('task_id','task-1')]),
 ('DELETE','/api/task/task-1/discussion-groups/bot-1/group-1',[('notify','true')]),
 ('POST','/api/schedule/schedule-1/runs/run-1/notification/retry',[]),
 ('GET','/api/schedule/list',[]), ('POST','/api/schedule/create',[]),
 ('GET','/api/schedule/schedule-1/runs',[('limit','100'),('offset','0')]),
 ('GET','/api/pending-message-inserts',[('target_message_id','message-1')]),
 ('POST','/api/pending-message-inserts',[]),
 ('GET','/api/git/projects/visible/repositories',[('refresh','true')]),
 ('GET','/api/git/worktrees/tree-1/status',[]), ('POST','/api/git/worktrees/tree-1/commit',[]),
])
def test_project_workspace_complete_route_contract(method,path,extra):
 q=[('project_id','visible'),*extra]
 assert project_http_route_allowed(method,path,q,'visible',access_level='edit')
 assert not project_http_route_allowed(method,path,[('project_id','private'),*extra],'visible',access_level='edit')
 assert not project_http_route_allowed(method,path,[*q,('unknown','x')],'visible',access_level='edit')
 assert not project_http_route_allowed(method,path,q,'private',access_level='edit')
 if method != 'GET': assert not project_http_route_allowed(method,path,q,'visible',access_level='read')


def test_project_contract_does_not_open_device_settings_or_git_credentials():
 q=[('project_id','visible')]
 for path in ['/api/system/settings','/api/gateway-platform/settings','/api/git/credentials','/api/git/worktrees/tree-1/identity/global']:
  assert not project_http_route_allowed('GET',path,q,'visible',access_level='edit')
  assert not project_http_route_allowed('PUT',path,q,'visible',access_level='edit')
 assert not project_http_route_allowed('GET','/api/git/projects/private/repositories',q,'visible',access_level='edit')


@pytest.mark.parametrize('level', ['read', 'edit'])
def test_notification_collection_is_read_only_and_bound_to_one_project(level):
    path = '/api/completion-notifications/recent'
    query = [('project_id', 'visible'), ('since', '123.5')]
    allowed = project_http_route_allowed
    assert allowed('GET', path, query, 'visible', access_level=level)
    assert allowed('GET', path, query[:1], 'visible', access_level=level)
    for invalid in ([], [('project_id', 'private')], [*query, ('project_id', 'visible')],
                    [*query, ('since', '0')], [*query, ('unexpected', '1')]):
        assert not allowed('GET', path, invalid, 'visible', access_level=level)
    for method in ('POST', 'PUT', 'DELETE'):
        assert not allowed(method, path, query[:1], 'visible', access_level=level)
    for other in ('/api/completion-notifications/public-key', '/api/completion-notifications/subscriptions'):
        assert not allowed('GET', other, query[:1], 'visible', access_level=level)


def test_skin_catalog_is_read_only_and_bound_to_project():
    from workstep_gateway_protocol import project_http_route_allowed
    for path in ("/api/skins", "/api/skins/contract", "/api/skins/ocean", "/api/skins/assets/" + "a" * 64 + "/wall.png"):
        assert project_http_route_allowed("GET", path, [("project_id", "p")], "p", access_level="read")
        assert not project_http_route_allowed("GET", path, [("project_id", "other")], "p", access_level="edit")
        assert not project_http_route_allowed("POST", path, [("project_id", "p")], "p", access_level="edit")
    for path in ("/api/skins/register", "/api/skins/validate", "/api/skins/ocean/export"):
        assert not project_http_route_allowed("GET", path, [("project_id", "p")], "p", access_level="edit")


@pytest.mark.parametrize('name', ['theme.js', 'theme.css', 'assets/image.png', 'assets/font.woff2'])
def test_skin_v2_files_are_read_only_and_project_bound(name):
    path = '/api/skins/files/' + 'a' * 64 + '/' + name
    allowed = project_http_route_allowed
    assert allowed('GET', path, [('project_id', 'visible')], 'visible')
    assert not allowed('GET', path, [('project_id', 'private')], 'visible')
    assert not allowed('GET', path, [], 'visible')
    assert not allowed('GET', path, [('project_id', 'visible'), ('extra', '1')], 'visible')
    assert not allowed('POST', path, [('project_id', 'visible')], 'visible', access_level='edit')
    for file in ['skin.json', 'assets/../theme.js', 'assets/code.js', 'assets/.secret']:
        assert not allowed('GET', '/api/skins/files/' + 'a' * 64 + '/' + file, [('project_id', 'visible')], 'visible')


@pytest.mark.parametrize('level', ['read', 'edit'])
def test_personal_appearance_does_not_require_project_write_permission(level):
    path = '/api/appearance/preferences'
    for method in ('GET', 'PATCH'):
        assert project_http_route_allowed(method, path, [], 'p', access_level=level)
        assert not project_http_route_allowed(method, path, [('user_id', 'other')], 'p', access_level=level)
    for method in ('POST', 'PUT', 'DELETE'):
        assert not project_http_route_allowed(method, path, [], 'p', access_level=level)
    assert project_http_route_allowed('GET', '/appearance', [], 'p', access_level=level)


@pytest.mark.parametrize('path,extra', [
    ('/api/task/t/messages/m/events', []),
    ('/api/chat-sessions/s/messages/m/events', []),
    ('/api/workflow/generate/history/messages/m/events', [('workflow_id', 'w')]),
])
def test_file_change_index_reads_keep_project_scope(path, extra):
    query = [('project_id', 'p'), ('file_changes', 'true'), ('file_path', 'src/a.py'), *extra]
    assert project_http_route_allowed('GET', path, query, 'p', access_level='read')
    assert not project_http_route_allowed('GET', path, query, 'other', access_level='read')
    assert not project_http_route_allowed('GET', path, [*query, ('unexpected', 'x')], 'p')
    assert not project_http_route_allowed('GET', path, [*query, ('file_path', 'b.py')], 'p')


def test_conversation_groups_respect_project_read_and_edit_scope():
    path = '/api/chat-sessions/groups'
    query = [('project_id', 'visible')]
    allowed = project_http_route_allowed
    assert allowed('GET', path, query, 'visible', access_level='read')
    assert not allowed('POST', path, query, 'visible', access_level='read')
    assert allowed('POST', path, query, 'visible', access_level='edit')
    assert not allowed('POST', path, query, 'private', access_level='edit')
    assert not allowed('POST', path, query + query, 'visible', access_level='edit')


def test_connectors_expose_only_project_catalog_and_edit_selection():
    allowed = project_http_route_allowed
    query = [('project_id', 'p'), ('session_id', 's'), ('engine_id', 'codex')]
    assert allowed('GET', '/api/connectors/available', query, 'p', access_level='read')
    assert not allowed('GET', '/api/connectors/available', query, 'other', access_level='read')
    assert not allowed('GET', '/api/connectors/available', query + [('project_id', 'p')], 'p')
    assert allowed('PUT', '/api/connectors/selection', [('project_id', 'p')], 'p', access_level='edit')
    assert not allowed('PUT', '/api/connectors/selection', [('project_id', 'p')], 'p', access_level='read')
    for path in ['/api/connectors', '/api/connectors/scan', '/api/connectors/id/test']:
        for method in ['GET', 'POST', 'PUT', 'DELETE']:
            assert not allowed(method, path, [('project_id', 'p')], 'p', access_level='edit')


def test_chat_read_receipt_is_scoped_to_the_editable_project():
    path='/api/chat-sessions/session-1/read'
    query=[('project_id','visible')]
    assert project_http_route_allowed('POST',path,query,'visible',access_level='edit')
    assert not project_http_route_allowed('POST',path,query,'visible',access_level='read')
    assert not project_http_route_allowed('POST',path,[('project_id','other')],'visible',access_level='edit')
    assert not project_http_route_allowed('POST',path,query+query,'visible',access_level='edit')


@pytest.mark.parametrize('level', ['read', 'edit'])
def test_direct_chat_message_read_scope(level):
    allowed = project_http_route_allowed
    path = '/api/chat-sessions/5739c385-0f1b-4292-bd18-5beeb30f71fa-abcd-4abc-abcd-123456789abc/messages/m1'
    assert allowed('GET', path, [('project_id', 'visible')], 'visible', access_level=level)
    for query in ([], [('project_id', 'private')], [('project_id', 'visible'), ('project_id', 'visible')],
                  [('project_id', 'visible'), ('extra', '1')]):
        assert not allowed('GET', path, query, 'visible', access_level=level)



def test_roundtable_batch_requires_matching_project_edit_access():
    path = "/api/chat-sessions/session-1/roundtable/drafts/batch"
    for level in ("read", "edit"):
        assert project_http_route_allowed("POST", path, [("project_id", "visible")], "visible",
                                          access_level=level) == (level == "edit")
        assert not project_http_route_allowed("POST", path, [("project_id", "other")], "visible", access_level=level)


def test_engine_quota_provider_targets_are_project_bound():
    path = '/api/engine/quota'
    query = [('project_id', 'visible'), ('engine_id', 'codex_sdk'), ('provider_id', 'prov_work')]
    assert project_http_route_allowed('GET', path, query, 'visible')
    assert project_http_route_allowed('GET', path, [*query, ('include_accounts', '1')], 'visible')
    assert not project_http_route_allowed('GET', path, query, 'private')
    assert not project_http_route_allowed('GET', path, [*query, ('provider_id', 'prov_other')], 'visible')
    assert not project_http_route_allowed('GET', path, [*query[:2], ('provider_id', '../other')], 'visible')
