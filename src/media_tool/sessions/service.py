"""A watcher lane: a long-lived service with the same snapshot shape as a job lane.

The Activity strip and the tab badge ask every session for a ``status()``. A
watch session has no job queue, so this class answers with the same
``LaneStatus`` and adds the watcher fields. Nothing starts until ``start`` is
called and nothing survives ``stop``; an idle tab has no thread and no timer.

Events cross threads through the window's Qt bridge. The lane itself never
imports Qt, so these rules are testable headless.
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable, Mapping, NamedTuple

from ..engines.builtin.live_archive.service import (
    Journal,
    LiveArchiveService,
    supports_watching,
)
from .lane import LaneStatus


class ServiceEvent(NamedTuple):
    """One observable watcher change for the screen and the Activity strip."""

    kind: str  # state | stats | journal | error
    session_id: str
    state: str = ""
    stats: Mapping[str, int] | None = None
    row: Mapping[str, Any] | None = None
    message: str = ""


class ServiceContext:
    """The ``ServiceContext`` the watcher engine sees.

    ``temp_dir`` is the job-store folder, which is durable across launches, so
    a watcher journal survives a restart. ``cancelled`` is the lane's stop
    flag: the service reads it between archive chunks.
    """

    def __init__(self, lane: "WatcherLane"):
        self._lane = lane

    @property
    def temp_dir(self) -> Path:
        return self._lane.directory

    @property
    def journal_path(self) -> Path:
        return self._lane.journal_path

    def cancelled(self) -> bool:
        return self._lane.stopping

    def progress(self, done: int, total: int, label: str = "") -> None:
        return None

    def log(self, level: str, message: str) -> None:
        if str(level) == "error":
            self._lane._post(ServiceEvent(
                "error", self._lane.session_id, message=str(message)))

    def emit(self, event: str, data: Mapping[str, Any]) -> None:
        row = dict(data) if isinstance(data, Mapping) else {}
        self._lane._post(ServiceEvent(
            "journal", self._lane.session_id, row=row,
            message=str(row.get("message", ""))))

    def set_state(self, state: str) -> None:
        with self._lane._lock:
            self._lane._state = str(state)
        self._lane._post(ServiceEvent(
            "state", self._lane.session_id, state=str(state)))

    def set_stats(self, stats: Mapping[str, Any]) -> None:
        values = {str(key): int(value) for key, value in dict(stats).items()}
        with self._lane._lock:
            self._lane._stats = values
        self._lane._post(ServiceEvent(
            "stats", self._lane.session_id, stats=self._lane._merged_stats()))


class WatcherLane:
    """Own one Live Archive service for one tab."""

    def __init__(self, session_id: str, directory: str | Path, *,
                 engine_factory: Callable[[], Any],
                 on_event: Callable[[ServiceEvent], None] | None = None):
        if not session_id:
            raise ValueError("A watcher lane needs a session id.")
        self.session_id = session_id
        self.directory = Path(directory)
        self.journal_path = self.directory / "live-archive" / f"{session_id}.jsonl"
        self._engine_factory = engine_factory
        self._on_event = on_event
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._engine: Any = None
        self._starting = False
        self._state = "stopped"
        self._stats: dict[str, int] = {}
        self._last_live: dict[str, Any] = {}
        self._last_recent: tuple[dict[str, Any], ...] = ()
        self._last_error = ""

    # -- lifecycle -------------------------------------------------------
    def start(self, settings: Mapping[str, Any]) -> None:
        with self._lock:
            if self._engine is not None or self._starting:
                raise RuntimeError("This watcher is already running.")
            self._starting = True
        engine = self._engine_factory()
        ctx = ServiceContext(self)
        self._stopping.clear()
        try:
            engine.start(settings, ctx)
        except Exception as error:
            with self._lock:
                self._starting = False
                self._last_error = str(error) or type(error).__name__
                self._state = "error"
            self._post(ServiceEvent(
                "error", self.session_id, state="error", message=self._last_error))
            raise
        with self._lock:
            self._starting = False
            self._engine = engine
            self._state = "watching"
            self._stats = {}
            self._last_live = {}
            self._last_recent = ()
            self._last_error = ""
        self._post(ServiceEvent(
            "state", self.session_id, state="watching",
            stats=self._merged_stats()))

    def pause(self) -> None:
        with self._lock:
            engine = self._engine
        if engine is None:
            raise RuntimeError("Start Live Archive before pausing it.")
        engine.pause(ServiceContext(self))
        with self._lock:
            self._state = "paused"
        self._post(ServiceEvent(
            "state", self.session_id, state="paused", stats=self._merged_stats()))

    def resume(self) -> None:
        with self._lock:
            engine = self._engine
        if engine is None:
            raise RuntimeError("Start Live Archive before resuming it.")
        engine.resume(ServiceContext(self))
        with self._lock:
            self._state = "watching"
        self._post(ServiceEvent(
            "state", self.session_id, state="watching", stats=self._merged_stats()))

    def stop(self) -> None:
        with self._lock:
            engine = self._engine
            self._engine = None
            self._starting = False
            self._state = "stopped"
        self._stopping.set()
        if engine is not None:
            try:
                engine.stop(ServiceContext(self))
            except Exception:
                pass
            try:
                self._last_recent = engine.recent(100)
            except Exception:
                self._last_recent = ()
            try:
                live = engine.snapshot()
            except Exception:
                live = {}
            with self._lock:
                if live:
                    self._last_live = {
                        key: live[key] for key in ("archives", "current")
                        if key in live
                    }
        self._post(ServiceEvent(
            "state", self.session_id, state="stopped", stats=self._merged_stats()))

    # -- observations ----------------------------------------------------
    @property
    def stopping(self) -> bool:
        return self._stopping.is_set()

    @property
    def running(self) -> bool:
        return self._engine is not None

    @property
    def state(self) -> str:
        return self._state

    def status(self) -> LaneStatus:
        with self._lock:
            return LaneStatus(
                session_id=self.session_id,
                live_state="" if self._state == "stopped" else self._state,
                live_pending=int(self._stats.get("pending", 0)),
                live_done=int(self._stats.get("archived", 0)),
                live_failed=int(self._stats.get("failed", 0)),
                live_skipped=int(self._stats.get("skipped", 0)),
                live_bytes=int(self._stats.get("bytes", 0)),
                closed=self._engine is None,
            )

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            stats = self._merged_stats()
            result = {
                "state": self._state,
                "stats": stats,
                "pending": stats.get("pending", 0),
                "error": self._last_error,
                "running": self._engine is not None,
                "paused": self._state == "paused",
            }
            engine = self._engine
        if engine is not None:
            try:
                live = engine.snapshot()
            except Exception:
                live = {}
        else:
            live = dict(self._last_live)
        for key in ("archives", "current"):
            if key in live:
                result[key] = live[key]
        return result

    def recent(self, limit: int = 100) -> tuple[dict[str, Any], ...]:
        engine = self._engine
        if engine is None:
            return self._last_recent[-max(0, int(limit)):]
        try:
            return engine.recent(limit)
        except Exception:
            return ()

    def clear_journal(self) -> None:
        self._last_recent = ()
        engine = self._engine
        if engine is None:
            return
        try:
            engine.clear_journal()
        except Exception:
            pass

    # -- internal --------------------------------------------------------
    def _merged_stats(self) -> dict[str, int]:
        return {
            "archived": int(self._stats.get("archived", 0)),
            "failed": int(self._stats.get("failed", 0)),
            "skipped": int(self._stats.get("skipped", 0)),
            "bytes": int(self._stats.get("bytes", 0)),
            "pending": int(self._stats.get("pending", 0)),
            "rolls": int(self._stats.get("rolls", 0)),
        }

    def _post(self, event: ServiceEvent) -> None:
        sink = self._on_event
        if sink is None:
            return
        try:
            sink(event)
        except Exception:
            pass


def watcher_supported() -> bool:
    return supports_watching()


def empty_journal(directory: str | Path, session_id: str) -> Journal:
    """A journal for the screen before a watcher has started."""
    return Journal(Path(directory) / "live-archive" / f"{session_id}.jsonl")
