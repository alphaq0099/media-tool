"""Bridge between the UI-free engine contracts and the legacy planners.

The built-ins keep their existing ``plan_*`` / ``run_*`` functions. This module
only translates at the boundary:

* core ``FileRecord`` -> legacy ``domain.FileRecord``
* a settings mapping -> ``planning.PlanRequest``
* a legacy ``OperationPlan`` -> core ``Plan``
* a core ``PlanItem`` -> the single-item store shape a legacy runner expects

It is deliberately synchronous and imports the concrete engine modules lazily,
so merely discovering an engine does not load Pillow, FFmpeg wrappers or PDF
code.
"""
from __future__ import annotations

import json
import os
import uuid
from collections import Counter
from dataclasses import fields
from pathlib import Path
from types import UnionType
from typing import Any, Mapping, Sequence, Union, get_args, get_origin

from ...core.contracts import (
    EngineCancelled,
    EngineError,
    FileRecord,
    Issue,
    ItemResult,
    Plan,
    PlanItem,
    Severity,
)
from ... import jobs
from ...domain import FileRecord as LegacyRecord
from ...domain import category
from ...planning import OperationPlan, PlanCancelled, PlanRequest

ACTIONABLE = frozenset({"Planned", "Ready"})
WARNING_STATUSES = frozenset({"Skipped", "Unchanged"})
ERROR_STATUSES = frozenset({"Invalid", "Incompatible", "Conflict"})
KNOWN_KINDS = frozenset({"Image", "Video", "Audio", "Document", "Archive", "Folder", "Other"})
STORE_FIELDS = frozenset({
    "attempts", "temp", "temp_dev", "temp_ino", "digest", "stage",
    "rename_phase", "source_digest", "original_cleanup",
})

_REQUEST_FIELDS = {field.name: field for field in fields(PlanRequest)}


# ---------------------------------------------------------------------------
# Settings


def _coerce(name: str, value: Any, annotation: Any) -> Any:
    """Convert a form value to the type the dataclass declares."""
    origin = get_origin(annotation)
    if origin in (UnionType, Union):
        args = [arg for arg in get_args(annotation) if arg is not type(None)]
        if len(args) == 1:
            annotation, origin = args[0], get_origin(args[0])
    if annotation is bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, int) and value in (0, 1):
            return bool(value)
        if isinstance(value, str) and value.strip().casefold() in ("true", "false", "1", "0"):
            return value.strip().casefold() in ("true", "1")
        raise ValueError(f"'{name}' must be true or false.")
    if annotation is int:
        if isinstance(value, bool):
            raise ValueError(f"'{name}' must be a whole number.")
        if isinstance(value, float):
            if not value.is_integer():
                raise ValueError(f"'{name}' must be a whole number.")
            return int(value)
        if isinstance(value, str) and value.strip():
            try:
                return int(value.strip())
            except ValueError as exc:
                raise ValueError(f"'{name}' must be a whole number.") from exc
        if isinstance(value, int):
            return value
        raise ValueError(f"'{name}' must be a whole number.")
    if annotation is float:
        if isinstance(value, bool):
            raise ValueError(f"'{name}' must be a number.")
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"'{name}' must be a number.") from exc
    if annotation is str:
        return str(value)
    if origin is tuple:
        if isinstance(value, str):
            raise ValueError(f"'{name}' must be a list.")
        try:
            return tuple(str(item) for item in value)
        except TypeError as exc:
            raise ValueError(f"'{name}' must be a list.") from exc
    return value


def build_request(operation: str, settings: Mapping[str, Any]) -> PlanRequest:
    """Build a ``PlanRequest`` from setting names that match its fields.

    Keys the request does not know are ignored. Manifests are tested to keep
    their setting names inside ``PlanRequest`` so a typo cannot silently do
    nothing.
    """
    values: dict[str, Any] = {"operation": operation}
    for name, value in settings.items():
        field = _REQUEST_FIELDS.get(name)
        if field is None or name == "operation" or value is None:
            continue
        values[name] = _coerce(name, value, field.type)
    return PlanRequest(**values)


