"""User adapter process. Never imported by the daemon for discovery."""
import asyncio
from contextlib import aclosing, suppress
from dataclasses import asdict, is_dataclass
import importlib.util
import inspect
import json
import os
from pathlib import Path
import sys

from pydantic import BaseModel

# Executed as a script so the bundled daemon sources are always importable.
DAEMON_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(DAEMON_ROOT))
os.environ["WORKSTEP_CUSTOM_WORKER"] = "1"
PROTOCOL_OUTPUT = sys.stdout
sys.stdout = sys.stderr

from engines.core.acp_base import AcpEngineBase, ACP_EVENTS
from engines.core.events import InternalEvent
from engines.core.custom_package import load_manifest, package_root, EXTENSION_EVENTS, declared_events
from engines.core.schema import EngineImage
from engines.core.permissions import EnginePermissionPolicy
from engines.core.login import EngineLoginSession
from engines.core.provider_accounts import ProviderAuth, auth_method, auth_methods
from services.config import config_store

ALLOWED_METHODS = frozenset({
    "spawn", "spawn_coordinator", "stop", "inject_response", "approve_tool", "approve_tool_option",
    "respond_interaction", "create_session", "load_session", "list_sessions", "resume_session",
    "fork_session", "close_session", "cancel_session", "set_config_option", "set_session_mode",
    "reset_options", "send_live_stage_message", "send_live_step_message", "list_models",
    "get_quota", "inspect_capabilities", "set_permission_mode", "test_connection", "install", "configure_mcp_servers",
})
EXTRA_PROPERTIES = ("supports_message_history", "supports_interactive", "supports_resume",
                    "supports_sessions", "supports_tool_approval", "supports_live_stage_message",
                    "supports_process_reuse", "supports_manual_compaction", "supports_quota",
                    "supports_service_tier", "supports_host_session_ids")


