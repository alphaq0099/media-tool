"""Session view state: what a tab remembers, and nothing it should not.

A session owns the engine id, its inputs, the settings draft, scroll and
selection so a tab can be closed, detached or restored. It never owns job
history: jobs are global rows tagged with ``session_id``, and plans are frozen
into the job store, so a stale preview can never be resumed by accident. The
``plan_summary`` here is a label for the restored tab, not a runnable plan.

Decoding is deliberately tolerant. History files come from older builds and
from other machines; a broken session must be dropped, never crash startup.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from typing import Any, Mapping, Sequence

MAX_TITLE = 120
MAX_INPUTS = 200_000


def _text(value: Any, limit: int = MAX_TITLE) -> str:
    return str(value or "").strip()[:limit]


def _paths(value: Any) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    seen: set[str] = set()
    result: list[str] = []
    for entry in value[:MAX_INPUTS]:
        if not isinstance(entry, str) or not entry.strip():
            continue
        text = entry.strip()
        if text not in seen:
            seen.add(text)
            result.append(text)
    return tuple(result)


def _whole(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class SessionState:
    """One tab's restorable view state."""

    id: str
    engine_id: str
    title: str
    tab: str = ""
    inputs: tuple[str, ...] = ()
    settings: Mapping[str, Any] = field(default_factory=dict)
    plan_summary: str = ""
    scroll: int = 0
    selected: tuple[str, ...] = ()
    window: str = ""
    position: int = 0
    updated: str = ""

    def __post_init__(self) -> None:
        for name, value in (("id", self.id), ("engine_id", self.engine_id)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"A session needs a non-empty {name}.")

    @property
    def label(self) -> str:
        return self.title or self.engine_id

    def with_changes(self, **values: Any) -> "SessionState":
        return replace(self, **values)

    def state_json(self) -> str:
        return json.dumps(
            {
                "inputs": list(self.inputs),
                "settings": dict(self.settings),
                "plan_summary": self.plan_summary,
                "scroll": int(self.scroll),
                "selected": list(self.selected),
            },
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )

    @classmethod
    def from_json(cls, session_id: str, engine_id: str, title: str, raw: Any,
                  window: str = "", position: int = 0, updated: str = "",
                  tab: str = "") -> "SessionState":
        """Build a session from a stored JSON string, tolerating older shapes."""
        data: Mapping[str, Any] = {}
        if isinstance(raw, Mapping):
            data = raw
        elif isinstance(raw, str) and raw.strip():
            try:
                decoded = json.loads(raw)
            except json.JSONDecodeError:
                decoded = {}
            if isinstance(decoded, Mapping):
                data = decoded
        settings = data.get("settings")
        return cls(
            id=str(session_id),
            engine_id=str(engine_id),
            title=_text(title) or str(engine_id),
            tab=_text(tab, 64),
            inputs=_paths(data.get("inputs")),
            settings=dict(settings) if isinstance(settings, Mapping) else {},
            plan_summary=_text(data.get("plan_summary"), 400),
            scroll=_whole(data.get("scroll")),
            selected=_paths(data.get("selected")),
            window=_text(window, 64),
            position=_whole(position),
            updated=_text(updated, 40),
        )

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "SessionState":
        return cls.from_json(
            row["id"], row["engine_id"], row["title"], row.get("state", "{}"),
            window=row.get("window", ""), position=row.get("position", 0),
            updated=row.get("updated", ""), tab=row.get("tab", ""),
        )


def restore(rows: Sequence[Mapping[str, Any]]) -> list[SessionState]:
    """Decode stored rows, skipping any that cannot describe a usable session."""
    result: list[SessionState] = []
    seen: set[str] = set()
    for row in rows:
        try:
            state = SessionState.from_row(row)
        except (KeyError, TypeError, ValueError):
            continue
        if state.id in seen or not state.engine_id.strip():
            continue
        seen.add(state.id)
        result.append(state)
    return result
