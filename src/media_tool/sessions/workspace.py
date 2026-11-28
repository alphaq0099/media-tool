"""Session bookkeeping for the multi-window workspace.

This module is UI-free: it decides which session lives in which window, gives
tabs stable ids, and persists view state through the job store. The Qt layer
(`sessions/window.py`) owns widgets, lanes and detach animation; this layer
owns identity and restore order, so it can be tested without a display.
"""
from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Iterable, Mapping

from ..domain import category
from .state import SessionState, restore

MAIN = "main"
ENGINE_ORDER = ("images", "video", "audio", "documents", "archives", "folders", "rename")
ENGINE_FOR_KIND = {
    "Image": "images",
    "Video": "video",
    "Audio": "audio",
    "Document": "documents",
    "Archive": "archives",
    "Folder": "folders",
}


def new_session_id() -> str:
    return uuid.uuid4().hex


def engine_for_paths(paths: Iterable[str]) -> str:
    """Best engine for a forwarded selection; never fails.

    A mix of kinds falls back to the first recognised kind, because opening one
    tab with the wrong engine is easier to correct than refusing the launch.
    """
    found: list[str] = []
    for entry in paths:
        kind = "Folder" if Path(entry).is_dir() else category(Path(entry))
        engine = ENGINE_FOR_KIND.get(kind)
        if engine and engine not in found:
            found.append(engine)
    return found[0] if found else "images"


class Workspace:
    """Open sessions, their window assignment and their saved order."""

    def __init__(self, store: Any, registry: Any = None):
        self.store = store
        self.registry = registry
        self._sessions: dict[str, SessionState] = {}

    # -- naming ----------------------------------------------------------
    def engine_name(self, engine_id: str) -> str:
        record = self.registry.get(engine_id) if self.registry is not None else None
        return getattr(record, "name", "") or engine_id.capitalize()

    def next_title(self, engine_id: str) -> str:
        base = self.engine_name(engine_id)
        used = {session.title for session in self._sessions.values() if session.engine_id == engine_id}
        if base not in used:
            return base
        number = 2
        while f"{base} {number}" in used:
            number += 1
        return f"{base} {number}"

    def next_window(self) -> str:
        numbers = [0]
        for session in self._sessions.values():
            key = session.window
            if key.startswith("w") and key[1:].isdigit():
                numbers.append(int(key[1:]))
        return f"w{max(numbers) + 1}"

    # -- lifecycle -------------------------------------------------------
    def open(self, engine_id: str, *, inputs: Iterable[str] = (), settings: Mapping[str, Any] | None = None,
             title: str = "", window: str = MAIN, session_id: str = "") -> SessionState:
        if not engine_id:
            raise ValueError("Choose an engine before opening a session.")
        session = SessionState(
            id=session_id or new_session_id(),
            engine_id=engine_id,
            title=title or self.next_title(engine_id),
            inputs=tuple(str(path) for path in inputs),
            settings=dict(settings or {}),
            window=window or MAIN,
            position=len(self._sessions),
        )
        self._sessions[session.id] = session
        self.save(session.id)
        return session

    def open_paths(self, paths: Iterable[str], *, window: str = MAIN) -> SessionState:
        """Open one session for a forwarded selection."""
        entries = tuple(str(path) for path in paths if str(path).strip())
        engine_id = engine_for_paths(entries)
        return self.open(engine_id, inputs=entries, window=window)

    def get(self, session_id: str) -> SessionState | None:
        return self._sessions.get(session_id)

    def sessions(self) -> tuple[SessionState, ...]:
        return tuple(sorted(self._sessions.values(), key=lambda item: item.position))

    def window_sessions(self, window: str) -> tuple[SessionState, ...]:
        return tuple(session for session in self.sessions() if session.window == window)

    def windows(self) -> tuple[str, ...]:
        keys: list[str] = []
        for session in self.sessions():
            if session.window not in keys:
                keys.append(session.window)
        return tuple(keys)

    def update(self, session_id: str, *, save: bool = True, **changes: Any) -> SessionState:
        session = self._sessions.get(session_id)
        if session is None:
            raise KeyError(session_id)
        session = session.with_changes(**changes)
        self._sessions[session_id] = session
        if save:
            self.save(session_id)
        return session

    def close(self, session_id: str) -> SessionState | None:
        """Forget a session. Its jobs keep their rows and keep running."""
        session = self._sessions.pop(session_id, None)
        if session is not None:
            self.store.delete_session(session_id)
        return session

    def keep(self, session_id: str) -> SessionState | None:
        """Persist a session as closed-for-now without forgetting it.

        Used when the app quits: the tab should return next launch, but the
        window that showed it is going away.
        """
        session = self._sessions.get(session_id)
        if session is not None:
            self.save(session_id)
        return session

    def detach(self, session_id: str) -> str:
        """Give a session its own window key and return it."""
        session = self._sessions.get(session_id)
        if session is None:
            raise KeyError(session_id)
        if session.window != MAIN:
            return session.window
        window = self.next_window()
        self.update(session_id, window=window)
        return window

    def attach(self, session_id: str, window: str = MAIN) -> None:
        self.update(session_id, window=window or MAIN)

    def move(self, session_id: str, direction: int) -> int:
        """Reorder within the whole tab list; returns the new index."""
        ordered = list(self.sessions())
        ids = [session.id for session in ordered]
        if session_id not in ids:
            raise KeyError(session_id)
        index = ids.index(session_id)
        target = max(0, min(len(ids) - 1, index + direction))
        if target == index:
            return index
        moving = ordered.pop(index)
        ordered.insert(target, moving)
        for position, session in enumerate(ordered):
            self._sessions[session.id] = session.with_changes(position=position)
        self.save_all()
        return target

    # -- persistence -----------------------------------------------------
    def save(self, session_id: str) -> None:
        session = self._sessions.get(session_id)
        if session is None:
            return
        record = self.store.save_session(
            session.id, session.engine_id, session.title, session.state_json(),
            session.window, session.position,
        )
        return record

    def save_all(self) -> None:
        for session in self.sessions():
            self.save(session.id)

    def restore(self) -> tuple[SessionState, ...]:
        """Load saved sessions, dropping unknown engines and duplicates."""
        try:
            rows = self.store.sessions()
        except Exception:
            return ()
        known = set()
        for engine_id in ENGINE_ORDER:
            known.add(engine_id)
        if self.registry is not None:
            known.update(record.id for record in self.registry.records())
        restored = []
        for session in restore(rows):
            if session.engine_id not in known:
                continue
            if session.id in self._sessions:
                continue
            restored.append(session)
        for position, session in enumerate(restored):
            self._sessions[session.id] = session.with_changes(position=position)
        return tuple(restored)

    def forget_missing(self, session_ids: Iterable[str]) -> None:
        """Delete saved rows for sessions the host no longer shows."""
        keep = set(session_ids)
        for row in self.store.sessions():
            if row["id"] not in keep:
                self.store.delete_session(row["id"])
