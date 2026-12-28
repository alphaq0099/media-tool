"""Live Archive: a native watcher that archives settled files.

The engine owns no thread of its own. It validates the settings, builds one
``LiveArchiveService`` on ``start`` and drops it on ``stop``, so a tab that is
not watching costs exactly nothing. Pause is a service state, not a second
process: the OS watcher stays attached and the settle queue keeps filling, but
the worker does not archive until ``resume`` is called.
"""
from __future__ import annotations

import math
import os
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from ....core.contracts import EngineError, Issue, Severity
from ....engines.schema import settings_with_defaults, validate_specs
from ....planning import validate_name
from .service import Journal, LiveArchiveService, supports_watching

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def _norm(path: Path) -> str:
    try:
        path = path.resolve()
    except (OSError, ValueError):
        pass
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def _inside(child: Path, parent: Path) -> bool:
    """True when ``child`` is ``parent`` or lives below it."""
    try:
        child_text = _norm(child)
        parent_text = _norm(parent)
    except (OSError, ValueError):
        return False
    if child_text == parent_text:
        return True
    return child_text.startswith(parent_text.rstrip(os.sep) + os.sep)


class LiveArchiveEngine:
    id = "live_archive"

    def __init__(self, record: Any = None):
        self.record = record
        self.title = getattr(record, "name", "Live Archive")
        self._service: LiveArchiveService | None = None
        self._last: dict[str, Any] = {}
        self._last_recent: tuple[dict[str, Any], ...] = ()

    # -- validation ------------------------------------------------------
    def validate(self, settings: Mapping[str, Any]) -> Sequence[Issue]:
        values = settings_with_defaults(self.record, settings)
        issues = list(validate_specs(self.record, values))

        watch = Path(str(values.get("watch_folder") or ""))
        destination = Path(str(values.get("destination") or ""))
        if not str(watch).strip():
            issues.append(Issue("Choose the folder to watch.", Severity.ERROR))
        elif not watch.is_dir():
            issues.append(Issue(f"The watched folder is missing: {watch}", Severity.ERROR))
        if not str(destination).strip():
            issues.append(Issue("Choose where archives are written.", Severity.ERROR))
        elif not destination.is_dir():
            issues.append(Issue(f"The destination folder is missing: {destination}", Severity.ERROR))
        if (str(watch).strip() and str(destination).strip()
                and watch.is_dir() and destination.is_dir()
                and _inside(destination, watch) and _inside(watch, destination)):
            # A subfolder is safe: the watcher only looks at files directly in
            # the watched folder, so it never sees archives written below it.
            # The folder itself is not, because every new archive would arrive
            # as a top-level file and be archived again.
            issues.append(Issue(
                "The destination cannot be the watched folder itself: every "
                "archive would arrive as a new file and be archived again. "
                "Choose a subfolder or another folder.",
                Severity.ERROR))

        fmt = str(values.get("archive_format") or "zip")
        encrypting = bool(values.get("archive_encrypt"))
        if fmt not in ("zip", "cbz", "7z"):
            issues.append(Issue("Choose ZIP, 7z or CBZ.", Severity.ERROR))
        if fmt == "cbz" and (encrypting or values.get("password")):
            issues.append(Issue(
                "CBZ does not support encryption. Choose ZIP or 7z.", Severity.ERROR))
        if encrypting and not values.get("password"):
            issues.append(Issue(
                "Enter an archive password before watching.", Severity.ERROR))
        if fmt == "7z" or encrypting or values.get("password"):
            from ....tool_paths import resolve_tool

            if resolve_tool("7z") is None:
                issues.append(Issue(
                    "7-Zip is required for 7z and encrypted archives. Install "
                    "7-Zip or choose an unencrypted ZIP.", Severity.ERROR))
        try:
            level = int(values.get("archive_level", 0))
        except (TypeError, ValueError):
            level = -1
        if level not in (0, 1, 6, 9):
            issues.append(Issue("Choose a compression level: 0, 1, 6 or 9.", Severity.ERROR))

        raw_name = str(values.get("archive_name") or "Inbox").strip() or "Inbox"
        if ("/" in raw_name or "\\" in raw_name or raw_name in (".", "..")
                or Path(raw_name).is_absolute()):
            issues.append(Issue(
                "Archive name must be a plain filename without folders.",
                Severity.ERROR))
        else:
            name_error = validate_name(raw_name)
            if name_error:
                issues.append(Issue(f"Invalid archive name: {name_error}",
                                    Severity.ERROR))

        try:
            settle = float(values.get("settle_seconds") if values.get("settle_seconds") is not None else 2)
            if not math.isfinite(settle) or settle < 0:
                issues.append(Issue("The settle window must be a non-negative finite number.", Severity.ERROR))
        except (TypeError, ValueError):
            issues.append(Issue("The settle window must be a number.", Severity.ERROR))
        try:
            limit_mb = float(values.get("limit_mb") if values.get("limit_mb") is not None else 0)
            if not math.isfinite(limit_mb) or limit_mb < 0:
                issues.append(Issue("The size limit must be a non-negative finite number.", Severity.ERROR))
        except (TypeError, ValueError):
            issues.append(Issue("The size limit must be a number.", Severity.ERROR))

        if not supports_watching():
            issues.append(Issue(
                "Live Archive needs Windows or Linux in this build.", Severity.ERROR))
        return issues

    # -- lifecycle -------------------------------------------------------
    def start(self, settings: Mapping[str, Any], ctx: Any) -> None:
        if self._service is not None:
            raise EngineError("This Live Archive tab is already running.")
        values = settings_with_defaults(self.record, settings)
        errors = [issue for issue in self.validate(values)
                  if issue.severity is Severity.ERROR]
        if errors:
            raise EngineError(errors[0].message)

        base = Path(getattr(ctx, "temp_dir", Path.cwd()))
        journal_path = getattr(ctx, "journal_path", None)
        if not journal_path:
            label = _SAFE.sub("-", Path(str(values.get("watch_folder"))).name) or "watch"
            journal_path = base / "live-archive" / f"{label}.jsonl"
        service = LiveArchiveService(
            values, ctx, Journal(journal_path),
            skip_existing=bool(values.get("skip_existing", True)))
        self._service = service
        try:
            service.start()
        except Exception:
            self._service = None
            raise

    def pause(self, ctx: Any = None) -> None:
        if self._service is None:
            raise EngineError("Start Live Archive before pausing it.")
        self._service.pause()

    def resume(self, ctx: Any = None) -> None:
        if self._service is None:
            raise EngineError("Start Live Archive before resuming it.")
        self._service.resume()

    def stop(self, ctx: Any = None) -> None:
        service = self._service
        self._service = None
        if service is not None:
            service.stop()
            try:
                self._last_recent = service.journal.recent(100)
            except Exception:
                self._last_recent = ()
            try:
                self._last = service.snapshot()
            except Exception:
                self._last = {}

    # -- read-only snapshot for the screen and Activity strip ------------
    @property
    def service(self) -> LiveArchiveService | None:
        return self._service

    def snapshot(self) -> dict[str, Any]:
        if self._service is None:
            if self._last:
                return dict(self._last)
            return {"state": "stopped", "stats": {}, "pending": 0,
                    "error": "", "paused": False}
        return self._service.snapshot()

    def recent(self, limit: int = 100) -> tuple[dict[str, Any], ...]:
        if self._service is None:
            return self._last_recent[-max(0, int(limit)):]
        return self._service.journal.recent(limit)

    def clear_journal(self) -> None:
        self._last_recent = ()
        if self._service is not None:
            self._service.journal.clear()


def create_engine(record: Any = None) -> LiveArchiveEngine:
    return LiveArchiveEngine(record)
