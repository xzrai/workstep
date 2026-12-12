"""Security boundary for the privileged desktop API used by Electron."""

from __future__ import annotations

import asyncio
import hmac
import os
import re
from contextlib import nullcontext

from fastapi import WebSocket
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse
from workstep_gateway_protocol.voice_assets import is_voice_worker
from services.gateway_client.browser_login import local_session_cookie_name

from services.remote_access import ActorSnapshot, actor_context, authenticated_remote_dispatch, is_project_upload_path, native_workspace_context
from services.project_request_audit import record_remote_request_failure
from services.project_scope import project_http_allowed


DESKTOP_TOKEN_HEADER = "x-workstep-desktop-token"
LOCAL_SESSION_HEADER = "x-workstep-local-session"


def browser_origin_allowed(request: Request | WebSocket) -> bool:
    """Keep the Host boundary when a proxy terminates browser TLS.

    No forwarded header can supply a different authority. HTTPS may arrive
    over HTTP internally, but HTTP origins cannot downgrade an HTTPS request.
    """
    scheme = 'https' if request.url.scheme in ('https', 'wss') else 'http'
    authority = request.url.netloc
    origin = request.headers.get('origin')
    return (origin == f'{scheme}://{authority}'
            or (scheme == 'http' and origin == f'https://{authority}'))


async def _remote_task_share_management(request: Request) -> bool:
    """Keep LAN link management separate from public link authentication."""
    from services.authorization import current_access
    if not re.fullmatch(r'/api/task-share/(?!public/)[^/]+(?:/create)?', request.url.path):
        return False
    project_id = request.query_params.get('project_id')
    if not project_id:
        return False
    access = current_access()
    if access.allows_lan_share_management(project_id):
        return True
    if access.restricted or "webrtc_remote_actor" in request.scope or "gateway_remote_actor" in request.scope:
        return False
    from api.remote_project import remote_project_registry
    return await asyncio.to_thread(remote_project_registry.get, project_id) is not None


CONTENT_SECURITY_POLICY = "; ".join(
    (
        "default-src 'self'",
        "script-src 'self' 'unsafe-inline'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob: https:",
        "font-src 'self' data:",
        "connect-src 'self' ws://127.0.0.1:* ws://localhost:*",
        "object-src 'none'",
        "base-uri 'self'",
        "frame-ancestors *",
        "form-action 'self'",
    )
)

# Only first-party application documents need capture. Uploaded/project HTML,
# shares, API responses and the landing site retain the deny-all policy.
_MEDIA_CAPTURE_DOCUMENTS = frozenset({
    '/', '/index.html', '/chat', '/tasks', '/canvas', '/statistics',
    '/schedules', '/appearance', '/git', '/file-preview', '/companion',
})

REMOTE_NATIVE_PATHS = frozenset({
    "/api/fs/open-directory", "/api/fs/open-session-journal", "/api/fs/directory-openers",
    "/api/project/init", "/api/project/register",
})
REMOTE_PROJECT_SCOPED_FS = frozenset({
    "/api/fs/browse", "/api/fs/search", "/api/fs/file", "/api/fs/preview",
    "/api/fs/serve", "/api/fs/upload/file", "/api/fs/upload/image",
})
SHARE_ARTIFACT_CONTENT = re.compile(r"/api/platform-share/artifacts/[0-9a-f]{64}/(?:content|preview)\Z")
SHARE_UPLOAD_CONTENT = re.compile(r"/api/platform-share/uploads/t[0-9a-f]{24}-[0-9a-f]{32}\.[a-z0-9]{1,10}\Z")
SHARE_GIT_READ = re.compile(r"/api/platform-share/git/read/(?:repositories|history|changes|diff|blame|remotes|browse|preview|content)/[0-9a-f]{2,16384}\Z")
SHARE_GIT_STATUS = re.compile(r"/api/platform-share/git/worktrees/[0-9a-f]{24}/status\Z")
SHARE_GIT_BRANCHES = re.compile(r"/api/platform-share/git/worktrees/[0-9a-f]{24}/branches\Z")
SHARE_GIT_COMMIT = re.compile(r"/api/platform-share/git/worktrees/[0-9a-f]{24}/commit\Z")
SHARE_GIT_SYNC = re.compile(r"/api/platform-share/git/worktrees/[0-9a-f]{24}/(?:pull|push)\Z")
SHARE_GIT_BRANCH_WRITE = re.compile(r"/api/platform-share/git/worktrees/[0-9a-f]{24}/(?:switch|fetch|branches|branches/delete)\Z")
SHARE_HISTORY_PAGE = re.compile(r"/api/platform-share/history/(?:0|[1-9][0-9]{0,5})\Z")
SHARE_EVENTS_PAGE = re.compile(
    r"/api/platform-share/events/[A-Za-z0-9_-]{1,128}/(?:0|[1-9][0-9]{0,8})\Z"
)
SHARE_STEP_WRITE = re.compile(
    r"/api/platform-share/steps/[A-Za-z0-9_-]{1,128}/(?:message|resume|cancel)\Z"
)
SHARE_REVIEW_WRITE = re.compile(
    r"/api/platform-share/steps/[A-Za-z0-9_-]{1,128}/review/(?:approve|reject|force_approve|terminate|complete_task)\Z"
)
SHARE_INTERVENTION_WRITE = re.compile(
    r"/api/platform-share/interventions/[A-Za-z0-9_-]{1,128}/respond\Z"
)
SHARE_COORDINATOR_WRITE = re.compile(r"/api/platform-share/actions/[A-Za-z0-9_-]{1,128}/(?:confirm|cancel)\Z")


