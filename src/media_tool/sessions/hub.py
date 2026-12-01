"""Activity is a projection over lanes, never a controller.

The strip and the drawer ask this object what is happening. Nothing here queues,
pauses, throttles or sleeps: if three tabs run three jobs, the snapshot says
"3 running" and all three keep their own pace. Removed lanes simply stop being
counted.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Iterable

from .lane import JobLane, LaneStatus


@dataclass(frozen=True)
class ActivityEntry:
    session_id: str
    label: str
    icon: str
    status: LaneStatus
    watcher: Any = None


@dataclass(frozen=True)
class Activity:
    entries: tuple[ActivityEntry, ...] = ()
    running: int = 0
    queued: int = 0
    done: int = 0
    failed: int = 0
    watching: int = 0

    @property
    def busy(self) -> bool:
        return bool(self.running or self.queued or self.watching)

    @property
    def progress(self) -> float:
        """Mean progress of the running lanes; 0 when only queueing."""
        active = [entry.status.progress for entry in self.entries if entry.status.running]
        return sum(active) / len(active) if active else 0.0

    def summary(self) -> str:
        if not self.busy and not (self.done or self.failed):
            return "Nothing running"
        parts = []
        if self.running:
            parts.append(f"{self.running} running")
        if self.watching:
            parts.append(f"{self.watching} watching")
        if self.queued:
            parts.append(f"{self.queued} waiting")
        if self.done:
            parts.append(f"{self.done} done")
        if self.failed:
            parts.append(f"{self.failed} failed")
        return " · ".join(parts)


class ActivityHub:
    """Tracks the lanes the workspace has open, in tab order."""

    def __init__(self) -> None:
        self._entries: dict[str, ActivityEntry] = {}

    def register(self, lane: JobLane, label: str = "", icon: str = "",
                 watcher: Any = None) -> None:
        self._entries[lane.session_id] = ActivityEntry(
            lane.session_id, label or lane.session_id, icon, lane.status(), watcher)

    def attach_watcher(self, session_id: str, watcher: Any) -> None:
        entry = self._entries.get(session_id)
        if entry is not None:
            self._entries[session_id] = replace(entry, watcher=watcher)

    def unregister(self, session_id: str) -> None:
        self._entries.pop(session_id, None)

    def update(self, lane: JobLane, label: str | None = None,
               icon: str | None = None, watcher: Any = None) -> None:
        """Refresh one entry after that lane reported an event."""
        current = self._entries.get(lane.session_id)
        self._entries[lane.session_id] = ActivityEntry(
            lane.session_id,
            current.label if label is None else (label or lane.session_id),
            current.icon if icon is None else icon,
            lane.status(),
            current.watcher if current is not None else watcher,
        )

    def lanes(self) -> Iterable[ActivityEntry]:
        return tuple(self._entries.values())

    def snapshot(self) -> Activity:
        entries = []
        running = queued = done = failed = watching = 0
        for key, entry in self._entries.items():
            status = entry.status
            if entry.watcher is not None:
                live = entry.watcher.status()
                status = replace(
                    status,
                    live_state=live.live_state,
                    live_pending=live.live_pending,
                    live_done=live.live_done,
                    live_failed=live.live_failed,
                    live_skipped=live.live_skipped,
                    live_bytes=live.live_bytes,
                )
            entries.append(ActivityEntry(key, entry.label, entry.icon, status,
                                         entry.watcher))
            running += 1 if status.running else 0
            queued += status.queued
            done += status.done
            failed += status.failed
            watching += 1 if status.live_state in ("watching", "paused") else 0
        return Activity(tuple(entries), running, queued, done, failed, watching)


def summarise(lanes: Iterable[JobLane]) -> Activity:
    """Compute a snapshot for ad-hoc lanes without registering them."""
    hub = ActivityHub()
    for lane in lanes:
        hub.register(lane)
    return hub.snapshot()
