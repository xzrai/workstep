"""Architecture guardrails for ``apps/daemon/engines/`` package layout."""

from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path

from engines.core.acp_base import AcpEngineBase
from engines.core.registry import list_all_engines

DAEMON_ROOT = Path(__file__).resolve().parents[1]
ENGINES_DIR = DAEMON_ROOT / "engines"
SERVICES_DIR = DAEMON_ROOT / "services"

EXPECTED_BUILTIN_ENGINE_IDS = frozenset({
    "antigravity",
    "claude",
    "claude_agent_sdk",
    "codebuddy",
    "codex",
    "codex_sdk",
    "cursor",
    "deepseek_harness",
    "grok_build",
    "hermes",
    "openclaw",
    "opencode",
    "pydantic_ai",
    "qoder_sdk",
    "tau",
})


def _top_level_engine_entries() -> list[Path]:
    entries: list[Path] = []
    for entry in sorted(ENGINES_DIR.iterdir()):
        if entry.name.startswith(".") or entry.name in {"__init__.py", "__pycache__", "core"}:
            continue
        if entry.is_dir() or entry.suffix == ".py":
            entries.append(entry)
    return entries


def test_engines_root_has_no_private_modules_or_directories():
    """``engines/`` root must not contain underscore-prefixed helper files or packages."""
    private_entries = [
        entry.name
        for entry in _top_level_engine_entries()
        if entry.name.startswith("_")
    ]
    assert private_entries == [], f"Unexpected private entries under engines/: {private_entries}"


def test_every_top_level_engine_entry_registers_at_least_one_engine():
    """Every top-level module or package under ``engines/`` must own >= 1 AcpEngineBase."""
    entries = _top_level_engine_entries()
    assert entries, "No engine modules found under engines/"

    discovered = {
        engine_id: cls
        for engine_id, cls in list_all_engines().items()
        if not getattr(cls, "_metadata", {}).get("custom")
    }

    missing: list[str] = []
    for entry in entries:
        top_name = entry.stem if entry.is_file() else entry.name
        prefix = f"engines.{top_name}"
        owned = [
            engine_id
            for engine_id, cls in discovered.items()
            if (cls.__module__ == prefix or cls.__module__.startswith(f"{prefix}."))
            and issubclass(cls, AcpEngineBase)
        ]
        if not owned:
            missing.append(entry.name)

    assert missing == [], f"Top-level entries under engines/ without a registered engine: {missing}"


def test_services_contains_no_single_engine_runtime_modules():
    """Engine-specific runtime modules belong inside ``engines/<engine>/``, not ``services/``."""
    engine_prefixes = {
        *(entry.stem if entry.is_file() else entry.name for entry in _top_level_engine_entries()),
        *EXPECTED_BUILTIN_ENGINE_IDS,
    }
    offenders = [
        path.name
        for path in sorted(SERVICES_DIR.glob("*_runtime.py"))
        if path.stem.removesuffix("_runtime") in engine_prefixes
    ]
    assert offenders == [], f"Engine-specific runtime modules found in services/: {offenders}"


def test_engine_package_config_imports_are_lightweight_and_side_effect_free():
    """Importing ``engines.<pkg>.config`` must not load registry or adapter classes."""
    config_packages = sorted(
        entry.name
        for entry in _top_level_engine_entries()
        if entry.is_dir() and (entry / "config.py").is_file()
    )
    assert config_packages, "Expected engine packages with config.py"

    for pkg_name in config_packages:
        pkg = importlib.import_module(f"engines.{pkg_name}")
        adapter_submodules = list(getattr(pkg, "ENGINE_MODULES", ("engine",)))
        forbidden = [
            "engines.core.registry",
            *(f"engines.{pkg_name}.{sub}" for sub in adapter_submodules),
        ]
        script = (
            "import sys; "
            f"import engines.{pkg_name}.config; "
            f"loaded = [m for m in {forbidden!r} if m in sys.modules]; "
            "assert not loaded, f'Unexpected heavy modules loaded: {loaded}'"
        )
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=DAEMON_ROOT,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, f"engines.{pkg_name}.config failed isolation check: {result.stderr}"


def test_all_builtin_engines_are_discovered():
    """All 15 built-in engines remain auto-discovered by ``list_all_engines()``."""
    builtin = {
        engine_id: cls
        for engine_id, cls in list_all_engines().items()
        if not getattr(cls, "_metadata", {}).get("custom")
    }
    assert set(builtin) == EXPECTED_BUILTIN_ENGINE_IDS
    assert len(builtin) == 15


