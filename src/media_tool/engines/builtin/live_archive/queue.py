"""Decide when an arriving file has stopped changing.

A filesystem notification says "something happened", not "the copy finished".
The queue remembers the size and modification time seen with the latest
notification and only releases a path once both have been stable for the
settle window. It is pure and clock-injectable so the settle rules are tested
without waiting in real time or relying on OS event timing.

No thread or timer lives here. The service asks ``next_delay`` how long it may
sleep and is woken by ``offer``; an idle watcher does no work.
"""
from __future__ import annotations

import os
import stat as stat_module
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable


def _default_stat(path: Path) -> os.stat_result:
    return path.lstat()


def _is_regular(info: os.stat_result) -> bool:
    return (stat_module.S_ISREG(info.st_mode)
            and not (getattr(info, "st_file_attributes", 0) & 0x400))


def _key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(path)))


@dataclass
class Pending:
    """One path waiting for its quiet period."""

    path: Path
    size: int
    modified_ns: int
    changed_at: float
    first_seen: float


class SettleQueue:
    """Paths whose size and mtime must stay unchanged for ``settle`` seconds."""

    def __init__(self, settle: float, *, clock: Callable[[], float] = time.monotonic,
                 stat: Callable[[Path], os.stat_result] = _default_stat):
        if settle < 0:
            raise ValueError("The settle window cannot be negative.")
        self._settle = float(settle)
        self._clock = clock
        self._stat = stat
        self._lock = threading.Lock()
        self._items: dict[str, Pending] = {}

    @property
    def settle(self) -> float:
        return self._settle

    def set_settle(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("The settle window cannot be negative.")
        self._settle = float(seconds)

    def offer(self, path: str | Path, now: float | None = None) -> bool:
        """Remember a notification. Returns True when it is a regular file."""
        candidate = Path(path)
        try:
            info = self._stat(candidate)
        except (FileNotFoundError, NotADirectoryError):
            self.forget(candidate)
            return False
        except OSError:
            return False
        if not _is_regular(info):
            return False
        timestamp = self._clock() if now is None else now
        key = _key(candidate)
        signature = (int(info.st_size), int(info.st_mtime_ns))
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                self._items[key] = Pending(candidate, *signature, timestamp, timestamp)
            else:
                entry.path = candidate
                if (entry.size, entry.modified_ns) != signature:
                    entry.size, entry.modified_ns = signature
                    entry.changed_at = timestamp
        return True

    def forget(self, path: str | Path) -> None:
        with self._lock:
            self._items.pop(_key(Path(path)), None)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def ready(self, now: float | None = None) -> list[Path]:
        """Release the paths that have been quiet long enough and still match."""
        timestamp = self._clock() if now is None else now
        with self._lock:
            candidates = list(self._items.items())
        released: list[Path] = []
        for key, entry in candidates:
            if timestamp - entry.changed_at < self._settle:
                continue
            try:
                info = self._stat(entry.path)
            except (FileNotFoundError, NotADirectoryError):
                self.forget(entry.path)
                continue
            except OSError:
                continue
            if not _is_regular(info):
                self.forget(entry.path)
                continue
            signature = (int(info.st_size), int(info.st_mtime_ns))
            with self._lock:
                current = self._items.get(key)
                if current is None or current is not entry:
                    continue
                if (entry.size, entry.modified_ns) != signature:
                    # It changed after the last notification; restart its window.
                    entry.size, entry.modified_ns = signature
                    entry.changed_at = timestamp
                    continue
                self._items.pop(key, None)
            released.append(entry.path)
        return released

    def next_delay(self, now: float | None = None) -> float | None:
        """Seconds until the next path may be released, or None when empty."""
        timestamp = self._clock() if now is None else now
        with self._lock:
            if not self._items:
                return None
            earliest = min(entry.changed_at for entry in self._items.values())
        return max(0.0, earliest + self._settle - timestamp)

    def pending(self) -> tuple[Pending, ...]:
        with self._lock:
            return tuple(self._items.values())

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)

    def offer_all(self, paths: Iterable[str | Path], now: float | None = None) -> None:
        for path in paths:
            self.offer(path, now)
