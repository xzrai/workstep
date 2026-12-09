"""Package metadata declared by each installable engine adapter."""
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable


@dataclass(frozen=True)
class RuntimePackage:
    name: str
    kind: Literal["pypi", "npm", "native"]
    minimum: str = "0"
    default_version: str | None = None
    import_modules: tuple[str, ...] = ()


@runtime_checkable
class NativeRuntimeHandler(Protocol):
    """Contract implemented by native (non-PyPI/non-npm) engine runtime installers."""

    cache_key: str

    def installed_version(self) -> str | None: ...

    async def latest_release(self, *, transport: Any = None) -> dict[str, Any]: ...

    def validate_release(self, entry: dict[str, Any]) -> dict[str, Any]: ...

    def install_archive(self, archive: Path, version: str) -> None: ...


_DYNAMIC_IMPORT_MODULES: set[str] = set()


def register_managed_engine_modules(modules: Iterable[str]) -> None:
    """Register top-level Python module names owned by an engine's managed runtime."""
    for module in modules:
        name = str(module or "").strip()
        if name:
            _DYNAMIC_IMPORT_MODULES.add(name)


def dynamic_managed_engine_modules() -> frozenset[str]:
    """Return top-level Python module names registered dynamically by loaded engines."""
    return frozenset(_DYNAMIC_IMPORT_MODULES)
