"""WorkStep Daemon — FastAPI entry point."""

import asyncio
import logging
import os
import sys

# Source uvicorn launches opt into framework logging before app imports.
# Startup/import failures are diagnostic output too. Embedded
# desktop and CLI/preflight imports retain their host's output transport.
if os.environ.get("WORKSTEP_LOG_DIR") and "main:app" in sys.argv and os.environ.get("WORKSTEP_DESKTOP_RUNTIME") != "1":
    from services.runtime_logging import install_runtime_logging
    install_runtime_logging(os.environ["WORKSTEP_LOG_DIR"])

from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from settings import settings
from services.engine_packages import prepare_engine_package_dir
from services.gateway_client import GatewayClientService
from services.gateway_client.browser_login import GatewayBrowserLogin
from services.webrtc_p2p import WebRtcClientService
from api.gateway_platform import router as gateway_platform_router
from api.gateway_task_shares import router as gateway_task_shares_router
from api.managed import router as managed_router
from api.platform_share import router as platform_share_router
from api.request_timing import RequestTimingMiddleware
from api.webrtc_p2p import router as webrtc_p2p_router

prepare_engine_package_dir()

os.environ.setdefault("WORKSTEP_DAEMON_DIR", str(Path(__file__).resolve().parent))
os.environ.setdefault("WORKSTEP_CLI_PYTHON", sys.executable)
os.environ.setdefault(
    "WORKSTEP_DAEMON_URL",
    f"http://127.0.0.1:{settings.port}",
)
from streaming.bus import EventBus
from api.project import router as project_router
from api.task import router as task_router
from api.task_workflow import router as task_workflow_router
from api.task_archive import router as task_archive_router
from api.task_reviews import router as task_reviews_router
from api.action import task_router as action_task_router, run_router as action_run_router, project_router as action_project_router, session_router as action_session_router
from api.history import router as history_router
from api.fs import router as fs_router
from api.fs import uploads_router
from api.speech import router as speech_router
from api.speech_output import router as speech_output_router
from api.decision_models import router as decision_models_router
from api.search import router as search_router
from api.templates import ensure_global_templates
from api.templates import router as templates_router
from api.role_center import router as role_center_router
from services.role_center import role_center
from services.skins import skin_manager
from api.engine import router as engine_router
from api.model_orchestration import router as model_orchestration_router
from api.provider import router as provider_router
from api.workflow import router as workflow_router
from api.workflow_debug import router as workflow_debug_router
from api.prototype import router as prototype_router
from agent_assistants.prototype import PrototypeModule
from api.workflow_gen import router as workflow_gen_router
from api.task_draft import router as task_draft_router
from api.task_dispatch import router as task_dispatch_router
from api.schedule import router as schedule_router
from api.chat_session import router as chat_session_router
from api.roundtable import router as roundtable_router
from api.chat_roles import router as chat_roles_router
from api.statistics import router as statistics_router
from api.share import router as share_router
from api.digital_person import router as digital_person_router
from api.memory import router as memory_router
from api.assistant import router as assistant_router
from api.system_settings import router as system_settings_router
from api.workflow_hooks import router as workflow_hooks_router, public_router as hook_ingress_router
from api import notification_hooks
from api.git import router as git_router
from services.git import git_service
from api.skills import router as skills_router
from api.connectors import router as connectors_router
from api.project_settings import router as project_settings_router
from api.pending_message_inserts import router as pending_message_inserts_router
from api.project_audit import router as project_audit_router
from api.channel_bots import router as channel_bots_router, task_group_router
from api.completion_notifications import router as completion_notifications_router
from services.completion_push import CompletionPushService
import api.remote_project as remote_project_api
from api.remote_project import router as remote_project_router
from services.project import project_manager
from services.task import TaskService
from services.intervention import intervention_manager
from services.workflow_runtime import WorkflowRuntime
from services.config import config_store
from services.startup_progress import startup_stage
from api.desktop_security import DesktopSecurityMiddleware
from agent_assistants.coordinator import CoordinatorModule
from agent_assistants.workflow_gen import WorkflowGenModule
from agent_assistants.task_draft import TaskDraftModule
from services.schedule import ScheduleModule
from services.observability import configure_observability, instrument_fastapi
from workstep_gateway_protocol.hooks import install_hook_log_filter
from agent_assistants.chat_session import ChatSessionModule
from agent_assistants.roundtable import RoundtableModule
from agent_assistants.channel_chat import ChannelChatModule
from services.channels.bots import BotManager
from services.channels.responder import ChatSessionResponder
from streaming.ws import (
    WsSubscription,
    _handle_client_message,
    matches_subscription,
    parse_subscription,
    register_websocket_routes,
)
from services.remote_project import ActorSnapshot, RemoteAccessService, RemoteProjectClientManager, RemoteProjectRegistry, get_current_actor
from api.remote_access_guard import BrowserActorMiddleware
from api.remote_access_guard import RemoteAccessGuardMiddleware
from api.remote_project_proxy import RemoteProjectProxyMiddleware

