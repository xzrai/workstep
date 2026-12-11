"""Antigravity ACP engine package."""

from importlib import import_module

ENGINE_MODULES = ("engine",)

_EXPORTS = {
    "AntigravityEngine": "engines.antigravity.engine",
}

__all__ = list(_EXPORTS)


def __getattr__(name: str):
    target = _EXPORTS.get(name)
    if target is not None:
        return getattr(import_module(target), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
