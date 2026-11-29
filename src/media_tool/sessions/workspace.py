"""Session and tab bookkeeping for the multi-window workspace.

This module is UI-free: it decides which tab lives in which window, which
engine sessions a tab holds, and how that arrangement is persisted through the
job store. The Qt layer (`sessions/window.py`) owns widgets, lanes and detach
animation; this layer owns identity and restore order, so it can be tested
without a display.

A tab is a workspace, not an engine. It can hold one session per engine, a
Home page and a running lane per session, so switching from Images to Video
never throws away the Images inputs or stops its job. Tabs themselves are
generic: two tabs can both hold Video sessions and run them side by side.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field, replace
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


@dataclass(frozen=True)
class TabState:
    """One tab: its window, strip position and the sessions it holds."""

    id: str
    window: str = MAIN
    position: int = 0
    sessions: tuple[str, ...] = ()
    active: str = ""
    updated: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("A tab needs a non-empty id.")

    @property
    def on_home(self) -> bool:
        return not self.active

    def with_changes(self, **values: Any) -> "TabState":
        return replace(self, **values)

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "TabState":
        raw = row.get("sessions", "[]")
        try:
            decoded = json.loads(raw) if isinstance(raw, str) else raw
        except json.JSONDecodeError:
            decoded = []
        if not isinstance(decoded, (list, tuple)):
            decoded = []
        sessions: list[str] = []
        seen: set[str] = set()
        for entry in decoded:
            if not isinstance(entry, str) or not entry or entry in seen:
                continue
            seen.add(entry)
            sessions.append(entry)
        try:
            position = int(row.get("position", 0))
        except (TypeError, ValueError):
            position = 0
        return cls(
            id=str(row["id"]),
            window=str(row.get("window", "") or MAIN),
            position=max(0, position),
            sessions=tuple(sessions),
            active=str(row.get("active", "") or ""),
            updated=str(row.get("updated", "") or ""),
        )


class Workspace:
    """Open tabs, their sessions, their window assignment and saved order."""

    def __init__(self, store: Any, registry: Any = None):
        self.store = store
        self.registry = registry
        self._sessions: dict[str, SessionState] = {}
        self._tabs: dict[str, TabState] = {}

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
        for tab in self._tabs.values():
            key = tab.window
            if key.startswith("w") and key[1:].isdigit():
                numbers.append(int(key[1:]))
        return f"w{max(numbers) + 1}"

    # -- tabs ------------------------------------------------------------
    def open_tab(self, *, window: str = MAIN, position: int | None = None) -> TabState:
        window = window or MAIN
        if position is None:
            position = max((tab.position for tab in self._tabs.values()
                            if tab.window == window), default=-1) + 1
        tab = TabState(id=new_session_id(), window=window, position=max(0, int(position)))
        self._tabs[tab.id] = tab
        self.save_tab(tab.id)
        return tab

    def tab(self, tab_id: str) -> TabState | None:
        return self._tabs.get(tab_id)

    def tabs(self) -> tuple[TabState, ...]:
        return tuple(sorted(self._tabs.values(),
                            key=lambda item: (item.window, item.position, item.id)))

    def window_tabs(self, window: str) -> tuple[TabState, ...]:
        return tuple(sorted((tab for tab in self._tabs.values() if tab.window == window),
                            key=lambda item: (item.position, item.id)))

    def tab_for_session(self, session_id: str) -> TabState | None:
        for tab in self._tabs.values():
            if session_id in tab.sessions:
                return tab
        return None

    def _resolve_tab(self, key: str) -> TabState:
        tab = self._tabs.get(key)
        if tab is None:
            tab = self.tab_for_session(key)
        if tab is None:
            raise KeyError(key)
        return tab

    # -- lifecycle -------------------------------------------------------
    def open(self, engine_id: str, *, inputs: Iterable[str] = (),
             settings: Mapping[str, Any] | None = None, title: str = "",
             window: str = MAIN, session_id: str = "", tab: str = "") -> SessionState:
        if not engine_id:
            raise ValueError("Choose an engine before opening a session.")
        tab_state = self._tabs.get(tab) if tab else None
        if tab_state is None:
            tab_state = self.open_tab(window=window)
        if session_id and session_id in self._sessions:
            raise ValueError("That session id is already open.")
        if any(self._sessions.get(item) is not None
               and self._sessions[item].engine_id == engine_id
               for item in tab_state.sessions):
            raise ValueError("This tab already has a session for that engine.")
        session = SessionState(
            id=session_id or new_session_id(),
            engine_id=engine_id,
            title=title or self.next_title(engine_id),
            tab=tab_state.id,
            inputs=tuple(str(path) for path in inputs),
            settings=dict(settings or {}),
            window=tab_state.window,
            position=len(self._sessions),
        )
        self._sessions[session.id] = session
        self._tabs[tab_state.id] = tab_state.with_changes(
            sessions=tab_state.sessions + (session.id,), active=session.id)
        self.save(session.id)
        self.save_tab(tab_state.id)
        return session

    def open_paths(self, paths: Iterable[str], *, window: str = MAIN,
                   tab: str = "") -> SessionState:
        """Open one session for a forwarded selection."""
        entries = tuple(str(path) for path in paths if str(path).strip())
        engine_id = engine_for_paths(entries)
        return self.open(engine_id, inputs=entries, window=window, tab=tab)

    def get(self, session_id: str) -> SessionState | None:
        return self._sessions.get(session_id)

    def sessions(self) -> tuple[SessionState, ...]:
        ordered: list[SessionState] = []
        for tab in self.tabs():
            for session_id in tab.sessions:
                session = self._sessions.get(session_id)
                if session is not None:
                    ordered.append(session)
        return tuple(ordered)

    def sessions_for_tab(self, tab_id: str) -> tuple[SessionState, ...]:
        tab = self._tabs.get(tab_id)
        if tab is None:
            return ()
        return tuple(self._sessions[session_id] for session_id in tab.sessions
                     if session_id in self._sessions)

    def window_sessions(self, window: str) -> tuple[SessionState, ...]:
        return tuple(session for tab in self.window_tabs(window)
                     for session in self.sessions_for_tab(tab.id))

    def windows(self) -> tuple[str, ...]:
        keys: list[str] = []
        for tab in self.tabs():
            if tab.window not in keys:
                keys.append(tab.window)
        return tuple(keys)

    def activate(self, tab_id: str, session_id: str) -> TabState:
        tab = self._tabs[tab_id]
        if session_id not in tab.sessions:
            raise KeyError(session_id)
        self._tabs[tab_id] = tab.with_changes(active=session_id)
        self.save_tab(tab_id)
        return self._tabs[tab_id]

    def home(self, tab_id: str) -> TabState:
        tab = self._tabs[tab_id]
        self._tabs[tab_id] = tab.with_changes(active="")
        self.save_tab(tab_id)
        return self._tabs[tab_id]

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
        """Forget one session. Its jobs keep their rows and keep running."""
        session = self._sessions.pop(session_id, None)
        if session is None:
            return None
        for tab in list(self._tabs.values()):
            if session_id in tab.sessions:
                remaining = tuple(item for item in tab.sessions if item != session_id)
                active = tab.active if tab.active != session_id else ""
                self._tabs[tab.id] = tab.with_changes(sessions=remaining, active=active)
                self.save_tab(tab.id)
                break
        self.store.delete_session(session_id)
        return session

    def close_tab(self, tab_id: str) -> TabState | None:
        """Forget a tab and every session it holds."""
        tab = self._tabs.pop(tab_id, None)
        if tab is None:
            return None
        for session_id in tab.sessions:
            self._sessions.pop(session_id, None)
            self.store.delete_session(session_id)
        self.store.delete_tab(tab_id)
        return tab

    def keep(self, session_id: str) -> SessionState | None:
        """Persist a session as closed-for-now without forgetting it.

        Used when the app quits: the tab should return next launch, but the
        window that showed it is going away.
        """
        session = self._sessions.get(session_id)
        if session is not None:
            self.save(session_id)
            tab = self.tab_for_session(session_id)
            if tab is not None:
                self.save_tab(tab.id)
        return session

    def detach(self, key: str) -> str:
        """Give a tab its own window key and return it."""
        tab = self._resolve_tab(key)
        if tab.window != MAIN:
            return tab.window
        window = self.next_window()
        self.attach(tab.id, window)
        return window

    def attach(self, key: str, window: str = MAIN) -> None:
        tab = self._resolve_tab(key)
        window = window or MAIN
        self._tabs[tab.id] = tab.with_changes(window=window)
        for session_id in tab.sessions:
            session = self._sessions.get(session_id)
            if session is not None:
                self._sessions[session_id] = session.with_changes(window=window)
                self.save(session_id)
        self.save_tab(tab.id)

    def move(self, key: str, direction: int) -> int:
        """Reorder a tab within its window; returns the new index."""
        tab = self._resolve_tab(key)
        ordered = list(self.window_tabs(tab.window))
        ids = [item.id for item in ordered]
        index = ids.index(tab.id)
        target = max(0, min(len(ordered) - 1, index + direction))
        if target == index:
            return index
        moving = ordered.pop(index)
        ordered.insert(target, moving)
        for position, item in enumerate(ordered):
            self._tabs[item.id] = item.with_changes(position=position)
        self.save_tabs()
        return target

    # -- persistence -----------------------------------------------------
    def save(self, session_id: str) -> None:
        session = self._sessions.get(session_id)
        if session is None:
            return
        record = self.store.save_session(
            session.id, session.engine_id, session.title, session.state_json(),
            session.window, session.position, session.tab,
        )
        return record

    def save_tab(self, tab_id: str) -> None:
        tab = self._tabs.get(tab_id)
        if tab is None:
            return
        self.store.save_tab(tab.id, tab.window, tab.position, tab.sessions, tab.active)

    def save_tabs(self) -> None:
        for tab in self._tabs.values():
            self.save_tab(tab.id)

    def save_all(self) -> None:
        self.save_tabs()
        for session in self.sessions():
            self.save(session.id)

    def restore(self) -> tuple[SessionState, ...]:
        """Load saved tabs and sessions, dropping unknown engines and duplicates."""
        try:
            rows = self.store.sessions()
            tab_rows = self.store.tabs()
        except Exception:
            return ()
        known = set(ENGINE_ORDER)
        if self.registry is not None:
            known.update(record.id for record in self.registry.records())

        sessions: dict[str, SessionState] = {}
        ordered: list[str] = []
        for session in restore(rows):
            if session.engine_id not in known or session.id in sessions:
                continue
            sessions[session.id] = session
            ordered.append(session.id)

        tabs: dict[str, TabState] = {}
        claimed: set[str] = set()
        for row in tab_rows:
            try:
                tab = TabState.from_row(row)
            except (KeyError, TypeError, ValueError):
                continue
            if tab.id in tabs:
                continue
            members = tuple(session_id for session_id in tab.sessions
                            if session_id in sessions and session_id not in claimed)
            active = tab.active if tab.active in members else ""
            tab = tab.with_changes(sessions=members, active=active)
            tabs[tab.id] = tab
            claimed.update(members)

        # History from before tabs existed: give every orphan session its own
        # tab. Writing the synthesized tab back keeps the arrangement stable on
        # the next launch.
        next_position = max((tab.position for tab in tabs.values()), default=-1) + 1
        for session_id in ordered:
            if session_id in claimed:
                continue
            session = sessions[session_id]
            tab = TabState(id=f"t{session_id}", window=session.window or MAIN,
                           position=next_position, sessions=(session_id,),
                           active=session_id)
            next_position += 1
            tabs[tab.id] = tab
            self.store.save_tab(tab.id, tab.window, tab.position, tab.sessions, tab.active)
            session = session.with_changes(tab=tab.id)
            sessions[session_id] = session
            self.store.save_session(session.id, session.engine_id, session.title,
                                    session.state_json(), session.window,
                                    session.position, tab.id)

        self._sessions = sessions
        self._tabs = tabs
        self._normalize_positions()
        for tab in self._tabs.values():
            for session_id in tab.sessions:
                session = self._sessions.get(session_id)
                if session is None:
                    continue
                if session.tab != tab.id or session.window != tab.window:
                    self._sessions[session_id] = session.with_changes(
                        tab=tab.id, window=tab.window)
        return self.sessions()

    def restore_tabs(self) -> tuple[TabState, ...]:
        """Load state and return the tabs in strip order."""
        self.restore()
        return self.tabs()

    def _normalize_positions(self) -> None:
        for window in self.windows():
            for position, tab in enumerate(self.window_tabs(window)):
                if tab.position != position:
                    self._tabs[tab.id] = tab.with_changes(position=position)

    def forget_missing(self, session_ids: Iterable[str]) -> None:
        """Delete saved rows for sessions the host no longer shows."""
        keep = set(session_ids)
        for row in self.store.sessions():
            if row["id"] not in keep:
                self.store.delete_session(row["id"])
        for tab in list(self._tabs.values()):
            remaining = tuple(item for item in tab.sessions if item in keep)
            if remaining != tab.sessions:
                self._tabs[tab.id] = tab.with_changes(
                    sessions=remaining,
                    active=tab.active if tab.active in remaining else "")
                self.save_tab(tab.id)