def gateway_device_owner(request: Request) -> bool:
    actor = request.scope.get('gateway_remote_actor')
    return bool(actor is not None and getattr(actor, 'project_id', False) is None
                and request.scope.get('gateway_device_owner') is True)


def webrtc_bridge_authenticated(request: Request | WebSocket) -> bool:
    scope = getattr(request, "scope", {})
    if scope.get("webrtc_remote_actor") is None:
        return False
    expected = getattr(request.app.state, "webrtc_scope_token", None)
    return expected is not None and scope.get("webrtc_bridge_token") is expected


def webrtc_device_owner(request: Request) -> bool:
    return webrtc_bridge_authenticated(request) and request.scope.get("webrtc_device_owner") is True


def _remote_filesystem_denied(request: Request) -> bool:
    path = request.url.path
    if path in ('/api/project/init', '/api/project/register', '/api/fs/browse', '/api/fs/search', '/api/fs/mkdir'):
        if gateway_device_owner(request) or webrtc_device_owner(request): return False
        if path == '/api/fs/mkdir': return True
    if path in REMOTE_NATIVE_PATHS:
        return True
    if path in REMOTE_PROJECT_SCOPED_FS or path.startswith("/api/fs/raw/") or path.startswith("/api/fs/serve/"):
        return not bool(request.query_params.get("project_id"))
    return False


def _desktop_token() -> str | None:
    if os.environ.get("WORKSTEP_DESKTOP_RUNTIME") != "1":
        return None
    return os.environ.get("WORKSTEP_DESKTOP_TOKEN", "")


def _valid_token(value: str | None) -> bool:
    expected = _desktop_token()
    if expected is None:
        return True
    if not expected or not value:
        return False
    return hmac.compare_digest(value, expected)


def desktop_request_authenticated(request: Request) -> bool:
    from services.local_cli import local_cli_authenticated
    return _valid_token(request.headers.get(DESKTOP_TOKEN_HEADER)) or local_cli_authenticated(request)


def desktop_runtime_authenticated(request: Request | WebSocket) -> bool:
    """Verify the per-launch Electron credential, never a client-supplied flag."""
    from services.local_cli import local_cli_authenticated
    return (isinstance(request, Request) and local_cli_authenticated(request)) or (_desktop_token() is not None
            and "gateway_remote_actor" not in request.scope
            and "webrtc_remote_actor" not in request.scope
            and _valid_token(request.headers.get(DESKTOP_TOKEN_HEADER)))


def _remote_access_enabled(app) -> bool:
    service = getattr(app.state, "remote_access_service", None)
    return bool(service and service.settings().get("enabled"))