logger = logging.getLogger(__name__)
configure_observability()
install_hook_log_filter()

# Global event bus
event_bus = EventBus()
completion_push = CompletionPushService(event_bus)
notification_hooks.service.bus = event_bus


def _local_actor() -> ActorSnapshot:
    request_actor = get_current_actor()
    device = config_store.get_device_identity()
    if request_actor is not None and request_actor.source == 'managed':
        return replace(request_actor, device_name=device['device_name'])
    gateway_actor = gateway_client.current_actor if gateway_client.managed_config else None
    if gateway_actor is not None:
        return ActorSnapshot(
            actor_id=gateway_actor.user_id,
            user_name=gateway_actor.display_name or gateway_actor.username,
            device_id=device['device_id'],
            device_name=device['device_name'],
            source='managed',
            username=gateway_actor.username,
        )
    user_name = config_store.get_user_name()
    if not user_name:
        raise ValueError("Please enter the user name in System Settings first")
    return ActorSnapshot(
        actor_id=device["device_id"],
        user_name=user_name,
        device_id=device["device_id"],
        device_name=device["device_name"],
        source="local",
    )


remote_access_service: RemoteAccessService = remote_project_api.remote_access_service
remote_project_registry: RemoteProjectRegistry = remote_project_api.remote_project_registry
remote_project_client = RemoteProjectClientManager(
    registry=remote_project_registry,
    actor_provider=_local_actor,
    event_sink=event_bus.publish,
)
remote_project_api.client_manager = remote_project_client

