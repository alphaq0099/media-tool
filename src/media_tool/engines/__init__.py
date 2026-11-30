"""Engine discovery, loading and the built-in adapters.

`registry` is UI-free and safe to import from tests or the CLI. Concrete engines
live in `builtin/` and are loaded lazily by `loader`.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from .loader import EngineLoadError, EngineLoader, load_engine
from .registry import (
    API_VERSION,
    EngineRecord,
    EngineRegistry,
    ManifestError,
    ManifestProblem,
    SettingSpec,
    load_manifest,
    manifest_paths,
    parse_manifest,
)


def builtin_root() -> Path:
    """Directory that holds the seven built-in engine folders."""
    return Path(__file__).resolve().parent / "builtin"


def default_roots() -> tuple[Path, ...]:
    """Discovery order: built-ins, executable-adjacent, then per-user."""
    roots = [builtin_root(), Path(sys.executable).resolve().parent / "engines"]
    appdata = os.environ.get("APPDATA")
    if appdata:
        roots.append(Path(appdata) / "MediaTool" / "engines")
    return tuple(roots)


def default_registry(disabled: tuple[str, ...] | list[str] = (),
                     roots: tuple[str, ...] | list[str] = ()) -> EngineRegistry:
    extra = tuple(Path(root) for root in roots)
    return EngineRegistry(default_roots() + extra, disabled=disabled)


def samples_root() -> Path:
    """The opt-in folder with the example script engines."""
    return Path(__file__).resolve().parent / "samples"


__all__ = [
    "API_VERSION",
    "EngineLoadError",
    "EngineLoader",
    "EngineRecord",
    "EngineRegistry",
    "ManifestError",
    "ManifestProblem",
    "SettingSpec",
    "builtin_root",
    "default_registry",
    "default_roots",
    "load_engine",
    "load_manifest",
    "manifest_paths",
    "parse_manifest",
    "samples_root",
]