async def desktop_websocket_allowed(ws: WebSocket) -> bool:
    """Require the Electron main-process header in packaged desktop mode."""

    gateway_client = getattr(ws.app.state, "gateway_client", None)
    if ws.url.path == "/ws/remote-project":
        # Native LAN connections authenticate their project invitation/device
        # credential in the remote host handler, independently of Gateway login.
        return ('gateway_remote_actor' not in ws.scope and 'webrtc_remote_actor' not in ws.scope and (
            desktop_runtime_authenticated(ws)
            or await asyncio.to_thread(_remote_access_enabled, ws.app)))
    if webrtc_bridge_authenticated(ws):
        from dataclasses import replace
        from services.config import config_store
        name = await asyncio.to_thread(config_store.get_user_name)
        ws.scope["managed_actor"] = replace(ws.scope["webrtc_remote_actor"], display_name=name, username=name)
        return True
    remote_actor = ws.scope.get("gateway_remote_actor")
    if (remote_actor is not None and gateway_client is not None
            and getattr(gateway_client, "managed_config", None) is not None):
        if remote_actor.project_id is not None and ws.url.path != "/ws":
            return False
        ws.scope["managed_actor"] = remote_actor
        return True

    # 显式 session header 兼容 TLS 终结反代；浏览器自动携带的 cookie
    # 必须另行校验 Origin，避免跨站 WebSocket 使用本机会话。
    if gateway_client is None or getattr(gateway_client, "managed_config", None) is None:
        return (_valid_token(ws.headers.get(DESKTOP_TOKEN_HEADER))
                or await asyncio.to_thread(_remote_access_enabled, ws.app))
    desktop_authenticated = desktop_runtime_authenticated(ws)
    local_workspace = await local_gateway_workspace_active(ws)
    if local_workspace and not desktop_authenticated and not browser_origin_allowed(ws):
        return False
    if not desktop_authenticated and ws.cookies.get(local_session_cookie_name(ws.app)) and not ws.headers.get(LOCAL_SESSION_HEADER):
        if not browser_origin_allowed(ws):
            return False
    browser_login = getattr(ws.app.state, 'gateway_browser_login', None)
    desktop_session = getattr(browser_login, 'desktop_local_session', None) if desktop_authenticated else None
    actor = gateway_client.local_sessions.resolve(ws.headers.get(LOCAL_SESSION_HEADER) or ws.cookies.get(local_session_cookie_name(ws.app)) or desktop_session)
    if actor is None and (desktop_authenticated or local_workspace):
        actor = getattr(gateway_client, 'current_actor', None)
    if actor is None:
        return desktop_authenticated or local_workspace or await asyncio.to_thread(_remote_access_enabled, ws.app)
    if actor.project_id is not None:
        return False
    ws.scope["managed_actor"] = actor
    return True


def local_gateway_fallback_allowed(request: Request | WebSocket) -> bool:
    from services.remote_access import _client_host
    loopback = ("127.0.0.1", "::1", "localhost")
    local = desktop_runtime_authenticated(request) or (
        _desktop_token() is None and request.client is not None
        and _client_host(request.headers, request.client) in loopback and request.url.hostname in loopback)
    return bool(local and "gateway_remote_actor" not in request.scope
        and "webrtc_remote_actor" not in request.scope
        and request.scope.get("gateway_share_scope") is None
        and not os.environ.get("WORKSTEP_MANAGED_BUNDLE_DIR"))


async def gateway_workspace_access_allowed(request: Request | WebSocket) -> bool:
    if local_gateway_fallback_allowed(request):
        return True
    if ('gateway_remote_actor' in request.scope
            or 'webrtc_remote_actor' in request.scope
            or request.scope.get('gateway_share_scope') is not None
            or os.environ.get('WORKSTEP_MANAGED_BUNDLE_DIR')):
        return False
    # LAN browsers retain their existing native access-password boundary.
    # A temporary cookie alone never grants access from another machine.
    from api.workspace_access import native_browser_access
    return await asyncio.to_thread(native_browser_access, request)


async def local_gateway_workspace_active(request: Request | WebSocket) -> bool:
    login = getattr(request.app.state, "gateway_browser_login", None)
    expected = getattr(login, "local_workspace_token", None)
    value = request.cookies.get(local_session_cookie_name(request.app) + '_workspace', '')
    return bool(expected and value and hmac.compare_digest(value, expected)
                and await gateway_workspace_access_allowed(request))