def validate_specs(record: Any, settings: Mapping[str, Any]) -> list[Issue]:
    """Check the manifest's declared type/range/choice rules."""
    if record is None:
        return []
    issues: list[Issue] = []
    for name, spec in record.settings.items():
        value = settings.get(name)
        if value is None or (isinstance(value, str) and not value.strip()):
            if spec.required:
                issues.append(Issue(f"'{name}' is required.", Severity.ERROR))
            continue
        if spec.type == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                issues.append(Issue(f"'{name}' must be a number.", Severity.ERROR))
                continue
            if spec.minimum is not None and value < spec.minimum:
                issues.append(Issue(f"'{name}' must be at least {spec.minimum:g}.", Severity.ERROR))
            if spec.maximum is not None and value > spec.maximum:
                issues.append(Issue(f"'{name}' must be at most {spec.maximum:g}.", Severity.ERROR))
        elif spec.type == "boolean":
            if not isinstance(value, bool):
                issues.append(Issue(f"'{name}' must be true or false.", Severity.ERROR))
        elif spec.type == "choice":
            if spec.options and value not in spec.options:
                issues.append(Issue(
                    f"'{name}' must be one of: {', '.join(spec.options)}.", Severity.ERROR))
        elif spec.type == "folder":
            path = Path(str(value)).expanduser()
            if not path.is_absolute():
                issues.append(Issue(f"'{name}' must be an absolute folder path.", Severity.ERROR))
            elif not path.is_dir():
                issues.append(Issue(f"'{name}' is not an existing folder: {path}", Severity.ERROR))
        elif spec.type == "file":
            path = Path(str(value)).expanduser()
            if not path.is_absolute():
                issues.append(Issue(f"'{name}' must be an absolute file path.", Severity.ERROR))
            elif not path.is_file():
                issues.append(Issue(f"'{name}' is not an existing file: {path}", Severity.ERROR))
        elif spec.type in ("text", "password"):
            if not isinstance(value, str):
                issues.append(Issue(f"'{name}' must be text.", Severity.ERROR))
    return issues


def settings_with_defaults(record: Any, settings: Mapping[str, Any]) -> dict[str, Any]:
    """Overlay explicit settings on the manifest defaults."""
    merged = {name: spec.default for name, spec in getattr(record, "settings", {}).items()
              if spec.default is not None}
    merged.update({name: value for name, value in settings.items() if value is not None})
    return merged


# ---------------------------------------------------------------------------
# Records and plans


def legacy_record(record: FileRecord) -> LegacyRecord:
    """Translate one core input, filling identity fields from the filesystem."""
    path = Path(os.path.abspath(record.path))
    size = record.size
    modified_ns = None
    device = None
    inode = None
    try:
        info = path.stat()
    except OSError:
        pass
    else:
        if not size:
            size = info.st_size if not path.is_dir() else 0
        modified_ns, device, inode = info.st_mtime_ns, info.st_dev, info.st_ino
    media_type = (record.media_type or "").strip().capitalize()
    kind = media_type if media_type in KNOWN_KINDS else (
        "Folder" if path.is_dir() else category(path))
    return LegacyRecord(str(path), path.name, int(size or 0), kind, False,
                        modified_ns, device, inode)


def record_data(record: LegacyRecord) -> dict[str, Any]:
    return {
        "path": record.path,
        "name": record.name,
        "size": record.size,
        "kind": record.kind,
        "modified_ns": record.modified_ns,
        "device": record.device,
        "inode": record.inode,
    }


def _spec_for(item: Any) -> dict[str, Any] | None:
    for name in ("image_spec", "video_spec", "archive_spec", "audio_spec", "document_spec"):
        spec = getattr(item, name, None)
        if spec:
            return spec
    return None