def test_coordinator_fallback_order_starts_with_declared_priorities():
    """Coordinator fallback order is derived from ``COORDINATOR_PRIORITY``."""
    from engines.core.registry import COORDINATOR_FALLBACK_ORDER

    assert COORDINATOR_FALLBACK_ORDER[:5] == [
        "hermes",
        "pydantic_ai",
        "claude_agent_sdk",
        "codex_sdk",
        "qoder_sdk",
    ]


def test_external_modules_contain_no_hardcoded_engine_ids_or_engine_imports():
    """Shared infrastructure must rely on engine declarations, never hardcoded engine IDs."""
    import ast

    guarded_files = (
        DAEMON_ROOT / "engines" / "core" / "registry.py",
        DAEMON_ROOT / "engines" / "core" / "acp_base.py",
        DAEMON_ROOT / "engines" / "core" / "custom_worker.py",
        DAEMON_ROOT / "services" / "engine_runtime.py",
        DAEMON_ROOT / "services" / "engine_packages.py",
        DAEMON_ROOT / "services" / "shutdown.py",
        DAEMON_ROOT / "main.py",
        DAEMON_ROOT / "api" / "skills.py",
        DAEMON_ROOT / "services" / "usage_accounting.py",
        DAEMON_ROOT / "services" / "channels" / "card_status.py",
    )
    forbidden_literals = EXPECTED_BUILTIN_ENGINE_IDS | {
        "antigravity-cli",
        "claude_agent_sdk",
        "codex_cli_bin",
        "deepseek_harness_runtime",
        "openai_codex",
        "qoder_agent_sdk",
        "tau_agent",
        "tau_ai",
        "tau_coding",
    }
    engine_package_names = {
        entry.stem if entry.is_file() else entry.name
        for entry in _top_level_engine_entries()
    }

    offenders: list[str] = []
    for path in guarded_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(DAEMON_ROOT)
        # Skip docstrings (Expr(Constant(str))) by only inspecting non-docstring nodes
        docstrings: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                if (
                    node.body
                    and isinstance(node.body[0], ast.Expr)
                    and isinstance(node.body[0].value, ast.Constant)
                    and isinstance(node.body[0].value.value, str)
                ):
                    docstrings.add(id(node.body[0].value))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                parts = node.module.split(".")
                if len(parts) >= 2 and parts[0] == "engines" and parts[1] in engine_package_names:
                    offenders.append(f"{rel}:{node.lineno}: forbidden import from {node.module}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    parts = alias.name.split(".")
                    if len(parts) >= 2 and parts[0] == "engines" and parts[1] in engine_package_names:
                        offenders.append(f"{rel}:{node.lineno}: forbidden import {alias.name}")
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
                and node.value in forbidden_literals
            ):
                offenders.append(f"{rel}:{node.lineno}: hardcoded engine literal {node.value!r}")

    assert offenders == [], "Hardcoded engine references found:\n" + "\n".join(offenders)


