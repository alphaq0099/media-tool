"""Activity is a projection over lanes, never a controller.

The strip and the drawer ask this object what is happening. Nothing here queues,
pauses, throttles or sleeps: if three tabs run three jobs, the snapshot says
"3 running" and all three keep their own pace. Removed lanes simply stop being
counted.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .lane import JobLane, LaneStatus


@dataclass(frozen=True)
class ActivityEntry:
    session_id: str
    label: str
    icon: str
    status: LaneStatus


@dataclass(frozen=True)
class Activity:
    entries: tuple[ActivityEntry, ...] = ()
    running: int = 0
    queued: int = 0
    done: int = 0
    failed: int = 0

    @property
    def busy(self) -> bool:
        return bool(self.running or self.queued)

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

    def register(self, lane: JobLane, label: str = "", icon: str = "") -> None:
        self._entries[lane.session_id] = ActivityEntry(
            lane.session_id, label or lane.session_id, icon, lane.status())

    def unregister(self, session_id: str) -> None:
        self._entries.pop(session_id, None)

    def update(self, lane: JobLane, label: str | None = None,
               icon: str | None = None) -> None:
        """Refresh one entry after that lane reported an event."""
        current = self._entries.get(lane.session_id)
        self._entries[lane.session_id] = ActivityEntry(
            lane.session_id,
            current.label if label is None else (label or lane.session_id),
            current.icon if icon is None else icon,
            lane.status(),
        )

    def lanes(self) -> Iterable[ActivityEntry]:
        return tuple(self._entries.values())

    def snapshot(self) -> Activity:
        entries = []
        running = queued = done = failed = 0
        for key, entry in self._entries.items():
            status = entry.status
            entries.append(ActivityEntry(key, entry.label, entry.icon, status))
            running += 1 if status.running else 0
            queued += status.queued
            done += status.done
            failed += status.failed
        return Activity(tuple(entries), running, queued, done, failed)


def summarise(lanes: Iterable[JobLane]) -> Activity:
    """Compute a snapshot for ad-hoc lanes without registering them."""
    hub = ActivityHub()
    for lane in lanes:
        hub.register(lane)
    return hub.snapshot()
