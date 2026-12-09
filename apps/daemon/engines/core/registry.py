"""Engine registry — auto-discovers engine modules under ``engines/``.

新增引擎：在 ``engines/`` 下新增一个模块（单文件或包），模块内定义
``BaseLLMEngine`` 子类并声明 ``ENGINE_ID``，即可自动注册，无需改动本文件。
"""

import importlib
import importlib.util
import logging
import pkgutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from engines.core.provider_accounts import available_auth_methods

import engines as _engines_pkg
from engines.core.base import BaseLLMEngine
from engines.core.acp_base import AcpEngineBase
from services.config import config_store

logger = logging.getLogger(__name__)


# 选择列表的显示开关独立于注册；关闭的引擎仍可执行历史配置。

def _collect_engine_classes(module, found: dict[str, type[AcpEngineBase]]) -> int:
    """Collect ``BaseLLMEngine`` subclasses declaring ``ENGINE_ID`` from *module*."""
    before = len(found)
    for obj in vars(module).values():
        if (
            isinstance(obj, type)
            and issubclass(obj, BaseLLMEngine)
            and obj not in (BaseLLMEngine, AcpEngineBase)
            and getattr(obj, "ENGINE_ID", None)
        ):
            found.setdefault(obj.ENGINE_ID, obj)
    return len(found) - before


def _discover_engine_classes() -> dict[str, type[AcpEngineBase]]:
    """扫描 ``engines/`` 一级模块，收集声明了 ``ENGINE_ID`` 的引擎类。"""
    found: dict[str, type[AcpEngineBase]] = {}
    module_infos = sorted(
        (
            module_info
            for module_info in pkgutil.iter_modules(_engines_pkg.__path__)
            if not module_info.name.startswith("_") and module_info.name != "core"
        ),
        key=lambda item: item.name,
    )
    for module_info in module_infos:
        name = module_info.name
        try:
            module = importlib.import_module(f"engines.{name}")
        except Exception:
            logger.exception("Failed to import engine module engines.%s", name)
            continue

        if module_info.ispkg:
            declared_submodules = getattr(module, "ENGINE_MODULES", None)
            if declared_submodules:
                for submod in declared_submodules:
                    try:
                        sub = importlib.import_module(f"engines.{name}.{submod}")
                    except Exception:
                        logger.exception(
                            "Failed to import engine submodule engines.%s.%s",
                            name,
                            submod,
                        )
                        continue
                    _collect_engine_classes(sub, found)
            else:
                added = _collect_engine_classes(module, found)
                if added == 0 and importlib.util.find_spec(f"engines.{name}.engine") is not None:
                    try:
                        sub = importlib.import_module(f"engines.{name}.engine")
                    except Exception:
                        logger.exception(
                            "Failed to import engine submodule engines.%s.engine",
                            name,
                        )
                        continue
                    _collect_engine_classes(sub, found)
        else:
            _collect_engine_classes(module, found)
    if __import__("os").environ.get("WORKSTEP_CUSTOM_WORKER") != "1":
        from engines.core.custom_proxy import discover_custom_engines
        for engine_id, cls in discover_custom_engines().items():
            if engine_id in found:
                logger.warning("自定义引擎 ID 与内置引擎冲突，已跳过：%s", engine_id)
            else:
                found[engine_id] = cls
    return found


# All engine classes indexed by ENGINE_ID (auto-discovered from engines/)
_ALL_ENGINES: dict[str, type[AcpEngineBase]] = _discover_engine_classes()


def _coordinator_fallback_order(
    engines: dict[str, type[AcpEngineBase]],
) -> list[str]:
    """Order engines by declared ``COORDINATOR_PRIORITY`` then engine ID."""
    return [
        engine_id
        for engine_id, _cls in sorted(
            engines.items(),
            key=lambda item: (item[1].COORDINATOR_PRIORITY, item[0]),
        )
    ]


# 协调 Agent 默认引擎未配置/不可用时，按各引擎声明的 COORDINATOR_PRIORITY 回退；
# 新引擎自动按优先级排序进入，无需修改本文件。
COORDINATOR_FALLBACK_ORDER = _coordinator_fallback_order(_ALL_ENGINES)