def set_local_gateway_workspace_cookie(request: Request, response):
    login = request.app.state.gateway_browser_login
    response.set_cookie(local_session_cookie_name(request.app) + '_workspace',
                        login.local_workspace_token, httponly=True, samesite='strict',
                        secure=request.url.scheme == 'https', path='/')
    response.headers['Cache-Control'] = 'no-store'
    return response


class DesktopSecurityMiddleware(BaseHTTPMiddleware):
    """Authenticate privileged desktop APIs and attach browser hardening headers."""

    async def dispatch(self, request: Request, call_next):
        if request.method == 'OPTIONS' and re.fullmatch(
                r'/api/fs/html-resource/[^/]+/[A-Za-z0-9_-]{43}/.+', request.url.path):
            from starlette.responses import Response
            from workstep_gateway_protocol.html_preview import preview_preflight_headers
            return Response(status_code=204, headers=preview_preflight_headers())
        if (request.scope.get('gateway_remote_actor') is None
                and authenticated_remote_dispatch() is None
                and request.method == 'GET' and re.fullmatch(
                    r'/api/fs/html-resource/[^/]+/[A-Za-z0-9_-]{1,128}/.+', request.url.path)):
            # This exact read-only route authenticates with its expiring file
            # capability. It must never inherit the viewer's browser identity.
            with actor_context(None):
                return await call_next(request)
        from workstep_gateway_protocol.hooks import HOOK_PATH
        if HOOK_PATH.fullmatch(request.url.path):
            # Only this narrow ingress authenticates with its own hook token.
            # It never inherits a browser/Gateway user identity.
            with actor_context(None):
                response = await call_next(request)
            response.headers['Cache-Control'] = 'no-store'
            response.headers['Referrer-Policy'] = 'no-referrer'
            return response
        desktop_authenticated = desktop_runtime_authenticated(request)
        native_dispatch = authenticated_remote_dispatch() is not None
        # The login page and Electron both return with this marker. Complete
        # the browser fallback without stopping the Gateway's retry lifecycle.
        if (request.method == "GET" and request.url.path == "/"
                and request.query_params.get("gateway_auth") == "cancelled"
                and await gateway_workspace_access_allowed(request)):
            browser_login = getattr(request.app.state, "gateway_browser_login", None)
            if browser_login is not None:
                return set_local_gateway_workspace_cookie(
                    request, RedirectResponse('/', status_code=303))
        local_workspace = await local_gateway_workspace_active(request)
        if (local_workspace and request.method not in ('GET', 'HEAD', 'OPTIONS')
                and not browser_origin_allowed(request)):
            return JSONResponse({'detail': 'same-origin request required'}, status_code=403)
        protected = (request.url.path.startswith(("/api/", "/docs", "/redoc", "/openapi.json"))
                     or is_project_upload_path(request.url.path))
        gateway_client = getattr(request.app.state, "gateway_client", None)
        managed = gateway_client is not None and getattr(gateway_client, "managed_config", None) is not None
        actor = request.scope.get("gateway_remote_actor")
        webrtc_bridge = webrtc_bridge_authenticated(request)
        webrtc_actor = request.scope.get("webrtc_remote_actor") if webrtc_bridge else None
        remote_bridge = actor is not None and managed
        native_public_share = (managed and actor is None and not webrtc_bridge
            and request.url.path.startswith('/api/task-share/public/')
            and await asyncio.to_thread(_remote_access_enabled, request.app))
        remote_access = request.url.path == '/api/health' or (
            (protected or request.url.path == "/") and not remote_bridge and not webrtc_bridge
            and not desktop_authenticated
            and request.url.path != '/api/health' and not native_public_share
            and await asyncio.to_thread(_remote_access_enabled, request.app)
        )
        if (remote_access and managed and protected and request.url.path != '/api/health'
                and not (request.method == 'GET' and request.url.path == '/api/remote-project/access/status')
                and not (request.method == 'POST' and request.url.path == '/api/remote-project/access/unlock')):
            remote_access = await gateway_workspace_access_allowed(request)
        share_scope = request.scope.get("gateway_share_scope")
        if managed and (share_scope is not None or request.url.path.startswith("/api/platform-share/")):
            if (not remote_bridge or not isinstance(share_scope, dict)
                    or (request.method == "GET" and request.url.path not in (
                        "/api/platform-share/task", "/api/platform-share/history",
                        "/api/platform-share/artifacts", "/api/platform-share/reviews",
                        "/api/platform-share/interventions",
                        "/api/platform-share/git/workspace",
                        "/api/platform-share/execution-report", "/api/platform-share/schedules")
                        and not SHARE_ARTIFACT_CONTENT.fullmatch(request.url.path)
                        and not SHARE_UPLOAD_CONTENT.fullmatch(request.url.path)
                        and not SHARE_GIT_READ.fullmatch(request.url.path)
                        and not SHARE_GIT_STATUS.fullmatch(request.url.path)
                        and not SHARE_GIT_BRANCHES.fullmatch(request.url.path)
                        and not SHARE_HISTORY_PAGE.fullmatch(request.url.path)
                        and not SHARE_EVENTS_PAGE.fullmatch(request.url.path)
                        and not re.fullmatch(r"/api/platform-share/file-changes/[A-Za-z0-9_-]{1,128}/[0-9a-f]{2,16384}", request.url.path))
                    or (request.method == "POST" and (
                        share_scope.get("mode") != "interactive"
                        or (not SHARE_STEP_WRITE.fullmatch(request.url.path)
                            and not SHARE_REVIEW_WRITE.fullmatch(request.url.path)
                            and not SHARE_INTERVENTION_WRITE.fullmatch(request.url.path)
                            and not SHARE_COORDINATOR_WRITE.fullmatch(request.url.path)
                            and not SHARE_GIT_COMMIT.fullmatch(request.url.path)
                            and not SHARE_GIT_SYNC.fullmatch(request.url.path)
                            and not SHARE_GIT_BRANCH_WRITE.fullmatch(request.url.path)
                            and request.url.path not in {"/api/platform-share/uploads", "/api/platform-share/operation"})))
                    or request.method not in ("GET", "POST")
                    or request.url.query):
                response = JSONResponse({"detail": "share scope denied"}, status_code=403)
                response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
                return response
            request.state.gateway_share_scope = share_scope
        if remote_bridge and actor.project_id is not None and not project_http_allowed(
                request.method, request.url.path, list(request.query_params.multi_items()),
                actor.project_id, actor.project_access_level,
                actor.remote_task_create):
            await record_remote_request_failure(actor, 403, "project_scope")
            response = JSONResponse({"detail": "project scope denied"}, status_code=403)
            response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
            return response
        if (remote_bridge or webrtc_bridge) and _remote_filesystem_denied(request):
            if remote_bridge:
                await record_remote_request_failure(actor, 403, "host_filesystem_scope")
            response = JSONResponse({"detail": "remote host filesystem access unavailable"}, status_code=403)
            response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
            return response
        if managed and protected and not remote_bridge and not webrtc_bridge and not native_dispatch:
            browser_login = getattr(request.app.state, 'gateway_browser_login', None)
            desktop_session = getattr(browser_login, 'desktop_local_session', None) if desktop_authenticated else None
            actor = gateway_client.local_sessions.resolve(request.headers.get(LOCAL_SESSION_HEADER) or request.cookies.get(local_session_cookie_name(request.app)) or desktop_session)
            if actor is None and (desktop_authenticated or local_workspace):
                actor = getattr(gateway_client, 'current_actor', None)
        if (managed and not desktop_authenticated and not webrtc_bridge and actor is not None and request.cookies.get(local_session_cookie_name(request.app))
                and not request.headers.get(LOCAL_SESSION_HEADER) and request.method not in ("GET", "HEAD", "OPTIONS")
                and not browser_origin_allowed(request)):
            return JSONResponse({"detail": "same-origin request required"}, status_code=403)
        if (managed and not remote_bridge and not webrtc_bridge and not desktop_authenticated and not local_workspace and not remote_access and request.url.path == "/"
                and request.query_params.get("gateway_auth") != "cancelled"
                and getattr(request.app.state, "gateway_browser_login", None) is not None
                and gateway_client.local_sessions.resolve(request.headers.get(LOCAL_SESSION_HEADER) or request.cookies.get(local_session_cookie_name(request.app))) is None):
            return RedirectResponse("/gateway/login", status_code=303)
        browser_session = managed and actor is not None and actor.project_id is None
        denied = protected and not native_public_share and not webrtc_bridge and (
            (not remote_bridge and not native_dispatch and not remote_access and not browser_session and not local_workspace
             and request.url.path != "/api/gateway-platform/callback"
             and not desktop_request_authenticated(request))
            or (managed and not remote_bridge and not native_dispatch and not desktop_authenticated and not local_workspace and not remote_access and request.url.path not in ("/api/managed/bootstrap", "/api/health", "/api/gateway-platform/settings", "/api/gateway-platform/login", "/api/gateway-platform/local-workspace", "/api/gateway-platform/callback") and actor is None)
        )
        # BrowserActorMiddleware runs outside this middleware. Only reject a
        # missing Gateway identity after resolving authenticated sessions and
        # native host access, so a valid signed-in request is never rejected.
        if (not denied and actor is None and managed and protected and remote_access
                and not native_dispatch and local_gateway_fallback_allowed(request)):
            actor = getattr(gateway_client, 'current_actor', None)
        pending_identity = False
        saving_hooks = request.method == 'PUT' and bool(
            re.fullmatch(r'/api/workflow/[^/]+/hooks', request.url.path)
        )
        identity_operation = saving_hooks or any(request.url.path == prefix or request.url.path.startswith(prefix + '/')
            for prefix in ('/api/task', '/api/tasks', '/api/task-draft', '/api/chat-sessions',
                           '/api/task-dispatch', '/api/workflow-debug',
                           '/api/schedule', '/api/pending-message-inserts',
                           '/api/workflow/generate', '/api/prototype',
                           '/api/digital-person/delegate', '/api/digital-person/check',
                           '/api/project-actions/sessions'))
        # Waiting for account recovery must not prevent native owners from
        # stopping work or managing host resources under their existing grants.
        if request.url.path.rsplit('/', 1)[-1] in {'stop', 'cancel', 'pause', 'terminate'}:
            identity_operation = False
        if (not denied and actor is None and not webrtc_bridge and not native_dispatch
                and identity_operation and request.method not in ('GET', 'HEAD', 'OPTIONS')
                and (desktop_authenticated or local_gateway_fallback_allowed(request))
                ):
            from api.system_settings import _configured_gateway_mode
            pending_identity = managed or await asyncio.to_thread(_configured_gateway_mode)
        p2p_host_actor = None
        if not denied and webrtc_bridge:
            from services.remote_access import get_host_actor
            p2p_host_actor = await asyncio.to_thread(get_host_actor)
            if identity_operation and request.method not in ('GET', 'HEAD', 'OPTIONS'):
                if not webrtc_device_owner(request):
                    return JSONResponse({'detail': 'Host workspace access required'}, status_code=403)
                if p2p_host_actor is None:
                    from api.system_settings import _configured_gateway_mode
                    pending_identity = managed or await asyncio.to_thread(_configured_gateway_mode)
                elif managed:
                    # Account changes can reach the live connection and saved
                    # host profile at different times. Never sign as the old user.
                    bound_user = getattr(gateway_client, 'current_user_id', None)
                    pending_identity = (
                        (saving_hooks and p2p_host_actor.identity_source != 'gateway')
                        or (bound_user is not None and p2p_host_actor.actor_id != bound_user)
                    )
        async def dispatch_workspace():
            if managed and request.url.path.startswith('/api/task-share/'):
                public = request.url.path.startswith('/api/task-share/public/')
                allowed = native_public_share if public else await _remote_task_share_management(request)
                if not allowed:
                    return JSONResponse({"detail": "LAN share access unavailable"}, status_code=403)
            return await call_next(request)

        if denied:
            response = JSONResponse(
                {"detail": "desktop authentication required"}, status_code=401,
            )
            if managed and not desktop_authenticated and not remote_bridge and getattr(request.app.state, 'gateway_browser_login', None) is not None:
                response.headers["X-WorkStep-Gateway-Login"] = "/gateway/login"
            if managed and protected and _valid_token(request.headers.get(DESKTOP_TOKEN_HEADER)):
                response.headers["X-WorkStep-Managed-Session-Expired"] = "1"
        elif pending_identity:
            response = JSONResponse({'detail': 'Gateway login required'}, status_code=401,
                                    headers={'X-WorkStep-Gateway-Login': '/gateway/login'})
        elif webrtc_bridge and webrtc_actor is not None:
            from services.remote_access import host_attribution_context
            host_owner = webrtc_device_owner(request)
            host_actor = p2p_host_actor if host_owner else None
            context = actor_context(ActorSnapshot(
                actor_id=webrtc_actor.user_id,
                user_name=host_actor.user_name if host_actor else '',
                device_id=webrtc_actor.device_id,
                device_name=webrtc_actor.device_id,
                source="remote",
                username=host_actor.username if host_actor else None,
                access_source="webrtc_p2p",
            ))
            with context, native_workspace_context(host_owner), host_attribution_context(host_actor):
                response = await dispatch_workspace()
        else:
            from services.remote_access import get_host_actor, host_attribution_context, get_current_actor
            raw_actor = get_current_actor()
            host_actor = (await asyncio.to_thread(get_host_actor)
                          if actor is None and not native_dispatch and request.url.path.startswith('/api/')
                          and request.url.path != '/api/health'
                          and (raw_actor is None or getattr(raw_actor, 'source', None) in {'local', 'browser'}
                               and getattr(raw_actor, 'access_source', None) != 'remote_browser')
                          and (local_workspace or desktop_authenticated or local_gateway_fallback_allowed(request))
                          else None)
            host_context = host_attribution_context(host_actor) if host_actor is not None else nullcontext()
            if actor is not None:
                request.state.managed_actor = actor
            context = actor_context(ActorSnapshot(
                actor_id=actor.user_id,
                user_name=actor.display_name or actor.username,
                device_id=actor.device_id, device_name=actor.device_id,
                source="managed",
                project_id=actor.project_id,
                access_level=actor.project_access_level,
                remote_task_create=actor.remote_task_create,
                username=actor.username,
                provider_ids=actor.provider_ids,
                provider_grant_expires_at=actor.provider_grant_expires_at,
                access_source=("gateway_share" if share_scope else "gateway") if remote_bridge else None,
            )) if actor is not None else nullcontext()
            # A Gateway session supplies attribution. Only the independently
            # authenticated native workspace can confer local authority.
            native_workspace = (
                not remote_bridge and not native_dispatch and share_scope is None
                and "webrtc_remote_actor" not in request.scope
                and "gateway_remote_actor" not in request.scope
                and (desktop_authenticated or local_workspace
                     or ((browser_origin_allowed(request)
                          or (request.method in {"GET", "HEAD"} and not request.headers.get("origin")))
                         and (local_gateway_fallback_allowed(request) or remote_access)))
            )
            with context, host_context, native_workspace_context(native_workspace):
                try:
                    response = await dispatch_workspace()
                except Exception:
                    if remote_bridge:
                        await record_remote_request_failure(actor, 500, "handler_failure")
                    raise
                if remote_bridge and response.status_code >= 400:
                    await record_remote_request_failure(actor, response.status_code, "handler_rejected")

        policy = CONTENT_SECURITY_POLICY
        if request.method in ('GET', 'HEAD') and is_voice_worker(
                request.url.path, response.status_code, response.headers.get('content-type', '')):
            policy = policy.replace("script-src 'self' 'unsafe-inline'", "script-src 'self' 'wasm-unsafe-eval'")
        response.headers.setdefault("Content-Security-Policy", policy)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        # React Router also accepts a trailing slash on these exact routes.
        # Do not grant capture to arbitrary SPA fallbacks or project documents.
        document_path = request.url.path.removesuffix('/') or '/'
        capture_document = (request.method in ('GET', 'HEAD')
                            and response.status_code == 200
                            and document_path in _MEDIA_CAPTURE_DOCUMENTS)
        response.headers.setdefault(
            "Permissions-Policy",
            "camera="
            + ("(self)" if capture_document else "()")
            + ", microphone="
            + ("(self)" if capture_document else "()")
            + ", geolocation=(), payment=(), usb=()",
        )

        # 取消 iframe 嵌入限制：任何响应都不带 X-Frame-Options，CSP 允许任意祖先 frame。
        del response.headers["X-Frame-Options"]

        return response