def plan_item(item: Any, **extra: Any) -> PlanItem:
    spec = _spec_for(item)
    data = {
        "status": item.status,
        "reason": item.reason,
        "spec": spec,
        "record": record_data(item.source),
        **extra,
    }
    return PlanItem(
        source=Path(item.source.path),
        target=Path(item.output or item.source.path),
        size=int(item.source.size or 0),
        note=item.reason,
        data=data,
    )


def status_issue(item: Any) -> Issue | None:
    if item.status in ACTIONABLE:
        return None
    severity = Severity.ERROR if item.status in ERROR_STATUSES else (
        Severity.WARNING if item.status in WARNING_STATUSES else Severity.INFO)
    return Issue(f"{item.source.name}: {item.reason}", severity,
                 Path(item.source.path), item.status.casefold())


def plan_issues(operation_plan: OperationPlan) -> tuple[Issue, ...]:
    issues = [issue for item in operation_plan.items if (issue := status_issue(item))]
    issues.extend(Issue(message, Severity.INFO) for message in operation_plan.warnings)
    if not issues and not any(item.status in ACTIONABLE for item in operation_plan.items):
        issues.append(Issue("No inputs were planned.", Severity.WARNING))
    return tuple(issues)


def plan_summary(operation_plan: OperationPlan) -> str:
    counts = Counter(item.status for item in operation_plan.items)
    order = ("Planned", "Ready", "Skipped", "Unchanged", "Invalid", "Incompatible", "Conflict", "Sample")
    parts = [f"{counts[status]} {status.casefold()}" for status in order if counts[status]]
    parts.extend(f"{count} {status.casefold()}" for status, count in counts.items()
                 if status not in order)
    return " · ".join(parts)


def plan_to_core(operation_plan: OperationPlan) -> Plan:
    items = tuple(plan_item(item) for item in operation_plan.items if item.status in ACTIONABLE)
    estimated = sum(int(item.source.size or 0) for item in operation_plan.items
                    if item.status in ACTIONABLE)
    return Plan(items=items, issues=plan_issues(operation_plan),
                summary=plan_summary(operation_plan), estimated_bytes=estimated)


# ---------------------------------------------------------------------------
# Execution bridge


class MemoryStore:
    """The small part of ``jobs.Store`` that single-item runners use.

    It also provides ``directory`` because document and 7z staging use the job
    directory as their scratch root. No history survives: the shared store is
    supplied through ``JobContext.store`` once sessions exist.
    """

    def __init__(self, directory: Path, item_id: str, job_id: str, spec: Mapping[str, Any]):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.row = {
            "id": item_id,
            "job_id": job_id,
            "spec": json.dumps(spec),
            "state": "queued",
            "message": "",
            "attempts": 0,
            "temp": None,
            "temp_dev": None,
            "temp_ino": None,
            "digest": None,
            "stage": None,
            "rename_phase": None,
            "source_digest": None,
            "original_cleanup": None,
        }

    def item(self, item_id: str) -> dict[str, Any]:
        if item_id != self.row["id"]:
            raise KeyError(item_id)
        return dict(self.row)

    def items(self, job_id: str) -> list[dict[str, Any]]:
        return [dict(self.row)] if job_id == self.row["job_id"] else []

    def jobs(self) -> list[dict[str, Any]]:
        return [{"id": self.row["job_id"], "adapter": "", "state": self.row["state"]}]

    def set_item(self, item_id: str, state: str, message: str = "", **values: Any) -> None:
        if item_id != self.row["id"]:
            raise KeyError(item_id)
        unknown = values.keys() - STORE_FIELDS
        if unknown:
            raise ValueError(f"Unsupported history field: {sorted(unknown)[0]}")
        self.row.update(state=state, message=message, **values)

    def set_job(self, job_id: str, state: str) -> None:
        if job_id == self.row["job_id"]:
            self.row["state"] = state

    def summarize(self, job_id: str) -> str:
        return self.row["state"]


def _cleanup(store: MemoryStore) -> str:
    try:
        jobs.cleanup_temp(store, store.row["id"])
    except OSError as exc:
        return f" Temporary cleanup also failed: {exc}"
    return ""


