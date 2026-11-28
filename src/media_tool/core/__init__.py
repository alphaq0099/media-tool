"""Public, UI-free core contracts.

Import from here rather than from private modules so the boundary stays stable.
"""
from .contracts import (
    BatchEngine,
    EngineCancelled,
    EngineError,
    EngineKind,
    FileRecord,
    Issue,
    ItemResult,
    JobContext,
    Plan,
    PlanContext,
    PlanItem,
    ProbeResult,
    RunContext,
    ServiceContext,
    Severity,
    WatcherEngine,
    is_batch_engine,
    is_watcher_engine,
)

__all__ = [
    "BatchEngine",
    "EngineCancelled",
    "EngineError",
    "EngineKind",
    "FileRecord",
    "Issue",
    "ItemResult",
    "JobContext",
    "Plan",
    "PlanContext",
    "PlanItem",
    "ProbeResult",
    "RunContext",
    "ServiceContext",
    "Severity",
    "WatcherEngine",
    "is_batch_engine",
    "is_watcher_engine",
]