def test_virtual_engine_declarative_contract_end_to_end(monkeypatch):
    """A new engine declared solely on its class works across registry, scope, shutdown, usage, skills & cards."""
    import asyncio
    import json

    import api.skills as skills_api
    import engines.core.registry as registry
    from engines.core.base import EngineSkillPolicy
    from engines.core.packages import RuntimePackage
    from engines.core.schema import EngineConfigField, EngineConfigOption
    from services.channels.card_status import execution_header
    from services.engine_packages import managed_engine_modules
    from services.project_scope import workspace_engine_catalog
    from services.usage_accounting import parse_usage

    shutdown_called: list[str] = []

    class VirtualDeckEngine(AcpEngineBase):
        ENGINE_ID = "virtual_deck"
        ENGINE_MODE = "sdk"
        IS_BUILT_IN = True
        COORDINATOR_PRIORITY = 5
        DISPLAY_ORDER = 99
        ENGINE_ICON = "virtual_icon"
        ENGINE_COLOR = "#123456"
        CARD_DISPLAY_NAME = "VirtualDeck"
        USAGE_CACHE_INPUT_INCLUDED = False
        SUPPORTS_GOAL_MODE = True
        RETRY_FRESH_SESSION_ON_ERROR = True
        SKILL_POLICY = EngineSkillPolicy.PROJECT_REGISTRY
        RUNTIME_PACKAGE = RuntimePackage(
            "virtual-deck-sdk",
            "pypi",
            import_modules=("virtual_deck_pkg",),
        )

        @staticmethod
        def is_installed() -> bool:
            return True

        @staticmethod
        def get_version() -> str | None:
            return "1.0.0"

        @staticmethod
        def resolve_binary() -> str | None:
            return "/should/be/hidden/for/builtin"

        @classmethod
        def config_schema(cls) -> list[EngineConfigField]:
            return [
                EngineConfigField(
                    key="permission_mode",
                    category="mode",
                    label="审批策略",
                    label_key="approval",
                    show_native_value=True,
                    settings_hidden_values=("plan",),
                    chat_menu_hidden_values=("plan",),
                    chat_menu_include_default=False,
                    type="select",
                    options=(
                        EngineConfigOption("manual", "手动", label_key="standard", native_label="manual / default"),
                        EngineConfigOption("plan", "计划", label_key="plan"),
                        EngineConfigOption("auto", "自动", label_key="autoReview"),
                    ),
                    default="manual",
                ),
                EngineConfigField(
                    key="hidden_mode",
                    category="mode",
                    label="仅设置可见",
                    label_key="sandbox",
                    chat_menu_visible=False,
                    type="select",
                    options=(EngineConfigOption("safe", "安全", label_key="readOnly"),),
                    default="safe",
                ),
            ]

        def get_config_values(self) -> dict:
            return {"permission_mode": "manual", "hidden_mode": "safe"}

        @classmethod
        async def shutdown_runtime(cls) -> None:
            shutdown_called.append(cls.ENGINE_ID)

    # 1. RuntimePackage.import_modules auto-registers into managed_engine_modules
    assert "virtual_deck_pkg" in managed_engine_modules()

    # 2. permission_config_options honours chat_menu_visible / hidden_values / include_default & metadata
    perm_options = VirtualDeckEngine().permission_config_options()
    assert len(perm_options) == 1
    perm_field = perm_options[0]
    assert perm_field["id"] == "permission_mode"
    assert perm_field["label_key"] == "approval"
    assert perm_field["show_native_value"] is True
    assert perm_field["chat_menu_hidden_values"] == ["plan"]
    assert [opt["value"] for opt in perm_field["options"]] == ["manual", "auto"]
    assert perm_field["options"][0]["label_key"] == "standard"
    assert perm_field["options"][0]["native_label"] == "manual / default"

    # Inject virtual engine into registry state safely via monkeypatch
    patched_engines = {**registry._ALL_ENGINES, "virtual_deck": VirtualDeckEngine}
    monkeypatch.setattr(registry, "_ALL_ENGINES", patched_engines)
    monkeypatch.setattr(registry, "_SCAN_CACHE", None)

    # 3. Coordinator fallback priority ordering
    assert registry._coordinator_fallback_order(patched_engines)[0] == "virtual_deck"

    # 4. get_available_engines & workspace_engine_catalog propagate metadata
    available = {item["id"]: item for item in registry.get_available_engines()}
    entry = available["virtual_deck"]
    assert entry["mode"] == "sdk"
    assert entry["built_in"] is True
    assert entry["binary_path"] is None
    assert entry["icon"] == "virtual_icon"
    assert entry["color"] == "#123456"
    assert entry["display_order"] == 99
    assert entry["usage_cache_input_included"] is False
    assert entry["supports_goal_mode"] is True

    scoped = workspace_engine_catalog([entry])[0]
    assert scoped["icon"] == "virtual_icon"
    assert scoped["color"] == "#123456"
    assert scoped["display_order"] == 99
    assert scoped["usage_cache_input_included"] is False
    assert scoped["supports_goal_mode"] is True

    # 5. engine_shutdown_steps automatically discovers and invokes shutdown_runtime
    steps = dict(registry.engine_shutdown_steps())
    assert "engine:virtual_deck" in steps
    asyncio.run(steps["engine:virtual_deck"]())
    assert shutdown_called == ["virtual_deck"]

    # 6. usage_accounting, card_status, and skills API honour engine declarations
    parsed = parse_usage(json.dumps({"input_tokens": 10, "output_tokens": 5}), engine="virtual_deck")
    assert parsed is not None
    assert parsed["cache_input_included"] is False
    assert execution_header({"engine": "virtual_deck", "model": "v1"}) == "VirtualDeck * v1"
    assert "virtual_deck" in skills_api._compatible_engines()
