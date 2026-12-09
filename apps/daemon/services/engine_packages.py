"""Persistent install location for optional Python engines."""

import ast
from functools import lru_cache
import importlib.abc
import importlib.machinery
import importlib.metadata
import os
import sys
from pathlib import Path

from engines.core.packages import dynamic_managed_engine_modules


@lru_cache(maxsize=1)
def _declared_engine_import_modules() -> frozenset[str]:
    """Collect ``RuntimePackage(..., import_modules=...)`` without importing engine modules."""
    engines_root = Path(__file__).resolve().parents[1] / "engines"
    modules: set[str] = set()
    if not engines_root.is_dir():
        return frozenset()
    for path in engines_root.rglob("*.py"):
        if path.relative_to(engines_root).parts[:1] == ("core",):
            continue
        try:
            source = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if "import_modules" not in source:
            continue
        try:
            tree = ast.parse(source, filename=str(path))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            func_name = (
                func.id
                if isinstance(func, ast.Name)
                else (func.attr if isinstance(func, ast.Attribute) else None)
            )
            if func_name != "RuntimePackage":
                continue
            for kw in node.keywords:
                if kw.arg != "import_modules":
                    continue
                try:
                    value = ast.literal_eval(kw.value)
                except (ValueError, SyntaxError):
                    continue
                if isinstance(value, (tuple, list, set, frozenset)):
                    for item in value:
                        if isinstance(item, str) and item.strip():
                            modules.add(item.strip())
    return frozenset(modules)


def managed_engine_modules() -> frozenset[str]:
    """Return every top-level Python module owned by an installable engine package."""
    return _declared_engine_import_modules() | dynamic_managed_engine_modules()


class _ManagedEnginePackageFinder(importlib.abc.MetaPathFinder):
    _workstep_engine_finder = True

    def __init__(self, package_dir: Path):
        self.package_dir = package_dir

    def find_spec(self, fullname, path=None, target=None):
        if path is not None or fullname.partition(".")[0] not in managed_engine_modules():
            return None
        return importlib.machinery.PathFinder.find_spec(
            fullname, [str(self.package_dir)], target
        )


def managed_package_version(name: str) -> str:
    configured = os.environ.get("WORKSTEP_ENGINE_PACKAGE_DIR", "").strip()
    normalized = name.lower().replace("-", "_").replace(".", "_")
    if configured:
        package_dir = Path(configured).expanduser()
        for distribution in importlib.metadata.distributions(path=[str(package_dir)]):
            candidate = str(distribution.metadata.get("Name") or "")
            if candidate.lower().replace("-", "_").replace(".", "_") == normalized:
                return distribution.version
    return importlib.metadata.version(name)


def prepare_engine_package_dir() -> Path:
    configured = os.environ.get("WORKSTEP_ENGINE_PACKAGE_DIR", "").strip()
    config_dir = Path(os.environ.get("WORKSTEP_CONFIG_DIR") or Path.home() / ".workstep")
    package_dir = Path(configured).expanduser() if configured else config_dir / "runtime" / "python-packages"
    package_dir = package_dir.resolve()
    package_dir.mkdir(parents=True, exist_ok=True)
    os.environ["WORKSTEP_ENGINE_PACKAGE_DIR"] = str(package_dir)
    if str(package_dir) in sys.path:
        sys.path.remove(str(package_dir))
    # Optional engines must not replace dependencies locked by the daemon
    # environment (for example logfire's OpenTelemetry packages).
    sys.path.append(str(package_dir))
    _declared_engine_import_modules()
    sys.meta_path[:] = [
        finder for finder in sys.meta_path
        if not getattr(finder, "_workstep_engine_finder", False)
    ]
    sys.meta_path.insert(0, _ManagedEnginePackageFinder(package_dir))
    return package_dir