# Task service — initialized in lifespan
task_service: TaskService | None = None
workflow_runtime: WorkflowRuntime | None = None
coordinator_module: CoordinatorModule | None = None
prototype_module: PrototypeModule | None = None
workflow_gen_module: WorkflowGenModule | None = None
task_draft_module: TaskDraftModule | None = None
schedule_module: ScheduleModule | None = None
chat_session_module: ChatSessionModule | None = None
roundtable_module: RoundtableModule | None = None
channel_chat_module: ChannelChatModule | None = None
channel_bot_manager: BotManager | None = None
digital_person_runtime = None
gateway_client = GatewayClientService()
gateway_client.event_sink = event_bus.publish
webrtc_client = WebRtcClientService()
webrtc_client.event_sink = event_bus.publish


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Make saved Git credentials available before starting engine workers."""
    from services.git.engine_credentials import install_engine_credentials

    restore_git_environment = install_engine_credentials(git_service.credential_file)
    from services.config import CONFIG_DIR
    from services.process_recovery import ProcessOwnership
    process_ownership = ProcessOwnership(CONFIG_DIR)
    try:
        async with startup_stage("遗留工作进程回收"):
            try:
                await process_ownership.start()
            except Exception as exc:
                logger.warning("Worker recovery unavailable (%s); continuing startup", type(exc).__name__)
        async with _application_lifespan(app):
            yield
    finally:
        try:
            try:
                await process_ownership.close()
            except Exception as exc:
                logger.warning("Worker recovery shutdown failed (%s)", type(exc).__name__)
        finally:
            restore_git_environment()


@asynccontextmanager
async def _application_lifespan(app: FastAPI):
    """Startup/shutdown lifecycle."""
    global prototype_module
    global roundtable_module
    global task_service, workflow_runtime, coordinator_module, workflow_gen_module, task_draft_module, schedule_module, chat_session_module, channel_chat_module, channel_bot_manager, digital_person_runtime
    from services.resource_limits import configure_file_limit
    configure_file_limit()
    logger.info("WorkStep Daemon starting on %s:%d", settings.host, settings.port)
    async with startup_stage("配置迁移"):
        await completion_push.start()
        await asyncio.to_thread(config_store.migrate_legacy_config)
    async with startup_stage("默认资源"):
        await asyncio.to_thread(ensure_global_templates)
        await skin_manager.ensure_defaults()
        await asyncio.to_thread(role_center.ensure_defaults)
    async with startup_stage("项目恢复"):
        await asyncio.to_thread(project_manager._load_saved_projects)
    from services.customization_workspace import ensure_default_workspace
    async with startup_stage("默认工作区"):
        await ensure_default_workspace(project_manager)
    async with startup_stage("通知服务"):
        await notification_hooks.service.start()
    # Load concurrency limits into the in-memory gate (global defaults +
    # every project's persisted override) before any workflow starts.
    from services.concurrency import concurrency_gate
    from services.project_settings import sync_all_project_configs

    async with startup_stage("项目配置"):
        concurrency_gate.configure(
            **await asyncio.to_thread(config_store.get_concurrency_config)
        )
        await sync_all_project_configs(project_manager)
    task_service = TaskService(event_bus)
    workflow_runtime = WorkflowRuntime(
        event_bus, project_manager, remote_client=remote_project_client,
    )
    gateway_client.workflow_runtime = workflow_runtime
    async with startup_stage("流程恢复"):
        recovered = await workflow_runtime.recover_running_workflows()
    if recovered:
        logger.info(
            "Recovered %d interrupted workflow run(s) from the last completed step",
            recovered,
        )
    async with startup_stage("排队任务恢复"):
        requeued = await workflow_runtime.requeue_queued_tasks()
    if requeued:
        logger.info("Re-queued %d task(s) waiting for a concurrency slot", requeued)
    coordinator_module = CoordinatorModule(
        event_bus,
        project_manager,
        workflow_runtime,
    )
    async with startup_stage("协调助手恢复"):
        recovered_coordinator = await coordinator_module.start()
    if recovered_coordinator:
        logger.info(
            "Recovered %d interrupted coordinator state item(s)",
            recovered_coordinator,
        )
    prototype_module = PrototypeModule(event_bus, project_manager)
    workflow_gen_module = WorkflowGenModule(event_bus, project_manager)
    task_draft_module = TaskDraftModule(event_bus, project_manager)
    schedule_module = ScheduleModule(
        project_manager,
        task_service,
        workflow_runtime,
        task_agent=task_draft_module,
        coordinator=coordinator_module,
    )
    chat_session_module = ChatSessionModule(event_bus, project_manager)
    roundtable_module = RoundtableModule(event_bus, project_manager)
    await roundtable_module.start()
    channel_chat_module = ChannelChatModule(event_bus, project_manager)
    channel_bot_manager = BotManager(
        config_store, project_manager, event_bus, coordinator_module,
        ChatSessionResponder(event_bus, project_manager, channel_chat_module),
        workflow_runtime=workflow_runtime,
    )
    from services.digital_person_runtime import DigitalPersonRuntime
    digital_person_runtime = DigitalPersonRuntime(
        project_manager, chat_session_module, channel_bot_manager, event_bus, channel_chats=channel_chat_module,
    )
    channel_bot_manager.set_digital_person(digital_person_runtime)
    await digital_person_runtime.start()
    schedule_module._notification_sender = channel_bot_manager
    schedule_module._chat_sessions = chat_session_module
    schedule_module._channel_sessions = channel_chat_module
    async with startup_stage("渠道机器人"):
        await channel_bot_manager.start()
    async with startup_stage("聊天恢复"):
        recovered_chats = await asyncio.to_thread(
            chat_session_module.recover_interrupted_messages
        )
    if recovered_chats:
        logger.info(
            "Recovered %d interrupted chat message(s) from event journals",
            recovered_chats,
        )
    await chat_session_module.resume_interrupted_chats()
    async with startup_stage("定时调度"):
        await schedule_module.start()
    async with startup_stage("网关初始化"):
        await gateway_client.start()
    async with startup_stage("WebRTC 直连"):
        await webrtc_client.start()
    from services.project_audit_retention import ProjectAuditRetention
    audit_retention = ProjectAuditRetention(project_manager)
    audit_retention.start()
    from services.runtime_logging import DiagnosticLogRetention
    from services.action_runtime import action_runtime
    diagnostic_retention = DiagnosticLogRetention(project_manager, action_runtime)
    from services.local_cli import LocalCliRuntime
    local_cli_runtime = LocalCliRuntime(os.environ['WORKSTEP_DAEMON_URL'])
    async with startup_stage("本机 CLI"):
        await asyncio.to_thread(local_cli_runtime.publish)
    app.state.local_cli_runtime = local_cli_runtime
    from services.system_statistics import system_statistics
    async with startup_stage("系统统计"):
        await system_statistics.start()
    from services.task_auto_retry import TaskAutoRetry
    task_auto_retry = TaskAutoRetry(project_manager, workflow_runtime, config_store)
    task_auto_retry.start()
    from services.quota_collector import QuotaCollector
    quota_collector = QuotaCollector()
    quota_collector.start()
    try:
        diagnostic_retention.start()
        yield
    finally:
        from services.speech import service as speech_service
        from services.speech_output import service as speech_output_service
        from services.wake_audio import wake_audio
        from services.decision_models import service as decision_model_service
        from services.engine_runtime import runtime_manager
        from services.custom_engines import custom_engine_manager
        from services.action_runtime import action_runtime
        from engines.core.registry import engine_shutdown_steps
        from engines.core.session_pool import close_session_pools
        from services.engine_login import login_manager
        from services.shutdown import run_shutdown

        from services.digital_browser_panel import browser_panel

        app.state.local_cli_runtime = None
        logger.info("WorkStep Daemon shutting down")
        steps = [
            ("task_auto_retry", task_auto_retry.close),
            ("quota_collector", quota_collector.close),
            ("system_statistics", system_statistics.close),
            ("local_cli", lambda: asyncio.to_thread(local_cli_runtime.close)),
            ("browser_panel", browser_panel.close),
            ("completion_push", completion_push.shutdown),
            ("notification_hooks", notification_hooks.service.shutdown),
            ("audit_retention", audit_retention.close),
            ("diagnostic_retention", diagnostic_retention.close),
            ("gateway", gateway_client.close),
            ("webrtc_p2p", webrtc_client.close),
            ("git", git_service.close),
            ("engine_runtime", runtime_manager.shutdown),
            ("engine_login", login_manager.shutdown),
            ("custom_engines", custom_engine_manager.shutdown),
        ]
        for name, module in (
            ("prototype", prototype_module), ("workflow_gen", workflow_gen_module),
            ("task_draft", task_draft_module), ("schedule", schedule_module),
            ("digital_person", digital_person_runtime), ("channel_bots", channel_bot_manager),
            ("roundtable", roundtable_module),
            ("channel_chat", channel_chat_module), ("chat_session", chat_session_module),
        ):
            if module is not None:
                steps.append((name, module.shutdown))
        steps.extend([
            ("action_runtime", action_runtime.shutdown),
            ("remote_projects", remote_project_client.close),
            ("coordinator", coordinator_module.shutdown),
            ("workflow", workflow_runtime.shutdown),
        ])
        shutdown_task_service = getattr(task_service, "shutdown", None)
        if callable(shutdown_task_service):
            steps.append(("task_service", shutdown_task_service))
        steps.extend([
            ("speech", speech_service.close),
            ("wake_audio", wake_audio.close),
            ("speech_output", speech_output_service.close),
            ("decision_models", decision_model_service.close),
            ("engine_session_clients", close_session_pools),
            *engine_shutdown_steps(),
            ("event_bus", event_bus.close),
            ("project_databases", lambda: asyncio.to_thread(project_manager.close_all)),
        ])
        await run_shutdown(steps)


app = FastAPI(title="WorkStep Daemon", lifespan=lifespan, favicon_url="/static/favicon.svg")
app.state.completion_push = completion_push
app.state.gateway_client = gateway_client
app.state.webrtc_client = webrtc_client
app.state.webrtc_scope_token = webrtc_client.scope_token
app.state.remote_access_service = remote_access_service
app.state.gateway_browser_login = GatewayBrowserLogin(gateway_client)
app.include_router(gateway_platform_router)
app.include_router(gateway_task_shares_router)
app.include_router(webrtc_p2p_router)
app.include_router(completion_notifications_router)
gateway_client.asgi_app = app
webrtc_client.asgi_app = app
app.include_router(managed_router)
app.include_router(platform_share_router)
instrument_fastapi(app)
app.mount("/static", StaticFiles(directory="static"), name="static")
app.add_middleware(
    RemoteProjectProxyMiddleware,
    registry=remote_project_registry,
    client_manager=remote_project_client,
)
# Authorize before the remote proxy can return a response without entering routes.
app.add_middleware(DesktopSecurityMiddleware)
app.add_middleware(
    RemoteAccessGuardMiddleware,
    access_service=remote_access_service,
)
app.add_middleware(BrowserActorMiddleware)
from api.decision_proxy import DecisionProxyMiddleware
from services.decision_models import service as decision_model_service
decision_model_service.remote_access = remote_access_service
app.add_middleware(DecisionProxyMiddleware, service=decision_model_service)
from api.static_asset_compression import StaticAssetCompressionMiddleware
app.add_middleware(StaticAssetCompressionMiddleware)
app.add_middleware(RequestTimingMiddleware)

# Register routers
app.include_router(project_router)
app.include_router(task_router)
app.include_router(task_workflow_router)
app.include_router(task_archive_router)
app.include_router(task_reviews_router)
app.include_router(action_task_router)
app.include_router(action_run_router)
app.include_router(action_project_router)
app.include_router(action_session_router)
app.include_router(history_router)
app.include_router(fs_router)
app.include_router(uploads_router)
app.include_router(speech_router)
app.include_router(speech_output_router)
app.include_router(decision_models_router)
app.include_router(search_router)
app.include_router(templates_router)
app.include_router(role_center_router)
app.include_router(engine_router)
from api.skins import router as skins_router
from api.languages import router as languages_router
from api.appearance import router as appearance_router
app.include_router(skins_router)
app.include_router(languages_router)
app.include_router(appearance_router)
app.include_router(provider_router)
app.include_router(model_orchestration_router)
app.include_router(workflow_router)
app.include_router(workflow_debug_router)
app.include_router(prototype_router)
app.include_router(workflow_gen_router)
app.include_router(task_draft_router)
app.include_router(task_dispatch_router)
app.include_router(schedule_router)
app.include_router(chat_session_router)
app.include_router(roundtable_router)
app.include_router(chat_roles_router)
app.include_router(pending_message_inserts_router)
app.include_router(project_audit_router)
app.include_router(channel_bots_router)
app.include_router(task_group_router)
app.include_router(statistics_router)
app.include_router(share_router)
app.include_router(assistant_router)
app.include_router(digital_person_router)
app.include_router(memory_router)
app.include_router(project_settings_router)
app.include_router(system_settings_router)
app.include_router(workflow_hooks_router)
app.include_router(notification_hooks.router)
app.include_router(hook_ingress_router)
app.include_router(git_router)
app.include_router(skills_router)
app.include_router(connectors_router)
app.include_router(remote_project_router)


# --- REST API ---


@app.get("/api/health")
async def health():
    """Health check endpoint."""
    return {"status": "ok", "version": settings.version}


# --- WebSocket routes (see streaming.ws) ---
register_websocket_routes(app)


# --- Static file serving (production) ---

web_dist = Path(settings.web_dist)
landing_dist = Path(settings.landing_dist)  # 官网构建，托管在 "/landing"


def _resolve_static(root: Path, rel: str) -> Path | None:
    """Resolve a relative path inside ``root``; None when unsafe or missing.

    Dist 构建会更换哈希文件名，因此按请求实时检查文件系统，避免启动时
    的静态文件快照过期导致 /landing 等页面资源回退成 index.html。
    """
    if not rel or rel.startswith(("/", "\\", "..")):
        return None
    base = root.resolve()
    candidate = (root / rel).resolve()
    try:
        candidate.relative_to(base)
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


if web_dist.exists() or landing_dist.exists():
    from starlette.responses import FileResponse as _FileResponse

    from fastapi.responses import JSONResponse as _JSONResponse

    _web_dist_index = web_dist / "index.html" if web_dist.exists() else None
    _landing_dist_index = landing_dist / "index.html" if landing_dist.exists() else None

    @app.get("/{fullpath:path}", include_in_schema=False)
    async def _spa_fallback(fullpath: str):
        if fullpath == "api" or fullpath.startswith("api/"):
            return _JSONResponse({"detail": "Not found"}, status_code=404)
        # "/landing" 指向官网（apps/landing）构建；home "/" 仍是 Web 应用。
        if fullpath == "landing" or fullpath.startswith("landing/"):
            rel = fullpath[len("landing/") :] if fullpath.startswith("landing/") else ""
            if _landing_dist_index is not None:
                if rel:
                    candidate = await asyncio.to_thread(
                        _resolve_static, landing_dist, rel
                    )
                    if candidate is not None:
                        return _FileResponse(
                            candidate,
                            headers={"Cache-Control": "no-store"} if candidate.suffix == ".html" else None,
                        )
                return _FileResponse(_landing_dist_index, headers={"Cache-Control": "no-store"})
            return _JSONResponse({"detail": "Not found"}, status_code=404)
        # Web 应用接管 home。
        if fullpath:
            candidate = await asyncio.to_thread(_resolve_static, web_dist, fullpath)
            if candidate is not None:
                return _FileResponse(
                    candidate,
                    headers={"Cache-Control": "no-store"} if candidate.suffix == ".html" else None,
                )
        if fullpath == "assets" or fullpath.startswith("assets/"):
            return _JSONResponse({"detail": "Not found"}, status_code=404,
                                 headers={"Cache-Control": "no-store"})
        if _web_dist_index is not None:
            return _FileResponse(_web_dist_index, headers={"Cache-Control": "no-store"})
        return _JSONResponse({"detail": "Not found"}, status_code=404)
