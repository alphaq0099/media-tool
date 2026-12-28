"""The watcher service: settle, archive, verify, journal, stop.

One worker thread owns the settle queue and serialises archives; the platform
watcher thread only reports paths. Neither exists before Start and both are
gone after Stop, so an idle Live Archive tab costs nothing.

Archiving is delegated to the existing Archives engine, which already stages,
writes, verifies and commits atomically. A watcher therefore gets the same
safety rules as a manual archive job without a second implementation. Only the
audit trail and the optional source-to-Recycle-Bin step are new.
"""
from __future__ import annotations

import json
import os
import stat
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from ....core.contracts import EngineError
from .events import create_watcher, supports_watching
from .queue import SettleQueue

MAX_JOURNAL_BYTES = 2_000_000
JOURNAL_KEEP = 500
STOP_GRACE = 5.0


class ArchiveError(EngineError):
    """The archive could not be built; the source is left untouched."""


@dataclass(frozen=True)
class ArchiveOutcome:
    ok: bool
    target: Path | None = None
    bytes_written: int = 0
    message: str = ""
    issues: tuple[str, ...] = ()


def _key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(path)))


class Journal:
    """Append-only JSON Lines record of every watcher action.

    The last ``JOURNAL_KEEP`` rows are kept in memory so the screen can repaint
    without touching the disk on every event. The file is rotated once it grows
    past a bounded size, keeping the most recent history without unbounded disk
    use across launches.
    """

    def __init__(self, path: str | Path, *, keep: int = JOURNAL_KEEP):
        self.path = Path(path)
        self._keep = keep
        self._lock = threading.Lock()
        self._rows: list[dict[str, Any]] = []
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._rotate()
            self._rows = self._read_tail()
        except OSError:
            self._rows = []

    def _rotate(self) -> None:
        try:
            if self.path.stat().st_size <= MAX_JOURNAL_BYTES:
                return
        except OSError:
            return
        previous = self.path.with_suffix(self.path.suffix + ".1")
        try:
            os.replace(self.path, previous)
        except OSError:
            try:
                self.path.unlink()
            except OSError:
                pass

    def _read_tail(self) -> list[dict[str, Any]]:
        try:
            lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        rows = []
        for line in lines[-self._keep:]:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                rows.append(row)
        return rows

    def append(self, action: str, source: Path | str, *, target: Path | str | None = None,
               size: int = 0, message: str = "") -> dict[str, Any]:
        row = {
            "at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "action": str(action),
            "source": str(source),
            "target": "" if target is None else str(target),
            "size": int(size or 0),
            "message": str(message or ""),
        }
        with self._lock:
            self._rows.append(row)
            if len(self._rows) > self._keep:
                del self._rows[:-self._keep]
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self._rotate()
                with self.path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            except OSError:
                # The in-memory row is still shown; losing the file is not fatal.
                pass
        return row

    def recent(self, limit: int = 100) -> tuple[dict[str, Any], ...]:
        with self._lock:
            return tuple(self._rows[-max(0, int(limit)):])

    def clear(self) -> None:
        with self._lock:
            self._rows.clear()
            try:
                self.path.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# The default archive action: append to the active archive


def archive_with_appender(sources: Sequence[Path], settings: Mapping[str, Any],
                          temp_dir: Path, cancelled: Callable[[], bool],
                          progress: Callable[[int, int, str], None],
                          *, name: str = "Inbox") -> ArchiveOutcome:
    """Append one settled batch to the active archive and verify the result.

    The archive grows across batches until the rollover size is reached, so a
    file dropped an hour after the first one joins the same archive instead of
    starting another one. A failed append leaves the previous archive intact.
    """
    from .append import append_archive

    try:
        target, size = append_archive(
            sources, settings, temp_dir, cancelled, progress, name=name)
    except Exception as error:
        return ArchiveOutcome(False, message=str(error) or type(error).__name__)
    return ArchiveOutcome(True, target, size, "Appended and verified.")