# Public registry: backend name → resolved engine class
ENGINE_REGISTRY: dict[str, type[AcpEngineBase]] = {}
_REGISTRY_LOCK = threading.RLock()


def _apply_binary_overrides():
    for engine_id, cls in _ALL_ENGINES.items():
        cls.set_binary_override(
            config_store.get_engine_binary_path(engine_id) or None
        )


def _resolve_registry():
    """Build the public registry from every installed engine."""
    for engine_id, cls in _ALL_ENGINES.items():
        if cls.is_installed():
            ENGINE_REGISTRY[engine_id] = cls


# Resolve on import
_apply_binary_overrides()
_resolve_registry()


def refresh_registry(*, invalidate_scan: bool = True):
    """Re-scan available engines and rebuild the registry.

    Manual refresh discovers newly registered custom packages as well.
    ``invalidate_scan=False`` only rebuilds availability without discovery or
    dropping the cached engine list (used by read-only model lookups).
    """
    with _REGISTRY_LOCK:
        if invalidate_scan:
            discovered = _discover_engine_classes()
            _ALL_ENGINES.clear()
            _ALL_ENGINES.update(discovered)
            COORDINATOR_FALLBACK_ORDER[:] = _coordinator_fallback_order(_ALL_ENGINES)
        ENGINE_REGISTRY.clear()
        _apply_binary_overrides()
        _resolve_registry()
        if invalidate_scan:
            _invalidated_scan_generation()


_VERSION_CACHE: dict[str, tuple[float, str | None]] = {}
_VERSION_TTL = 300.0

_SCAN_CACHE: list[dict] | None = None
_SCAN_GENERATION = 0


def _engine_version(cls: type[AcpEngineBase]) -> str | None:
    """Version probe with a short TTL so repeated scans skip subprocesses.

    Version checks for CLI engines run ``binary --version``, which is slow;
    a 300s cache keeps the engine list fast without permanently staling.
    """
    key = cls.__name__
    now = time.monotonic()
    cached = _VERSION_CACHE.get(key)
    if cached is not None and now - cached[0] < _VERSION_TTL:
        return cached[1]
    try:
        version = cls.get_version()
    except Exception:
        version = None
    _VERSION_CACHE[key] = (now, version)
    return version


def _invalidated_scan_generation() -> int:
    """Bump the scan cache generation (called by refresh_registry)."""
    global _SCAN_GENERATION, _SCAN_CACHE
    _SCAN_GENERATION += 1
    _SCAN_CACHE = None
    return _SCAN_GENERATION


def _resolve_engine_mode(cls: type[AcpEngineBase], instance: AcpEngineBase) -> str:
    metadata = getattr(cls, "_metadata", {})
    if metadata.get("custom"):
        return metadata.get("mode", "cli")
    if cls.ENGINE_MODE:
        return cls.ENGINE_MODE
    if issubclass(cls, AcpEngineBase) and instance._is_acp_native:
        return "acp"
    return "cli"


