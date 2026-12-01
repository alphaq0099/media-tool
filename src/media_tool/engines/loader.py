"""Lazy loading of engine objects from registry records.

The registry never imports engine code. This module does, one engine at a time,
and checks the result against the manifest and the contract for its kind.
"""
from __future__ import annotations

import importlib
from typing import Any

from ..core.contracts import EngineKind, is_batch_engine, is_watcher_engine
from .registry import STATUS_READY, EngineRecord


class EngineLoadError(RuntimeError):
    """An engine manifest is valid but its code cannot be used."""


def load_engine(record: EngineRecord) -> Any:
    """Import and construct one engine. Raises ``EngineLoadError`` on mismatch."""
    if record.status != STATUS_READY:
        raise EngineLoadError(
            f"'{record.id}' is {record.status}: {record.diagnostic or 'not available'}")
    if record.runtime == "script":
        from .bridge import ScriptEngine, ScriptWatcher

        if record.kind is EngineKind.BATCH:
            return _checked(record, ScriptEngine(record))
        if record.kind is EngineKind.WATCHER:
            return _checked(record, ScriptWatcher(record))
        raise EngineLoadError(
            f"'{record.id}' is a one-shot tool; script tools have no bridge yet")
    if record.runtime != "native":
        raise EngineLoadError(
            f"'{record.id}' uses the unknown runtime {record.runtime!r}")

    try:
        module = importlib.import_module(record.entry)
    except Exception as exc:
        raise EngineLoadError(f"cannot import {record.entry}: {exc}") from exc

    factory = getattr(module, "create_engine", None)
    if not callable(factory):
        raise EngineLoadError(f"{record.entry} has no create_engine(record) factory")
    try:
        engine = factory(record)
    except Exception as exc:
        raise EngineLoadError(f"cannot create '{record.id}': {exc}") from exc

    engine_id = getattr(engine, "id", None)
    if engine_id != record.id:
        raise EngineLoadError(
            f"{record.entry} created '{engine_id}' but the manifest declares '{record.id}'")

    if record.kind is EngineKind.BATCH and not is_batch_engine(engine):
        raise EngineLoadError(f"'{record.id}' does not implement validate/plan/run")
    if record.kind is EngineKind.WATCHER and not is_watcher_engine(engine):
        raise EngineLoadError(f"'{record.id}' does not implement validate/start/stop")
    return engine


def _checked(record: EngineRecord, engine: Any) -> Any:
    """The same id and protocol checks for a bridge engine."""
    engine_id = getattr(engine, "id", None)
    if engine_id != record.id:
        raise EngineLoadError(
            f"the bridge created '{engine_id}' but the manifest declares '{record.id}'")
    if record.kind is EngineKind.BATCH and not is_batch_engine(engine):
        raise EngineLoadError(f"'{record.id}' does not implement validate/plan/run")
    if record.kind is EngineKind.WATCHER and not is_watcher_engine(engine):
        raise EngineLoadError(f"'{record.id}' does not implement validate/start/stop")
    return engine


class EngineLoader:
    """Per-registry cache so repeated tab creation does not re-import code."""

    def __init__(self, registry):
        self.registry = registry
        self._engines: dict[str, Any] = {}

    def get(self, engine_id: str) -> Any:
        record = self.registry.get(engine_id)
        if record is None:
            raise EngineLoadError(f"unknown engine '{engine_id}'")
        if engine_id in self._engines:
            return self._engines[engine_id]
        engine = load_engine(record)
        # A watcher is a live service with its own threads and state. Two tabs
        # must not share one instance, so watchers are never cached.
        if record.kind is EngineKind.WATCHER:
            return engine
        self._engines[engine_id] = engine
        return engine

    def clear(self, engine_id: str | None = None) -> None:
        if engine_id is None:
            self._engines.clear()
        else:
            self._engines.pop(engine_id, None)
