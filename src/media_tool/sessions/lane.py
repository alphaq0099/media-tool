"""A per-session job lane: its own queue, its own worker, no global limit.

Two tabs may run two conversions at the same time. Lanes never share a
semaphore, a pause flag or a worker. The only shared resource is the SQLite job
store, which already serialises writers and gives each worker its own
connection.

The lane is UI-free on purpose: tests drive it with plain callbacks, and the
window adapts it to Qt signals. A worker thread exists only while this lane has
work. When the queue drains the thread exits, so an idle tab costs nothing and
no timer ticks in the background.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, NamedTuple

Runner = Callable[[str, Callable[[], bool], Callable[[int, int], None]], str]
EventSink = Callable[["LaneEvent"], None]

PROGRESS_INTERVAL = 0.1
FINISHED = frozenset({"succeeded", "completed with skips"})
FAILED = frozenset({"failed", "interrupted", "blocked", "cancelled"})


class LaneEvent(NamedTuple):
    """One observable change; the window turns progress into a repaint."""

    kind: str  # queued | started | progress | finished | failed | cancelled | idle
    session_id: str
    job_id: str
    title: str
    state: str
    message: str = ""
    progress: float = 0.0


@dataclass(frozen=True)
class LaneStatus:
    """A cheap, immutable snapshot for the Activity strip and tab badges."""

    session_id: str
    running: str | None = None
    running_title: str = ""
    progress: float = 0.0
    queued: int = 0
    done: int = 0
    failed: int = 0
    live_state: str = ""
    live_pending: int = 0
    live_done: int = 0
    live_failed: int = 0
    live_skipped: int = 0
    live_bytes: int = 0
    closed: bool = False
    next_title: str = ""
    queued_titles: tuple[str, ...] = ()

    @property
    def busy(self) -> bool:
        return (self.running is not None or self.queued > 0
                or self.live_state in ("watching", "paused"))

    @property
    def live(self) -> bool:
        return bool(self.live_state)

    @property
    def active(self) -> int:
        return self.queued + (1 if self.running else 0)


@dataclass
class _Entry:
    job_id: str
    title: str = ""


def default_runner(directory: str | Path) -> Runner:
    """Run one job through the legacy executor, with its own store connection."""

    def run(job_id: str, cancelled: Callable[[], bool],
            progress: Callable[[int, int], None]) -> str:
        from ..jobs import Store, execute_job

        store = Store(directory)
        started = time.monotonic()
        run_id = None
        try:
            run_id = store.begin_run(job_id)
            return execute_job(store, job_id, cancelled, lambda: False,
                               lambda _item_id, done, total: progress(done, total))
        finally:
            try:
                if run_id is not None:
                    store.end_run(run_id, time.monotonic() - started)
            finally:
                store.close()

    return run


class JobLane:
    """Ordered jobs for one session, executed one at a time in a worker thread."""

    def __init__(self, session_id: str, directory: str | Path, *,
                 runner: Runner | None = None, on_event: EventSink | None = None):
        if not session_id:
            raise ValueError("A lane needs a session id.")
        self.session_id = session_id
        self.directory = Path(directory)
        self._runner = runner or default_runner(self.directory)
        self._on_event = on_event
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._queue: list[_Entry] = []
        self._thread: threading.Thread | None = None
        self._current: _Entry | None = None
        self._current_progress = 0.0
        self._progress_time = 0.0
        self._cancelled: set[str] = set()
        self._done = 0
        self._failed = 0
        self._stopped = False
        self._closed = False

    # -- public API -----------------------------------------------------
    def submit(self, job_id: str, title: str = "") -> None:
        """Queue a job that already exists in the store."""
        with self._lock:
            if self._closed:
                raise RuntimeError("This lane is closed.")
            self._stopped = False
            self._cancelled.discard(job_id)
            if any(entry.job_id == job_id for entry in self._queue) or (
                    self._current is not None and self._current.job_id == job_id):
                return
            self._queue.append(_Entry(job_id, title))
            self._wake.notify()
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._loop, name=f"lane-{self.session_id[:8]}", daemon=True)
                self._thread.start()
        self._emit("queued", job_id, title, "queued")

    def cancel(self, job_id: str | None = None) -> None:
        """Cancel one job, or everything this lane has queued and running."""
        dropped: list[_Entry] = []
        with self._lock:
            if job_id is None:
                dropped = list(self._queue)
                self._queue.clear()
                if self._current is not None:
                    self._cancelled.add(self._current.job_id)
                self._cancelled.update(entry.job_id for entry in dropped)
            else:
                dropped = [entry for entry in self._queue if entry.job_id == job_id]
                self._queue = [entry for entry in self._queue if entry.job_id != job_id]
                self._cancelled.add(job_id)
        for entry in dropped:
            self._emit("cancelled", entry.job_id, entry.title, "cancelled")

    def stop(self) -> None:
        """Cancel pending work and ask the worker to finish; does not join."""
        with self._lock:
            self._stopped = True
            dropped = list(self._queue)
            self._queue.clear()
            if self._current is not None:
                self._cancelled.add(self._current.job_id)
            self._cancelled.update(entry.job_id for entry in dropped)
            self._wake.notify_all()
        for entry in dropped:
            self._emit("cancelled", entry.job_id, entry.title, "cancelled")

    def close(self, timeout: float | None = 5.0) -> bool:
        """Stop and wait. Returns False if the worker ignored the stop request."""
        self.stop()
        with self._lock:
            self._closed = True
            thread = self._thread
        if thread is None or thread is threading.current_thread():
            return True
        thread.join(timeout)
        return not thread.is_alive()

    def status(self) -> LaneStatus:
        with self._lock:
            current = self._current
            return LaneStatus(
                session_id=self.session_id,
                running=current.job_id if current else None,
                running_title=current.title if current else "",
                progress=self._current_progress if current else 0.0,
                queued=len(self._queue),
                done=self._done,
                failed=self._failed,
                closed=self._closed,
                next_title=self._queue[0].title if self._queue else "",
                queued_titles=tuple(entry.title for entry in self._queue),
            )

    def pending(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(entry.job_id for entry in self._queue)

    @property
    def busy(self) -> bool:
        return self.status().busy

    @property
    def worker_alive(self) -> bool:
        """True while the on-demand worker thread exists."""
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    # -- worker ---------------------------------------------------------
    def _emit(self, kind: str, job_id: str, title: str, state: str,
              message: str = "", progress: float = 0.0) -> None:
        sink = self._on_event
        if sink is None:
            return
        try:
            sink(LaneEvent(kind, self.session_id, job_id, title, state, message, progress))
        except Exception:
            # A dead listener must never take the queue down with it.
            pass

    def _take(self) -> _Entry | None:
        with self._lock:
            while not self._queue and not self._stopped and not self._closed:
                self._wake.wait()
            if self._stopped or self._closed or not self._queue:
                self._thread = None
                return None
            entry = self._queue.pop(0)
            self._current = entry
            self._current_progress = 0.0
            return entry

    def _cancelled_flag(self, job_id: str) -> Callable[[], bool]:
        def check() -> bool:
            with self._lock:
                return self._stopped or job_id in self._cancelled
        return check

    def _progress(self, _item_id: str, done: int, total: int) -> None:
        fraction = max(0.0, min(1.0, done / total)) if total else 0.0
        now = time.monotonic()
        with self._lock:
            if fraction not in (0.0, 1.0) and now - self._progress_time < PROGRESS_INTERVAL:
                return
            self._progress_time = now
            self._current_progress = fraction
            entry = self._current
        self._emit("progress", entry.job_id if entry else "", entry.title if entry else "",
                   "running", progress=fraction)

    def _loop(self) -> None:
        while True:
            entry = self._take()
            if entry is None:
                self._emit("idle", "", "", "idle")
                return
            outcome, message = self._execute(entry)
            with self._lock:
                self._current = None
                self._current_progress = 0.0
                if outcome in FINISHED:
                    self._done += 1
                else:
                    self._failed += 1
                idle = not self._queue
                if idle:
                    self._thread = None
            self._emit("finished" if outcome in FINISHED else
                       ("cancelled" if outcome == "cancelled" else "failed"),
                       entry.job_id, entry.title, outcome, message)
            if idle:
                self._emit("idle", "", "", "idle")
                return

    def _execute(self, entry: _Entry) -> tuple[str, str]:
        self._emit("started", entry.job_id, entry.title, "running")
        try:
            outcome = self._runner(
                entry.job_id, self._cancelled_flag(entry.job_id),
                lambda done, total: self._progress(entry.job_id, done, total))
        except Exception as error:  # a runner bug must not strand the queue
            return "failed", str(error) or type(error).__name__
        state = str(outcome or "")
        if state in FINISHED:
            return state, state
        if state == "cancelled":
            return "cancelled", "cancelled"
        return "failed", state or "The job stopped without a result."