def get_available_engines() -> list[dict]:
    """Return all backends with their resolved engine info.

    The result is cached in memory; only ``refresh_registry()`` (manual
    re-scan, binary path / config changes) invalidates it. Version probes
    that launch subprocesses run concurrently on the first scan.
    """
    global _SCAN_CACHE
    if _SCAN_CACHE is not None:
        return list(_SCAN_CACHE)

    backends = list(_ALL_ENGINES.items())
    resolved_map: dict[str, type[AcpEngineBase] | None] = {}
    targets: dict[str, type[AcpEngineBase] | None] = {}
    for backend, cls in backends:
        resolved = cls if cls.is_installed() else None
        resolved_map[backend] = resolved
        targets[backend] = cls

    # Run subprocess-based version probes in parallel; cached results skip
    # the subprocess entirely.
    versions: dict[str, str | None] = {}
    version_backends = [
        backend for backend, cls in resolved_map.items() if cls is not None
    ]
    if version_backends:
        with ThreadPoolExecutor(max_workers=min(8, len(version_backends))) as pool:
            future_map = {
                pool.submit(_engine_version, resolved_map[backend]): backend
                for backend in version_backends
            }
            for future in as_completed(future_map):
                versions[future_map[future]] = future.result()

    result: list[dict] = []
    scan_complete = True
    for backend, _candidates in backends:
        resolved = resolved_map[backend]
        target = targets[backend]
        configured_path = config_store.get_engine_binary_path(backend)
        try:
            instance = target() if target else None
        except Exception:
            logger.warning("Could not initialize adapter for engine catalog: %s", backend)
            instance = None
            scan_complete = False
        if resolved and instance is not None:
            mode = _resolve_engine_mode(resolved, instance)
            caps = instance.capabilities
            provider_auth = available_auth_methods(resolved)
            result.append({
                "id": backend,
                "enabled": config_store.is_engine_enabled(backend),
                "installed": True,
                "configured": instance.is_configured(),
                "verified": config_store.is_engine_verified(backend),
                "built_in": bool(resolved.IS_BUILT_IN),
                "icon": resolved.ENGINE_ICON,
                "color": resolved.ENGINE_COLOR,
                "display_order": resolved.DISPLAY_ORDER,
                "usage_cache_input_included": bool(resolved.USAGE_CACHE_INPUT_INCLUDED),
                "supports_goal_mode": caps.supports_goal_mode,
                "version": versions.get(backend),
                "mode": mode,
                "config": _engine_config_payload(instance),
                "supports_provider": bool(resolved.supported_provider_protocols() or provider_auth),
                "provider_auth_kinds": [method.kind for method in provider_auth],
                "provider_protocols": sorted(resolved.supported_provider_protocols()),
                "runtime_manageable": resolved.RUNTIME_PACKAGE is not None,
                "installable": resolved.install_command() is not None,
                "install_command": resolved.install_command(),
                "updatable": resolved.update_command() is not None,
                "update_command": resolved.update_command(),
                "requires_third_party_terms_acceptance": resolved.requires_third_party_terms_acceptance(),
                "third_party_terms_url": resolved.third_party_terms_url(),
                "supports_resume": instance.supports_resume,
                "supports_session_fork": instance.supports_session_fork,
                "supports_coordinator": caps.supports_coordinator,
                "supports_tool_disable": caps.supports_tool_disable,
                "supports_native_schema": caps.supports_native_schema,
                "supports_live_step_message": caps.supports_live_step_message,
                "supports_sessions": caps.supports_sessions,
                "supports_tool_approval": caps.supports_tool_approval,
                "permission_modes": list(instance.permission_modes()),
                "permission_config_options": instance.permission_config_options(),
                "supports_service_tier": instance.supports_service_tier,
                "supports_quota": instance.supports_quota,
                "supports_login": instance.SUPPORTS_LOGIN,
                "supports_quota_login": instance.SUPPORTS_QUOTA_LOGIN,
                "supports_workstep_tools": caps.supports_workstep_tools,
                "supports_mcp": caps.supports_mcp,
                "skill_policy": instance.skill_policy.value,
                "supports_controlled_skills": instance.supports_controlled_skills,
                "binary_path": (
                    None
                    if resolved.IS_BUILT_IN
                    else resolved.resolve_binary()
                ),
                "configured_path": configured_path or None,
            })
        else:
            result.append({
                "id": backend,
                "enabled": config_store.is_engine_enabled(backend),
                "installed": resolved is not None,
                "configured": False,
                "verified": False,
                "built_in": bool(target and target.IS_BUILT_IN),
                "icon": target.ENGINE_ICON if target else None,
                "color": target.ENGINE_COLOR if target else None,
                "display_order": target.DISPLAY_ORDER if target else None,
                "usage_cache_input_included": (
                    bool(target.USAGE_CACHE_INPUT_INCLUDED) if target else True
                ),
                "supports_goal_mode": bool(target and target.SUPPORTS_GOAL_MODE),
                "version": None,
                "mode": None,
                "permission_modes": list(target.permission_modes()) if target else [],
                "permission_config_options": instance.permission_config_options() if instance is not None else [],
                "supports_service_tier": bool(instance and instance.supports_service_tier),
                "supports_quota": instance.supports_quota if instance is not None else bool(target and target.SUPPORTS_QUOTA),
                "supports_login": bool(target and target.SUPPORTS_LOGIN),
                "supports_quota_login": bool(target and target.SUPPORTS_QUOTA_LOGIN),
                "config": _engine_config_payload(instance) if instance is not None else None,
                "supports_provider": bool(
                    target and target.supported_provider_protocols()
                ),
                "provider_protocols": (
                    sorted(target.supported_provider_protocols()) if target else []
                ),
                "runtime_manageable": bool(target) and target.RUNTIME_PACKAGE is not None,
                "installable": bool(target) and target.install_command() is not None,
                "install_command": target.install_command() if target else None,
                "updatable": bool(target) and target.update_command() is not None,
                "update_command": target.update_command() if target else None,
                "requires_third_party_terms_acceptance": bool(
                    target and target.requires_third_party_terms_acceptance()
                ),
                "third_party_terms_url": target.third_party_terms_url() if target else None,
                "supports_resume": False,
                "supports_session_fork": False,
                "supports_coordinator": False,
                "supports_tool_disable": False,
                "supports_native_schema": False,
                "supports_live_step_message": False,
                "supports_sessions": False,
                "supports_tool_approval": False,
                "supports_workstep_tools": False,
                "supports_mcp": False,
                "skill_policy": instance.skill_policy.value if instance is not None else "unsupported",
                "supports_controlled_skills": bool(instance and instance.supports_controlled_skills),
                "binary_path": (
                    None
                    if not target or target.IS_BUILT_IN
                    else target.resolve_binary()
                ),
                "configured_path": configured_path or None,
            })
    for entry in result:
        cls = _ALL_ENGINES[entry["id"]]
        metadata = getattr(cls, "_metadata", {})
        if metadata.get("custom"):
            entry.update(custom=True, name=metadata.get("name", entry["id"]),
                         description=metadata.get("description", ""),
                         mode=metadata.get("mode", "cli"),
                         disabled=entry["id"] in config_store.get("disabled_custom_engines", []))
    if scan_complete:
        _SCAN_CACHE = result
    return list(result)


