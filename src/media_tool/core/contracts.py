"""UI-free contracts shared by the shell, the job store and engine adapters.

Nothing in this package may import PySide6, the shell or a concrete engine. That
keeps the core testable headless and lets engines evolve without touching the UI.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence


class EngineKind(str, Enum):
    BATCH = "batch"
    WATCHER = "watcher"
    TOOL = "tool"


class Severity(str, Enum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class EngineError(Exception):
    """Base class for engine failures that should reach the UI as a message."""


class EngineCancelled(EngineError):
    """Raised when a run observes cancellation between checkpoints."""


@dataclass(frozen=True)
class Issue:
    message: str
    severity: Severity = Severity.ERROR
    path: Path | None = None
    code: str = ""


@dataclass(frozen=True)
class FileRecord:
    """What planning needs to know about one input, independent of its source."""

    path: Path
    size: int = 0
    media_type: str = ""
    width: int = 0
    height: int = 0
    duration: float = 0.0


@dataclass(frozen=True)
class PlanItem:
    """One immutable planned output. The target must never be written during planning."""

    source: Path
    target: Path
    size: int = 0
    note: str = ""
    data: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Plan:
    items: tuple[PlanItem, ...] = ()
    issues: tuple[Issue, ...] = ()
    summary: str = ""
    estimated_bytes: int = 0

    @property
    def runnable(self) -> bool:
        return bool(self.items) and not any(i.severity is Severity.ERROR for i in self.issues)


@dataclass(frozen=True)
class ItemResult:
    ok: bool
    target: Path | None = None
    bytes_written: int = 0
    message: str = ""


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    detail: str = ""
    version: str = ""


class PlanContext(Protocol):
    """Read-only services available while planning."""

    @property
    def temp_dir(self) -> Path: ...

    def cancelled(self) -> bool: ...

    def log(self, level: str, message: str) -> None: ...


class RunContext(Protocol):
    """Services available while running one planned item."""

    @property
    def temp_dir(self) -> Path: ...

    def cancelled(self) -> bool: ...

    def progress(self, done: int, total: int, label: str = "") -> None: ...

    def log(self, level: str, message: str) -> None: ...

    def emit(self, event: str, data: Mapping[str, Any]) -> None: ...


class JobContext(RunContext, Protocol):
    """RunContext plus the shared job store, for job-level engines.

    Rename and folder flattening freeze a whole batch before they move anything.
    When the host provides a store the engine's history and undo journal survive
    the session; otherwise the adapter uses a disposable store.
    """

    @property
    def store(self) -> Any: ...


class ServiceContext(RunContext, Protocol):
    """RunContext plus watcher state, used by long-running services."""

    def set_state(self, state: str) -> None: ...

    def set_stats(self, stats: Mapping[str, Any]) -> None: ...


class BatchEngine(Protocol):
    """plan → run → finish. One instance may serve several sequential runs."""

    id: str

    def validate(self, settings: Mapping[str, Any]) -> Sequence[Issue]: ...

    def plan(
        self,
        inputs: Sequence[FileRecord],
        settings: Mapping[str, Any],
        ctx: PlanContext,
    ) -> Plan: ...

    def run(self, item: PlanItem, ctx: RunContext) -> ItemResult: ...


class WatcherEngine(Protocol):
    """start → live events → stop. Must not poll when nothing is happening."""

    id: str

    def validate(self, settings: Mapping[str, Any]) -> Sequence[Issue]: ...

    def start(self, settings: Mapping[str, Any], ctx: ServiceContext) -> None: ...

    def stop(self, ctx: ServiceContext) -> None: ...


def is_batch_engine(candidate: object) -> bool:
    """Structural check used by the registry and tests (protocols stay non-runtime)."""
    return all(callable(getattr(candidate, name, None)) for name in ("validate", "plan", "run"))


def is_watcher_engine(candidate: object) -> bool:
    return all(callable(getattr(candidate, name, None)) for name in ("validate", "start", "stop"))