def _run_image(store, item, cancelled, progress, hook):
    from ...images import run_image
    return run_image(store, item, cancelled, progress, hook)


def _run_video(store, item, cancelled, progress, hook):
    from ...video import run_video
    return run_video(store, item, cancelled, progress, hook)


def _run_audio(store, item, cancelled, progress, hook):
    from ...audio import run_audio
    return run_audio(store, item, cancelled, progress, hook)


def _run_document(store, item, cancelled, progress, hook):
    from ...documents import run_document
    return run_document(store, item, cancelled, progress, hook)


def _run_archive(store, item, cancelled, progress, hook):
    from ...zip_archive import run_archive
    return run_archive(store, item, cancelled, progress, hook)


RUNNERS = {
    "images": _run_image,
    "video": _run_video,
    "audio": _run_audio,
    "documents": _run_document,
    "archives": _run_archive,
}


def run_item(engine_id: str, item: PlanItem, ctx: Any) -> ItemResult:
    """Run one planned item through the matching legacy runner."""
    spec = item.data.get("spec") if isinstance(item.data, Mapping) else None
    if not isinstance(spec, Mapping):
        raise EngineError("This plan item has no runnable specification. Preview again.")
    if engine_id not in RUNNERS:
        raise EngineError(f"'{engine_id}' is not a single-item engine.")

    target = Path(spec.get("output") or item.target)
    store = MemoryStore(Path(ctx.temp_dir) / "engine-store", uuid.uuid4().hex,
                        uuid.uuid4().hex, spec)

    def progress(done: int, total: int, label: str = "") -> None:
        ctx.progress(done, total, label)

    def hook(point: str) -> None:
        ctx.emit("hook", {"point": point})

    try:
        message = RUNNERS[engine_id](store, store.item(store.row["id"]), ctx.cancelled, progress, hook)
    except jobs.Cancelled as exc:
        note = _cleanup(store)
        raise EngineCancelled((str(exc) or "Cancelled.") + note) from exc
    except PlanCancelled as exc:
        note = _cleanup(store)
        raise EngineCancelled((str(exc) or "Cancelled.") + note) from exc
    except Exception as exc:
        note = _cleanup(store)
        return ItemResult(False, target, 0, (str(exc) or type(exc).__name__) + note)

    try:
        written = target.stat().st_size
    except OSError:
        written = 0
    return ItemResult(True, target, written, str(message or "Completed."))


def run_batch(adapter: str, specs: Sequence[Mapping[str, Any]], title: str, ctx: Any) -> ItemResult:
    """Run a job-level engine (rename, flatten) through ``jobs.execute_job``.

    A host running sessions should expose the shared store as ``ctx.store``.
    Without one, a temporary store is used so the adapter still works in
    isolation; its history is intentionally disposable.
    """
    if not specs:
        raise EngineError("This plan has nothing to run. Preview again.")
    store = getattr(ctx, "store", None)
    owned = store is None
    if owned:
        store = jobs.Store(Path(ctx.temp_dir) / "engine-jobs" / uuid.uuid4().hex)

    def progress(_item_id: str, done: int, total: int) -> None:
        ctx.progress(done, total)

    def hook(point: str) -> None:
        ctx.emit("hook", {"point": point})

    try:
        job_id = store.enqueue(title, adapter, specs)
        state = jobs.execute_job(store, job_id, ctx.cancelled, lambda: False, progress, hook)
        items = store.items(job_id)
    except Exception as exc:
        raise EngineError(str(exc) or type(exc).__name__) from exc
    finally:
        if owned:
            store.close()

    if state == "cancelled":
        raise EngineCancelled("Cancelled. Completed entries stay recorded.")

    ok = state in ("succeeded", "completed with skips")
    message = state
    if not ok:
        failure = next((row for row in items if row["state"] in ("failed", "cancelled", "interrupted")), None)
        if failure and failure.get("message"):
            message = f"{state}: {failure['message']}"
    return ItemResult(ok, None, 0, message)
