"""Manifest-driven engine discovery.

The registry only reads manifests and resolves entry paths. It imports no Qt and
does not import engine code, so it is safe to use from tests and from the CLI.
Loading an engine object is a separate, lazy step.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable, Mapping

from ..core.contracts import EngineKind

API_VERSION = 1
MANIFEST_FILE = "manifest.json"
SIDECAR_SUFFIX = ".engine.json"

RUNTIMES = frozenset({"native", "script"})
SETTING_TYPES = frozenset({"text", "password", "number", "boolean", "folder", "file", "choice"})
STATUS_READY = "ready"
STATUS_DISABLED = "disabled"
STATUS_BROKEN = "broken"

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


class ManifestError(ValueError):
    """A manifest is missing a required field or uses an unsupported value."""

    def __init__(self, message: str, path: Path | None = None):
        super().__init__(message)
        self.path = path


@dataclass(frozen=True)
class SettingSpec:
    type: str
    required: bool = False
    default: Any = None
    minimum: float | None = None
    maximum: float | None = None
    secret: bool = False
    help: str = ""
    options: tuple[str, ...] = ()


@dataclass(frozen=True)
class EngineRecord:
    id: str
    name: str
    version: str
    kind: EngineKind
    runtime: str
    entry: str
    root: Path
    manifest_path: Path
    accepts: tuple[str, ...] = ()
    produces: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()
    settings: Mapping[str, SettingSpec] = field(default_factory=dict)
    status: str = STATUS_READY
    diagnostic: str = ""
    fingerprint: str = ""

    @property
    def usable(self) -> bool:
        return self.status == STATUS_READY

    @property
    def entry_path(self) -> Path | None:
        """Resolved entry file, for script engines. None for importable modules."""
        if self.runtime != "script":
            return None
        path = Path(self.entry)
        resolved = (path if path.is_absolute() else self.root / path).resolve()
        try:
            resolved.relative_to(self.root.resolve())
        except ValueError:
            return None
        return resolved


@dataclass(frozen=True)
class ManifestProblem:
    path: Path
    message: str
    engine_id: str = ""


def _require(data: Mapping[str, Any], key: str, path: Path) -> Any:
    if key not in data:
        raise ManifestError(f"missing required field '{key}'", path)
    return data[key]


def _string(data: Mapping[str, Any], key: str, path: Path, *, default: str | None = None) -> str:
    value = data.get(key, default)
    if not isinstance(value, str) or not value.strip():
        raise ManifestError(f"'{key}' must be a non-empty string", path)
    return value.strip()


def _string_list(data: Mapping[str, Any], key: str, path: Path) -> tuple[str, ...]:
    value = data.get(key, [])
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ManifestError(f"'{key}' must be a list of non-empty strings", path)
    return tuple(item.strip() for item in value)


def _parse_settings(data: Mapping[str, Any], path: Path) -> dict[str, SettingSpec]:
    raw = data.get("settings", {})
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ManifestError("'settings' must be an object", path)

    specs: dict[str, SettingSpec] = {}
    for key, item in raw.items():
        if not isinstance(key, str) or not key:
            raise ManifestError("setting names must be non-empty strings", path)
        if not isinstance(item, dict):
            raise ManifestError(f"setting '{key}' must be an object", path)
        kind = item.get("type")
        if kind not in SETTING_TYPES:
            raise ManifestError(f"setting '{key}' has unsupported type {kind!r}", path)
        required = item.get("required", False)
        secret = item.get("secret", False)
        if not isinstance(required, bool) or not isinstance(secret, bool):
            raise ManifestError(f"setting '{key}' required/secret must be booleans", path)
        minimum = item.get("min")
        maximum = item.get("max")
        if minimum is not None and not isinstance(minimum, (int, float)):
            raise ManifestError(f"setting '{key}' min must be a number", path)
        if maximum is not None and not isinstance(maximum, (int, float)):
            raise ManifestError(f"setting '{key}' max must be a number", path)
        options = item.get("options", [])
        if not isinstance(options, list) or not all(isinstance(o, str) for o in options):
            raise ManifestError(f"setting '{key}' options must be a list of strings", path)
        specs[key] = SettingSpec(
            type=kind,
            required=required,
            default=item.get("default"),
            minimum=minimum,
            maximum=maximum,
            secret=secret,
            help=str(item.get("help", "")),
            options=tuple(options),
        )
    return specs


def _fingerprint(runtime: str, entry: str, root: Path) -> str:
    if runtime != "script":
        return ""
    path = Path(entry)
    if not path.is_absolute():
        path = root / path
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def parse_manifest(data: Any, manifest_path: Path) -> EngineRecord:
    """Validate one manifest object. Raises ManifestError with a readable reason."""
    path = Path(manifest_path)
    if not isinstance(data, dict):
        raise ManifestError("manifest must be a JSON object", path)

    api = data.get("api")
    if not isinstance(api, int) or api != API_VERSION:
        raise ManifestError(f"unsupported api {api!r}; expected {API_VERSION}", path)

    engine_id = _string(data, "id", path)
    if not _ID_RE.match(engine_id):
        raise ManifestError(f"invalid id {engine_id!r}", path)
    name = _string(data, "name", path)
    version = _string(data, "version", path)
    kind_value = _string(data, "kind", path)
    try:
        kind = EngineKind(kind_value)
    except ValueError as exc:
        raise ManifestError(f"unsupported kind {kind_value!r}", path) from exc
    runtime = _string(data, "runtime", path)
    if runtime not in RUNTIMES:
        raise ManifestError(f"unsupported runtime {runtime!r}", path)
    entry = _string(data, "entry", path)

    root = path.parent
    if runtime == "script":
        candidate = Path(entry)
        if candidate.is_absolute():
            raise ManifestError("script 'entry' must be a relative path inside the engine folder", path)
        try:
            (root / candidate).resolve().relative_to(root.resolve())
        except ValueError as exc:
            raise ManifestError("script 'entry' must stay inside the engine folder", path) from exc
    status = STATUS_READY
    diagnostic = ""
    fingerprint = _fingerprint(runtime, entry, root)
    if runtime == "script":
        resolved = Path(entry)
        if not resolved.is_absolute():
            resolved = root / resolved
        if not resolved.is_file():
            status = STATUS_BROKEN
            diagnostic = f"entry not found: {resolved}"

    return EngineRecord(
        id=engine_id,
        name=name,
        version=version,
        kind=kind,
        runtime=runtime,
        entry=entry,
        root=root,
        manifest_path=path,
        accepts=_string_list(data, "accepts", path),
        produces=_string_list(data, "produces", path),
        permissions=_string_list(data, "permissions", path),
        settings=_parse_settings(data, path),
        status=status,
        diagnostic=diagnostic,
        fingerprint=fingerprint,
    )


def load_manifest(path: Path) -> EngineRecord:
    path = Path(path)
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ManifestError(f"cannot read manifest: {exc}", path) from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ManifestError(f"invalid JSON: {exc.msg} (line {exc.lineno})", path) from exc
    return parse_manifest(data, path)


def manifest_paths(root: Path) -> list[Path]:
    """Manifests directly under a root: engine folders and sidecars. No recursion."""
    root = Path(root)
    if not root.exists():
        return []
    if root.is_file():
        name = root.name
        return [root] if name == MANIFEST_FILE or name.endswith(SIDECAR_SUFFIX) else []

    found: list[Path] = []
    own = root / MANIFEST_FILE
    if own.is_file():
        found.append(own)
    try:
        children = sorted(root.iterdir(), key=lambda item: item.name.lower())
    except OSError:
        return found
    for child in children:
        if child.is_dir():
            candidate = child / MANIFEST_FILE
            if candidate.is_file():
                found.append(candidate)
        elif child.is_file() and child.name.endswith(SIDECAR_SUFFIX):
            found.append(child)
    return found


def _best_effort_id(path: Path) -> str:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    if isinstance(data, dict) and isinstance(data.get("id"), str):
        return data["id"]
    return ""


class EngineRegistry:
    """Ordered discovery over built-in, bundled and user engine roots."""

    def __init__(self, roots: Iterable[Path] = (), disabled: Iterable[str] = ()):
        self._roots = tuple(Path(root) for root in roots)
        self._disabled = frozenset(disabled)
        self._records: dict[str, EngineRecord] = {}
        self._problems: list[ManifestProblem] = []
        self._conflicts: list[str] = []
        self.reload()

    def reload(self) -> tuple[EngineRecord, ...]:
        self._records.clear()
        self._problems.clear()
        self._conflicts.clear()
        seen_paths: set[Path] = set()
        seen_ids: dict[str, Path] = {}

        for root in self._roots:
            for path in manifest_paths(root):
                resolved = path.resolve()
                if resolved in seen_paths:
                    continue
                seen_paths.add(resolved)
                try:
                    record = load_manifest(path)
                except ManifestError as exc:
                    self._problems.append(ManifestProblem(path, str(exc), _best_effort_id(path)))
                    continue

                if record.id in seen_ids:
                    self._conflicts.append(
                        f"duplicate id '{record.id}' at {path} ignored; "
                        f"already provided by {seen_ids[record.id]}"
                    )
                    continue
                seen_ids[record.id] = path

                if record.id in self._disabled:
                    record = replace(record, status=STATUS_DISABLED, diagnostic="disabled in settings")
                self._records[record.id] = record

        return self.records()

    def records(self) -> tuple[EngineRecord, ...]:
        return tuple(self._records.values())

    @property
    def roots(self) -> tuple[Path, ...]:
        return self._roots

    def set_disabled(self, disabled: Iterable[str]) -> tuple[EngineRecord, ...]:
        self._disabled = frozenset(str(item) for item in disabled if item)
        return self.reload()

    def add_root(self, root: Path) -> tuple[EngineRecord, ...]:
        resolved = Path(root)
        if resolved not in self._roots:
            self._roots = self._roots + (resolved,)
        return self.reload()

    def remove_root(self, root: Path) -> tuple[EngineRecord, ...]:
        resolved = Path(root)
        self._roots = tuple(item for item in self._roots if item != resolved)
        return self.reload()

    def get(self, engine_id: str) -> EngineRecord | None:
        return self._records.get(engine_id)

    def by_kind(self, kind: EngineKind | str) -> tuple[EngineRecord, ...]:
        wanted = EngineKind(kind)
        return tuple(record for record in self._records.values() if record.kind is wanted)

    @property
    def problems(self) -> tuple[ManifestProblem, ...]:
        return tuple(self._problems)

    @property
    def conflicts(self) -> tuple[str, ...]:
        return tuple(self._conflicts)