def plain(value):
    if isinstance(value, BaseModel):
        return plain(value.model_dump(mode='json', exclude_none=True))
    if is_dataclass(value):
        return plain(asdict(value))
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list, set, frozenset)):
        return [plain(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    return value


def load_adapter(root, manifest):
    deps = Path(os.environ.get("WORKSTEP_CUSTOM_DEPENDENCIES", str(root / "dependencies")))
    # WorkStep's own modules win; user dependencies are isolated to this process.
    sys.path.insert(1, str(root))
    sys.path.insert(1, str(deps / "python"))
    sys.path.insert(1, str(deps))
    spec = importlib.util.spec_from_file_location("workstep_user_adapter", root / manifest["entry"])
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    cls = getattr(module, manifest["class_name"], None)
    if not isinstance(cls, type) or not issubclass(cls, AcpEngineBase) or cls.ENGINE_ID != manifest["id"]:
        raise ValueError("The adapter must inherit AcpEngineBase, and ENGINE_ID must match the manifest")
    cls.set_binary_override(config_store.get_engine_binary_path(manifest["id"]) or None)
    engine = cls()
    if not isinstance(getattr(engine, "_pending_approvals", None), dict):
        raise ValueError("The constructor must call super().__init__()")
    return engine


def describe(engine, manifest):
    if not isinstance(engine.PERMISSION_POLICY, EnginePermissionPolicy):
        raise ValueError("PERMISSION_POLICY must be EnginePermissionPolicy")
    policy = EnginePermissionPolicy(**asdict(engine.PERMISSION_POLICY))
    schema = [field.to_dict() for field in engine.config_schema()]
    keys = [field["key"] for field in schema]
    if len(keys) != len(set(keys)) or any(not key for key in keys):
        raise ValueError("Configuration field key cannot be empty or duplicate")
    if any((field["sensitive"] or field["type"] == "password") and field["default"] for field in schema):
        raise ValueError("Sensitive configurations cannot contain default values")
    supported_types = {"text", "password", "select", "textarea", "json", "number", "checkbox", "model_map"}
    if any(field["type"] not in supported_types for field in schema):
        raise ValueError("Configured field type is not supported")
    events = set(engine.acp_events)
    if not events or not events <= set(ACP_EVENTS):
        raise ValueError("acp_events must declare a valid event set")
    if not engine._is_acp_native and events == set(ACP_EVENTS):
        raise ValueError("Non-ACP native engines cannot claim to support all events")
    for name in ALLOWED_METHODS:
        if not callable(getattr(engine, name, None)):
            # Legacy live-stage name is optional; step live-message is canonical.
            if name != "send_live_stage_message":
                raise ValueError(f"Missing API: {name}")
    signature = inspect.signature(engine.spawn)
    for key in ("prompt", "cwd", "model", "session_id", "images", "config_overrides"):
        if key not in signature.parameters and not any(p.kind == p.VAR_KEYWORD for p in signature.parameters.values()):
            raise ValueError(f"spawn missing argument: {key}")
    extensions = set(getattr(engine, "workstep_events", ()))
    if not extensions <= EXTENSION_EVENTS:
        raise ValueError("Invalid WorkStep extension event declaration")
    for field in engine.config_schema():
        if field.category != "mode":
            continue
        if field.sensitive or field.type not in {"select", "checkbox"}:
            raise ValueError("Permission fields must be non-sensitive select/checkbox")
        if field.type == "select" and (not field.options or len({item.value for item in field.options}) != len(field.options)):
            raise ValueError("Permission field options must be non-empty and unique")
    caps = asdict(engine.capabilities)
    if bool(caps.get('supports_mcp')) != bool(engine.supports_mcp):
        raise ValueError('Inconsistency between supports_mcp capability and attribute declaration')
    if caps.get('supports_mcp'):
        from engines.core.base import BaseLLMEngine
        if type(engine).configure_mcp_servers is BaseLLMEngine.configure_mcp_servers:
            raise ValueError('Declare that MCP support must implement configure_mcp_servers')
        method = engine.configure_mcp_servers
        if not inspect.iscoroutinefunction(method):
            raise ValueError('configure_mcp_servers must be an async method')
        try:
            inspect.signature(method).bind(servers=[], config_overrides={})
        except TypeError as exc:
            raise ValueError('configure_mcp_servers must receive servers and config_overrides') from exc
    if caps.get("supports_tool_approval") and "interaction_request" not in events:
        raise ValueError("Approval capability must declare interaction_request")
    if engine.supports_process_reuse and not engine.supports_resume:
        raise ValueError("Process reuse must support native session recovery")
    if engine.supports_quota:
        from engines.core.base import BaseLLMEngine
        if type(engine).get_quota is BaseLLMEngine.get_quota or not inspect.iscoroutinefunction(engine.get_quota):
            raise ValueError('Quota support requires an async get_quota implementation')
        inspect.signature(engine.get_quota).bind(cwd='')
    methods = list(auth_methods(engine))
    keys = set()
    for method in methods:
        if (not isinstance(method, ProviderAuth) or not method.kind.startswith(manifest["id"] + "-")
                or method.kind in keys or len(method.kind) > 64 or not method.label.strip()
                or method.credential not in {"key", "login"}):
            raise ValueError("Invalid provider authentication declaration; use a unique engine-prefixed kind")
        keys.add(method.kind)
        inspect.signature(engine.list_models).bind(cwd="", provider={})
        if method.credential == "login":
            inspect.signature(engine.create_login_session).bind({})
        if method.quota:
            if not inspect.iscoroutinefunction(getattr(engine, "get_provider_quota", None)):
                raise ValueError("Provider quota requires async get_provider_quota")
            inspect.signature(engine.get_provider_quota).bind(cwd="", provider={})
    return {
        "provider_auth": [asdict(method) for method in methods],
        "id": manifest["id"], "name": manifest["name"], "description": manifest.get("description", ""),
        "mode": manifest["mode"], "custom": True, "installed": bool(engine.is_installed()),
        "configured": bool(engine.is_configured()), "version": engine.get_version(),
        "binary_path": engine.resolve_binary(), "capabilities": caps,
        "properties": {key: bool(getattr(engine, key, False)) for key in EXTRA_PROPERTIES},
        "workstep_events": sorted(extensions),
        "acp_events": sorted(events), "provider_protocols": sorted(engine.supported_provider_protocols()),
        "provider_required": engine.provider_required(), "system_prompt_mode": engine.SYSTEM_PROMPT_MODE,
        "config": {"fields": schema}, "installable": True,
        "skill_policy": engine.skill_policy.value,
        "permission_policy": asdict(policy),
        "permission_modes": list(engine.permission_modes()),
        "permission_config_options": engine.permission_config_options(),
        "supports_controlled_skills": engine.supports_controlled_skills,
    }


class Worker:
    def __init__(self, root, manifest):
        self.root, self.manifest = root, manifest
        self.engine = None
        self.output_lock = asyncio.Lock()
        self.init_lock = asyncio.Lock()
        self.turns = {}
        self.live_queue = None
        self.provider_login = None
        self.provider_login_started = False

    async def send(self, value):
        line = json.dumps(plain(value), ensure_ascii=False, allow_nan=False) + "\n"
        async with self.output_lock:
            def write():
                PROTOCOL_OUTPUT.write(line)
                PROTOCOL_OUTPUT.flush()
            await asyncio.to_thread(write)

    async def _provider_operation(self, method, kwargs):
        provider = kwargs["provider"]
        auth = auth_method(self.engine, provider)
        if auth is None:
            raise ValueError("Unsupported provider authentication")
        if method == "get_provider_quota":
            if not auth.quota:
                raise ValueError("Unsupported provider quota")
            return await self.engine.get_provider_quota(cwd=kwargs["cwd"], provider=provider)
        if auth.credential != "login":
            raise ValueError("Unsupported provider login")
        action = kwargs["action"]
        if self.provider_login is None:
            self.provider_login = await asyncio.to_thread(self.engine.create_login_session, provider)
            if not isinstance(self.provider_login, EngineLoginSession):
                raise ValueError("Provider login must return EngineLoginSession")
        session = self.provider_login
        if action == "start":
            await session.start()
            self.provider_login_started = True
        elif action == "submit":
            await session.submit(kwargs["code"])
        elif action == "cancel":
            await session.cancel()
        elif action != "status":
            raise ValueError("Unknown provider login action")
        state = session.snapshot()
        if not self.provider_login_started:
            state["phase"] = "idle"
        authenticated = await asyncio.to_thread(session.is_authenticated) if not self.provider_login_started or not session.state.active else None
        return {**state, "authenticated": authenticated, "login_method": session.LOGIN_METHOD}

    async def request(self, request):
        key = request["id"]
        try:
            # One engine instance per worker, maintained across session methods.
            async with self.init_lock:
                if self.engine is None:
                    config_store._cache = request.get("config", {})
                    self.engine = await asyncio.to_thread(load_adapter, self.root, self.manifest)
                elif request.get("config") is not None and request.get("method") not in {"live_queue", "stop"}:
                    config_store._cache = request["config"]
            method = request["method"]
            if method == "describe":
                result = await asyncio.to_thread(describe, self.engine, self.manifest)
            elif method == "validate":
                from engines.core.custom_validation import validate_adapter
                result = await validate_adapter(self.engine, self.root, self.manifest)
            elif method == "prepare_live_queue":
                self.live_queue = asyncio.Queue()
                result = True
            elif method == "live_queue":
                if self.live_queue is None:
                    raise ValueError("No active message queues")
                await self.live_queue.put(request.get("kwargs", {}).get("item"))
                result = True
            elif method in {"provider_login", "get_provider_quota"}:
                result = await self._provider_operation(method, request["kwargs"])
            elif method in ALLOWED_METHODS:
                kwargs = dict(request.get("kwargs") or {})
                args = request.get("args") or []
                if kwargs.get("images") is not None:
                    kwargs["images"] = [EngineImage(**item) for item in kwargs["images"]]
                if kwargs.pop("_live_queue", False):
                    if self.live_queue is None:
                        self.live_queue = asyncio.Queue()
                    kwargs["live_message_queue"] = self.live_queue
                function = getattr(self.engine, method)
                inspect.signature(function).bind(*args, **kwargs)
                if inspect.isasyncgenfunction(function):
                    async with aclosing(function(*args, **kwargs)) as stream:
                        async for event in stream:
                            if not isinstance(event, InternalEvent):
                                raise ValueError("The engine must return InternalEvent")
                            if event.type not in declared_events(self.engine):
                                raise ValueError(f"Undeclared event occurred: {event.type}")
                            await self.send({"id": key, "event": event.to_dict()})
                    result = None
                elif inspect.iscoroutinefunction(function):
                    result = await function(*args, **kwargs)
                else:
                    result = await asyncio.to_thread(function, *args, **kwargs)
                if method == "stop":
                    for turn_key, task in list(self.turns.items()):
                        if turn_key != key and not task.done():
                            task.cancel()
            else:
                raise ValueError("Unsupported worker process method")
            await self.send({"id": key, "result": plain(result)})
        except asyncio.CancelledError:
            await self.send({"id": key, "error": "Operation stopped"})
        except Exception as exc:
            # Diagnostics stay in the worker; parent uses a redacted error.
            await self.send({"id": key, "error": f"{type(exc).__name__}: {exc}"})
        finally:
            self.turns.pop(key, None)

    async def run(self):
        try:
            while True:
                line = await asyncio.to_thread(sys.stdin.readline, 8 * 1024 * 1024)
                if not line:
                    break
                request = json.loads(line)
                if request.get("protocol") != 1 or not isinstance(request.get("id"), str):
                    raise ValueError("Invalid work process protocol")
                task = asyncio.create_task(self.request(request))
                self.turns[request["id"]] = task
        finally:
            turns = list(self.turns.values())
            for task in turns:
                task.cancel()
            await asyncio.gather(*turns, return_exceptions=True)
            if self.engine is not None:
                with suppress(Exception):
                    await asyncio.wait_for(self.engine.stop(), 2)
                with suppress(Exception):
                    await asyncio.wait_for(type(self.engine).shutdown_runtime(), 2)
            from engines.core.session_pool import close_session_pools
            await close_session_pools()


if __name__ == "__main__":
    root = package_root(sys.argv[1])
    os.environ["WORKSTEP_CUSTOM_ENGINE_DIR"] = str(root)
    manifest = load_manifest(root)
    asyncio.run(Worker(root, manifest).run())
