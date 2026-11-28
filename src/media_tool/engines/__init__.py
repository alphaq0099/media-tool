"""Engine discovery and adapters.

`registry` is UI-free and safe to import from tests or the CLI. Concrete engines
live in `builtin/` and are loaded lazily.
"""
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

__all__ = [
    "API_VERSION",
    "EngineRecord",
    "EngineRegistry",
    "ManifestError",
    "ManifestProblem",
    "SettingSpec",
    "load_manifest",
    "manifest_paths",
    "parse_manifest",
]