def _engine_config_payload(instance: AcpEngineBase) -> dict | None:
    """Embed the engine's config schema and masked values into the engine list.

    Lets the settings page render every engine's config form from the single
    ``/api/engine/list`` response instead of fetching one config per engine.
    """
    cls = type(instance)
    schema = cls.full_config_schema()
    if not schema:
        return None
    return {
        "fields": [field.to_dict() for field in schema],
        "step_fields": [
            field.to_dict() for field in cls.full_step_config_schema()
        ],
        "values": instance.get_full_config_values(),
        "secrets": instance.get_config_secrets(),
    }

def create_engine(backend: str) -> AcpEngineBase | None:
    """Create an engine instance by backend name.

    上层只依赖 ``AcpEngineBase``（ACP 协议接口）；自定义函数经基类继承获得。
    Missing registered engines are probed again; async callers must run this
    synchronous lookup in a worker, just like engine construction.
    """
    with _REGISTRY_LOCK:
        cls = ENGINE_REGISTRY.get(backend)
        if not cls:
            # Startup probes can miss an engine whose runtime becomes available
            # later. Recheck only the requested engine before rejecting a saved
            # session; keep unknown/disabled engines unavailable.
            cls = _ALL_ENGINES.get(backend)
            if cls is None or not cls.is_installed():
                return None
            ENGINE_REGISTRY[backend] = cls
            _invalidated_scan_generation()
        return cls()


def list_all_engines() -> dict[str, type[AcpEngineBase]]:
    """Return all engine classes (including uninstalled ones)."""
    return dict(_ALL_ENGINES)


def get_engine_class(engine_id: str) -> type[AcpEngineBase] | None:
    """Return a registered engine class by ID without instantiating it."""
    return _ALL_ENGINES.get(engine_id)


def engine_shutdown_steps() -> list[tuple[str, object]]:
    """Collect per-engine shutdown hooks for engines that override ``shutdown_runtime``."""
    steps: list[tuple[str, object]] = []
    for engine_id, cls in list_all_engines().items():
        if cls.shutdown_runtime.__func__ is BaseLLMEngine.shutdown_runtime.__func__:
            continue
        steps.append((f"engine:{engine_id}", cls.shutdown_runtime))
    return steps


async def shutdown_all_engines() -> None:
    """Run every registered engine's ``shutdown_runtime`` hook with timeout isolation."""
    from services.shutdown import run_shutdown

    await run_shutdown(engine_shutdown_steps())