def default_trash(path: Path) -> str:
    from ....original_cleanup import move_to_trash

    return str(move_to_trash(path))


# ---------------------------------------------------------------------------
# The service


@dataclass
class Stats:
    archived: int = 0
    failed: int = 0
    skipped: int = 0
    bytes: int = 0
    pending: int = 0
    rolls: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "archived": self.archived,
            "failed": self.failed,
            "skipped": self.skipped,
            "bytes": self.bytes,
            "pending": self.pending,
            "rolls": self.rolls,
        }


class LiveArchiveService:
    """Watch one folder, archive settled files, journal every decision."""

    def __init__(self, settings: Mapping[str, Any], ctx: Any, journal: Journal, *,
                 watcher_factory: Callable[..., Any] = create_watcher,
                 archiver: Callable[..., ArchiveOutcome] = archive_with_appender,
                 trash: Callable[[Path], str] | None = default_trash,
                 clock: Callable[[], float] = time.monotonic,
                 queue: SettleQueue | None = None,
                 skip_existing: bool = True):
        self.settings = dict(settings)
        self.ctx = ctx
        self.journal = journal
        self._watcher_factory = watcher_factory
        self._archiver = archiver
        self._trash = trash
        self._clock = clock
        self.watch_folder = Path(str(settings.get("watch_folder") or ""))
        self.destination = Path(str(settings.get("destination") or ""))
        self.keep_originals = bool(settings.get("keep_originals", True))
        self.delete_permanently = bool(settings.get("delete_permanently", False))
        self.limit_bytes = max(0, int(float(settings.get("limit_mb") or 0) * 1_000_000))
        self.archive_name = str(settings.get("archive_name") or "Inbox").strip() or "Inbox"
        self.skip_existing = skip_existing
        self.stats = Stats()
        self._queue = queue or SettleQueue(
            float(settings.get("settle_seconds") or 2), clock=clock)
        # A staged batch waits at most this long for siblings before it is
        # written, so a steady stream cannot delay archiving forever.
        self._flush_grace = max(0.5, float(self._queue.settle))
        self._pending_since: float | None = None
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._flush_lock = threading.Lock()
        self._shutdown = threading.Event()
        self._worker: threading.Thread | None = None
        self._watcher = None
        self._handled: dict[str, tuple[int, int]] = {}
        self._handled_id: dict[str, tuple[int, int, int, int]] = {}
        self._pending: list[Path] = []
        self._pending_bytes = 0
        self._archives: list[dict[str, Any]] = []
        self._paused = False
        self._state = "stopped"
        self._last_error = ""

    # -- lifecycle -------------------------------------------------------
    def start(self) -> None:
        if self._watcher is not None:
            raise ArchiveError("This watcher is already running.")
        if not supports_watching():
            raise ArchiveError("Live Archive needs Windows or Linux in this build.")
        if not self.watch_folder.is_dir():
            raise ArchiveError(f"The watched folder is missing: {self.watch_folder}")
        if not self.destination.is_dir():
            raise ArchiveError(f"The destination folder is missing: {self.destination}")

        if self.skip_existing:
            self._remember_existing()
        try:
            self._watcher = self._watcher_factory(
                self.watch_folder, self._on_add, self._on_remove,
                on_rescan=self._rescan, on_error=self._on_error)
            self._watcher.start()
        except Exception:
            self._watcher = None
            raise
        self._shutdown.clear()
        self._worker = threading.Thread(
            target=self._work, name=f"live-archive-{id(self):x}", daemon=True)
        self._worker.start()
        self._set_state("watching")

    def pause(self) -> None:
        """Keep receiving events, but stop archiving until resumed."""
        if self._watcher is None:
            return
        self._paused = True
        self._set_state("paused")
        self._publish_stats()

    def resume(self) -> None:
        if self._watcher is None:
            raise ArchiveError("Start the watcher before resuming it.")
        self._paused = False
        self._set_state("watching")
        with self._wake:
            self._wake.notify_all()
        self._publish_stats()

    def stop(self) -> None:
        watcher = self._watcher
        worker = self._worker
        self._watcher = None
        self._worker = None
        self._paused = False
        self._shutdown.set()
        if watcher is not None:
            try:
                watcher.stop()
            except Exception:
                pass
            try:
                watcher.join(STOP_GRACE)
            except Exception:
                pass
        with self._wake:
            self._wake.notify_all()
        if worker is not None and worker is not threading.current_thread():
            worker.join(STOP_GRACE)
        self._queue.clear()
        with self._lock:
            self.stats.pending = 0
            self._pending_since = None
            still_alive = worker is not None and worker.is_alive()
            state = self._state
        if not still_alive and state != "error":
            self._set_state("stopped")
        self._publish_stats()

    def join(self, timeout: float = STOP_GRACE) -> bool:
        worker = self._worker
        if worker is None:
            return True
        worker.join(timeout)
        return not worker.is_alive()

    @property
    def state(self) -> str:
        return self._state

    @property
    def last_error(self) -> str:
        return self._last_error

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            name = self._active_archive_name()
            try:
                existing = (self.destination / name).stat().st_size
            except OSError:
                existing = 0
            return {
                "state": self._state,
                "stats": self.stats.as_dict(),
                "pending": len(self._queue) + len(self._pending),
                "error": self._last_error,
                "paused": self._paused,
                "archives": [dict(row) for row in self._archives],
                "current": {
                    "name": name,
                    "bytes": existing + self._pending_bytes,
                    "limit": self.limit_bytes,
                    "files": len(self._pending),
                },
            }

    # -- notifications ---------------------------------------------------
    def _on_add(self, path: Path) -> None:
        if self._shutdown.is_set():
            return
        if self._queue.offer(path):
            self._update_pending()
            with self._wake:
                self._wake.notify_all()

    def _on_remove(self, path: Path) -> None:
        self._queue.forget(path)
        key = _key(path)
        with self._lock:
            self._handled.pop(key, None)
            self._handled_id.pop(key, None)
        self._update_pending()
        with self._wake:
            self._wake.notify_all()

    def _rescan(self) -> None:
        """A buffer overflow means events were lost; re-offer the top level."""
        try:
            with os.scandir(self.watch_folder) as entries:
                for entry in entries:
                    try:
                        if entry.is_file(follow_symlinks=False):
                            self._on_add(Path(entry.path))
                    except OSError:
                        continue
        except OSError as error:
            self._on_error(str(error))

    def _on_error(self, message: str) -> None:
        self._last_error = str(message)
        try:
            self.ctx.log("error", str(message))
            self.ctx.emit("error", {"message": str(message)})
        except Exception:
            pass
        self._set_state("error")
        self._shutdown.set()
        with self._wake:
            self._wake.notify_all()

    def _remember_existing(self) -> None:
        """Treat files already present as history, not as new arrivals."""
        try:
            with os.scandir(self.watch_folder) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                        if entry.is_file(follow_symlinks=False):
                            self._handled[_key(Path(entry.path))] = (
                                int(info.st_size), int(info.st_mtime_ns))
                    except OSError:
                        continue
        except OSError:
            return

    # -- worker ----------------------------------------------------------
    def _work(self) -> None:
        try:
            while not self._shutdown.is_set():
                now = self._clock()
                delay = self._queue.next_delay(now)
                # A staged batch whose grace has run out is due even while new
                # arrivals keep the settle queue busy.
                if self._pending_since is not None and not self._paused:
                    # Never sleep past the grace deadline. Clamped above zero so
                    # an already-due batch cannot spin this loop.
                    due = max(0.01, self._pending_since + self._flush_grace - now)
                    delay = due if delay is None else min(delay, due)
                with self._wake:
                    if self._shutdown.is_set():
                        break
                    if self._paused or delay is None:
                        self._wake.wait()
                    else:
                        # Even a zero delay waits briefly, so a ready path that
                        # cannot be staged yet cannot spin this loop hot.
                        self._wake.wait(max(0.01, delay))
                if self._shutdown.is_set():
                    break
                if self._paused:
                    continue
                for path in self._queue.ready(self._clock()):
                    if self._shutdown.is_set():
                        break
                    self._stage(path)
                    self._update_pending()
                # Flush when the arrivals stop, or when the oldest staged file
                # has waited its grace. Flushing only on an empty queue stranded
                # every file behind a steady stream until Stop drained it.
                if self._pending and (
                        not len(self._queue)
                        or (self._pending_since is not None
                            and self._clock() - self._pending_since >= self._flush_grace)):
                    self._flush()
        finally:
            self._drain()
            self._update_pending()

    def _stage(self, source: Path) -> None:
        """Add one settled file to the current batch.

        The size limit belongs to the active archive, not to a batch: files keep
        joining the same archive until it reaches the limit, and the next batch
        then rolls to the next name.
        """
        try:
            info = source.lstat()
        except OSError:
            return
        if (not stat.S_ISREG(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & 0x400):
            return
        signature = (int(info.st_size), int(info.st_mtime_ns))
        file_id = (int(info.st_dev), int(info.st_ino),
                   int(info.st_size), int(info.st_mtime_ns))
        key = _key(source)
        with self._lock:
            if self._handled.get(key) == signature:
                return
            self._handled[key] = signature
            self._handled_id[key] = file_id
            size = int(info.st_size)
            if not self._pending:
                self._pending_since = self._clock()
            self._pending.append(source)
            self._pending_bytes += size
        self._record("settled", source, size=size,
                     message="Settled; waiting to be archived.")

    def _flush(self, *, allow_cancel: bool = True) -> None:
        """Append the current batch to the active archive and verify the result."""
        if allow_cancel:
            if not self._flush_lock.acquire(blocking=False):
                return
        else:
            self._flush_lock.acquire()
        try:
            with self._lock:
                if not self._pending:
                    self._pending_since = None
                    return
                batch = list(self._pending)
                total = self._pending_bytes
                self._pending.clear()
                self._pending_bytes = 0
                self._pending_since = None
                name = self._active_archive_name()
            cancelled = (self._shutdown.is_set if allow_cancel
                         else (lambda: False))
            outcome = self._archiver(
                tuple(batch), self.settings, self._temp_dir(), cancelled,
                lambda done, total_bytes, label="": self.ctx.progress(
                    done, total_bytes, label),
                name=name)
            if (not outcome.ok and allow_cancel and self._shutdown.is_set()):
                # A stop interrupted the write. Keep the batch for the next run.
                with self._lock:
                    self._pending = batch + self._pending
                    self._pending_bytes += total
                    if self._pending:
                        self._pending_since = self._clock()
                return
            if outcome.ok:
                target = outcome.target
                written = int(outcome.bytes_written or 0)
                with self._lock:
                    entry = next((row for row in self._archives
                                  if row["name"] == name), None)
                    if entry is None:
                        entry = {"name": name, "size": 0, "files": 0, "state": "active"}
                        self._archives.append(entry)
                    entry["size"] = written
                    entry["files"] += len(batch)
                    entry["state"] = ("full"
                                      if self.limit_bytes and written >= self.limit_bytes
                                      else "active")
                    self.stats.archived += len(batch)
                    # The strip shows what the archives hold, not a running sum:
                    # appending rewrites one archive, it does not add a second.
                    self.stats.bytes = sum(row["size"] for row in self._archives)
                    self.stats.rolls = sum(1 for row in self._archives
                                           if row["state"] == "full")
                    rolled = entry["state"] == "full"
                if rolled:
                    self._record(
                        "rollover", batch[0], target=self._active_archive_name(),
                        message=f"{name} reached {self.limit_bytes / 1_000_000:g} MB")
                for source in batch:
                    with self._lock:
                        size = int(self._handled.get(_key(source), (0, 0))[0])
                    self._record("archived", source, target=target, size=size,
                                 message="Verified and appended.")
                    if not self.keep_originals:
                        self._trash_source(source)
            else:
                with self._lock:
                    self.stats.failed += len(batch)
                    for source in batch:
                        # A failure is not final: a later event may retry the file.
                        self._handled.pop(_key(source), None)
                        self._handled_id.pop(_key(source), None)
                for source in batch:
                    self._record("failed", source, message=outcome.message)
            self._publish_stats()
        finally:
            self._flush_lock.release()

    def _drain(self) -> None:
        """Finish a batch before the worker exits unless a shutdown cancelled it."""
        if self._pending and self._state != "error" and not self._shutdown.is_set():
            self._flush(allow_cancel=False)

    def _active_archive_name(self) -> str:
        """The archive that should receive the next batch.

        With no limit the first archive grows forever. With a limit, an archive
        that has reached it is skipped, which is the script's ``Inbox.zip`` →
        ``Inbox1.zip`` rollover.
        """
        fmt = str(self.settings.get("archive_format") or "zip").casefold()
        base = self.archive_name
        suffix = "." + fmt
        if base.casefold().endswith(suffix):
            base = base[: -len(suffix)]
        counter = 0
        while counter < 100_000:
            name = f"{base}{'' if counter == 0 else counter}{suffix}"
            path = self.destination / name
            if os.path.lexists(path):
                try:
                    full = (not path.is_file()
                            or (self.limit_bytes
                                and path.stat().st_size >= self.limit_bytes))
                except OSError:
                    full = False
                if not full:
                    return name
            else:
                return name
            counter += 1
        return f"{base}_{os.getpid()}{suffix}"

    def _trash_source(self, source: Path) -> None:
        permanent = self.delete_permanently
        if self._trash is None and not permanent:
            return
        with self._lock:
            expected_id = self._handled_id.get(_key(source))
        if expected_id is not None:
            try:
                current = source.lstat()
                current_id = (int(current.st_dev), int(current.st_ino),
                              int(current.st_size), int(current.st_mtime_ns))
                is_reg = (stat.S_ISREG(current.st_mode)
                          and not (getattr(current, "st_file_attributes", 0) & 0x400))
            except OSError as error:
                self._record("kept", source,
                             message=f"Archived; the original could not be re-checked: {error}")
                return
            if not is_reg or current_id != expected_id:
                self._record("kept", source,
                             message="Archived; the original changed before cleanup so it was kept.")
                return
        try:
            if permanent:
                from ....original_cleanup import remove_permanently
                remove_permanently(source)
                moved = str(source)
            else:
                moved = self._trash(source)
        except Exception as error:
            self._record("kept", source,
                         message=f"Archived; the original was left in place: {error}")
            return
        if permanent:
            self._record("deleted", source, target=moved,
                         message="Original deleted permanently.")
            return
        self._record("trashed", source, target=moved,
                     message="Original moved to Recycle Bin / Trash.")

    def _temp_dir(self) -> Path:
        return Path(getattr(self.ctx, "temp_dir", self.destination)) / "live-archive"

    # -- state and stats -------------------------------------------------
    def _set_state(self, state: str) -> None:
        self._state = state
        try:
            self.ctx.set_state(state)
        except Exception:
            pass

    def _bump(self, field: str, amount: int = 1) -> None:
        with self._lock:
            if field == "archived":
                self.stats.archived += 1
                self.stats.bytes += max(0, int(amount))
            elif field == "failed":
                self.stats.failed += 1
            elif field == "skipped":
                self.stats.skipped += 1
        self._publish_stats()

    def _update_pending(self) -> None:
        with self._lock:
            self.stats.pending = len(self._queue) + len(self._pending)
        self._publish_stats()

    def _publish_stats(self) -> None:
        with self._lock:
            values = self.stats.as_dict()
        try:
            self.ctx.set_stats(values)
        except Exception:
            pass

    def _record(self, action: str, source: Path, *, target: Path | str | None = None,
                size: int = 0, message: str = "") -> None:
        row = self.journal.append(action, source, target=target, size=size, message=message)
        try:
            self.ctx.emit(action, dict(row))
        except Exception:
            pass
