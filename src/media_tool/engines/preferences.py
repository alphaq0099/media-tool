"""Small JSON store for engine choices that are not session state.

The registry is rebuilt from manifests at startup; what a person changes in the
engine manager (disabled engines, extra roots, per-engine settings for script
engines) has to survive that. QSettings is deliberately not used here: tests
and the CLI run without an application name, and a JSON file next to the job
store keeps the whole workspace in one place.

Writes are atomic and synchronous. The file is only touched from the GUI thread
when the manager saves something, so there is no background watcher and no
polling.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Iterable, Mapping

DEFAULT_NAME = "engines.json"


class EnginePreferences:
    """Disabled ids, extra discovery roots and per-engine drafts."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path is not None else None
        self._disabled: list[str] = []
        self._roots: list[str] = []
        self._settings: dict[str, dict[str, Any]] = {}
        self._seen: dict[str, str] = {}
        self._load()

    # -- loading ---------------------------------------------------------
    def _load(self) -> None:
        if self.path is None or not self.path.is_file():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            # A damaged preferences file must never stop the app from opening.
            return
        if not isinstance(data, dict):
            return
        self._disabled = [str(item) for item in data.get("disabled", [])
                          if isinstance(item, str) and item]
        self._roots = [str(item) for item in data.get("roots", [])
                       if isinstance(item, str) and item]
        raw_settings = data.get("settings", {})
        if isinstance(raw_settings, dict):
            for engine_id, values in raw_settings.items():
                if isinstance(engine_id, str) and isinstance(values, dict):
                    self._settings[engine_id] = dict(values)
        raw_seen = data.get("seen", {})
        if isinstance(raw_seen, dict):
            self._seen = {str(key): str(value) for key, value in raw_seen.items()}

    def _save(self) -> None:
        if self.path is None:
            return
        payload = {
            "version": 1,
            "disabled": list(self._disabled),
            "roots": list(self._roots),
            "settings": self._settings,
            "seen": self._seen,
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(f".{self.path.name}.tmp")
            temporary.write_text(json.dumps(payload, indent=2, sort_keys=True),
                                 encoding="utf-8")
            os.replace(temporary, self.path)
        except OSError:
            # Preferences are a convenience; losing them must not block a run.
            return

    # -- disabled engines ------------------------------------------------
    @property
    def disabled(self) -> tuple[str, ...]:
        return tuple(self._disabled)

    def set_disabled(self, engine_id: str, disabled: bool) -> None:
        values = [item for item in self._disabled if item != engine_id]
        if disabled:
            values.append(engine_id)
        self._disabled = sorted(set(values))
        self._save()

    def is_disabled(self, engine_id: str) -> bool:
        return engine_id in self._disabled

    # -- extra roots -----------------------------------------------------
    @property
    def roots(self) -> tuple[str, ...]:
        return tuple(self._roots)

    def add_root(self, path: str | Path) -> str:
        value = str(Path(path))
        if value not in self._roots:
            self._roots.append(value)
            self._save()
        return value

    def remove_root(self, path: str | Path) -> None:
        value = str(Path(path))
        self._roots = [item for item in self._roots if item != value]
        self._save()

    # -- per-engine drafts -----------------------------------------------
    def settings_for(self, engine_id: str) -> dict[str, Any]:
        return dict(self._settings.get(engine_id, {}))

    def save_settings(self, engine_id: str, values: Mapping[str, Any]) -> None:
        # Only JSON-safe draft values survive; secret handles are strings and
        # passwords themselves are never handed to this store.
        clean: dict[str, Any] = {}
        for key, value in values.items():
            if isinstance(value, (str, int, float, bool)) or value is None:
                clean[str(key)] = value
        self._settings[engine_id] = clean
        self._save()

    # -- script fingerprints ---------------------------------------------
    def fingerprint(self, engine_id: str) -> str:
        return self._seen.get(engine_id, "")

    def note_fingerprint(self, engine_id: str, fingerprint: str) -> None:
        if not fingerprint:
            return
        if self._seen.get(engine_id) == fingerprint:
            return
        self._seen[engine_id] = fingerprint
        self._save()

    def changed_scripts(self, fingerprints: Iterable[tuple[str, str]]) -> tuple[str, ...]:
        """Ids whose script changed since it was last trusted."""
        changed = []
        for engine_id, current in fingerprints:
            previous = self._seen.get(engine_id, "")
            if current and previous and previous != current:
                changed.append(engine_id)
        return tuple(changed)
