"""PydanticAIEngine — built-in Python agent powered by Pydantic AI.

Package layout:

- ``engine.py`` — the PydanticAIEngine adapter (spawn / config / events).
- ``config.py`` — engine-owned configuration helpers (side-effect free).
Coding, filesystem, and skills capabilities come from ``pydantic_ai_harness``.
"""

from importlib import import_module

ENGINE_MODULES = ("engine",)

_EXPORTS = {
    "PydanticAIEngine": "engines.pydantic_ai.engine",
    "FileSystem": "pydantic_ai_harness",
    "Skills": "pydantic_ai_harness",
}

__all__ = list(_EXPORTS)


def __getattr__(name: str):
    target = _EXPORTS.get(name)
    if target is not None:
        return getattr(import_module(target), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
