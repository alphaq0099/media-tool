"""JSON Lines bridge for script engines.

A script engine is a normal executable that speaks one JSON object per line on
stdin/stdout. The host supervises one child per planning call, one per run, or
one long-lived child for a watcher. No secrets are passed on the command line or
through the environment: they are written to stdin after the child is running.

The bridge is deliberately stdlib-only and free of Qt. Planning and running call
it from worker threads; the watcher keeps its own reader thread. A reader uses a
short queue timeout only while a job is active, so cancellation is noticed
between messages; nothing runs while the app is idle.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from collections import deque
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from .. import private_values
from ..core.contracts import (
    EngineCancelled,
    EngineError,
    FileRecord,
    Issue,
    ItemResult,
    Plan,
    PlanItem,
    Severity,
)
from .registry import EngineRecord, load_manifest
from .schema import secret_names, settings_with_defaults, validate_specs

STOP_GRACE = 3.0
READ_TICK = 0.25
STDERR_LINES = 40


class BridgeError(EngineError):
    """The child process exited, misbehaved or sent an unusable message."""


_EOF = object()


def _looks_like_handle(value: str) -> bool:
    return len(value) == 32 and all(character in "0123456789abcdef" for character in value)


def resolve_secret(value: Any) -> str:
    """Turn a stored handle into the password for this child only.

    A freshly typed password may still be in memory (the form remembers it and
    then stores the handle). A handle that was saved in an earlier launch and is
    no longer in this process is a clear error rather than an empty password.
    """
    if not isinstance(value, str) or not value:
        return ""
    try:
        return private_values.resolve(value)
    except ValueError:
        if _looks_like_handle(value):
            raise BridgeError(
                "Re-enter the password for this engine: the saved handle is not "
                "available in this session.")
        return value


def split_secrets(record: Any, settings: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """Separate public settings from passwords that must travel over stdin."""
    merged = settings_with_defaults(record, settings)
    secrets = {name: resolve_secret(merged.get(name)) for name in secret_names(record)}
    public = {name: value for name, value in merged.items()
              if name not in secrets}
    return public, {name: value for name, value in secrets.items() if value}


def _entry_path(record: EngineRecord) -> Path:
    path = record.entry_path
    if path is None or not path.is_file():
        raise BridgeError(f"'{record.id}' has no runnable script at {record.entry}.")
    return path


def interpreter_command(record: EngineRecord) -> list[str]:
    """The platform command that runs this script, without any user data."""
    path = _entry_path(record)
    suffix = path.suffix.casefold()
    if suffix == ".py":
        # A frozen build cannot re-enter Python through sys.executable.
        python = "python" if getattr(sys, "frozen", False) else sys.executable
        return [python, "-u", str(path)]
    if suffix == ".ps1":
        return [
            "powershell.exe", "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-File", str(path),
        ]
    if suffix in (".cmd", ".bat"):
        return ["cmd.exe", "/c", str(path)]
    if suffix == ".js":
        return ["node", str(path)]
    return [str(path)]


class _Child:
    """One supervised child process and its stdout/stderr readers."""

    def __init__(self, record: EngineRecord):
        self.record = record
        command = interpreter_command(record)
        environment = dict(os.environ)
        environment["PYTHONIOENCODING"] = "utf-8"
        environment["PYTHONUNBUFFERED"] = "1"
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self.process = subprocess.Popen(
                command,
                cwd=str(record.root),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=environment,
                creationflags=flags,
            )
        except OSError as error:
            raise BridgeError(f"Cannot start '{record.id}': {error}") from error

        self._write_lock = threading.Lock()
        self._inbox: queue.Queue[Any] = queue.Queue(maxsize=1024)
        self._stderr: deque[str] = deque(maxlen=STDERR_LINES)
        self._closed = False
        try:
            from ..process_tree import ProcessTree

            self._tree = ProcessTree(self.process)
        except Exception:
            # The job object is a best-effort kill-on-close guard. A child that
            # still runs is stopped by terminate() below on every normal path.
            self._tree = None

        self._reader = threading.Thread(
            target=self._read_stdout, name=f"bridge-{record.id}", daemon=True)
        self._errors = threading.Thread(
            target=self._read_stderr, name=f"bridge-{record.id}-err", daemon=True)
        self._reader.start()
        self._errors.start()

    # -- IO --------------------------------------------------------------
    def send(self, message: Mapping[str, Any]) -> None:
        if self._closed or self.process.stdin is None:
            raise BridgeError(f"'{self.record.id}' has stopped.")
        try:
            with self._write_lock:
                self.process.stdin.write(json.dumps(dict(message), ensure_ascii=False) + "\n")
                self.process.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as error:
            raise BridgeError(
                f"'{self.record.id}' stopped reading input: {_stderr_tail(self._stderr)}"
            ) from error

    def receive(self, cancelled: Callable[[], bool] | None = None) -> Any:
        """Next parsed message, ``_EOF`` when stdout closes. Checks cancellation."""
        while True:
            if cancelled is not None and cancelled():
                raise EngineCancelled("Cancelled.")
            try:
                item = self._inbox.get(timeout=READ_TICK)
            except queue.Empty:
                continue
            if item is _EOF:
                return _EOF
            if isinstance(item, BridgeError):
                raise item
            return item

    def _put_inbox(self, item: Any) -> None:
        try:
            self._inbox.put(item, timeout=0.5)
        except queue.Full:
            # Drop the oldest non-terminal message so a noisy child cannot wedge or OOM.
            try:
                self._inbox.get_nowait()
            except queue.Empty:
                pass
            try:
                self._inbox.put_nowait(item)
            except queue.Full:
                pass

    def _read_stdout(self) -> None:
        stream = self.process.stdout
        if stream is None:
            self._put_inbox(_EOF)
            return
        try:
            for line in stream:
                text = line.strip()
                if not text:
                    continue
                try:
                    message = json.loads(text)
                except json.JSONDecodeError:
                    self._put_inbox(BridgeError(
                        f"'{self.record.id}' wrote a line that is not JSON: {text[:120]}"))
                    continue
                if not isinstance(message, dict):
                    self._put_inbox(BridgeError(
                        f"'{self.record.id}' sent a message that is not an object."))
                    continue
                self._put_inbox(message)
        except (OSError, ValueError):
            pass
        finally:
            self._put_inbox(_EOF)

    def _read_stderr(self) -> None:
        stream = self.process.stderr
        if stream is None:
            return
        try:
            for line in stream:
                self._stderr.append(line.rstrip())
        except (OSError, ValueError):
            return

    # -- lifecycle -------------------------------------------------------
    def stop(self) -> None:
        if self._closed:
            return
        def _send_stop() -> None:
            try:
                self.send({"type": "stop"})
            except BridgeError:
                pass
        if self.process.poll() is None:
            sender = threading.Thread(target=_send_stop, daemon=True)
            sender.start()
            sender.join(timeout=0.5)
        try:
            self.process.wait(timeout=STOP_GRACE)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                self.process.kill()
                try:
                    self.process.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
        self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            try:
                if stream is not None:
                    stream.close()
            except (OSError, ValueError):
                pass
        if self._tree is not None:
            try:
                self._tree.close()
            except Exception:
                pass
        if self.process.poll() is None:
            try:
                self.process.kill()
            except OSError:
                pass


def _stderr_tail(lines: Iterable[str]) -> str:
    text = " / ".join(line for line in lines if line)[-400:]
    return text or "no diagnostic output"


def _issue_from_dict(value: Any) -> Issue:
    if not isinstance(value, dict):
        return Issue(str(value), Severity.ERROR)
    try:
        severity = Severity(str(value.get("severity", "error")))
    except ValueError:
        severity = Severity.ERROR
    path = value.get("path")
    return Issue(
        str(value.get("message", "The engine reported an issue.")),
        severity,
        Path(path) if isinstance(path, str) and path else None,
        str(value.get("code", "")),
    )


def _plan_item(value: Any) -> PlanItem:
    if not isinstance(value, dict):
        raise BridgeError("The engine sent a plan item that is not an object.")
    source = value.get("source")
    target = value.get("target")
    if not isinstance(source, str) or not source:
        raise BridgeError("The engine sent a plan item without a source path.")
    if not isinstance(target, str) or not target:
        raise BridgeError(f"The engine sent a plan item for {source} without a target path.")
    data = value.get("data")
    return PlanItem(
        source=Path(source),
        target=Path(target),
        size=int(value.get("size") or 0),
        note=str(value.get("note") or ""),
        data=dict(data) if isinstance(data, dict) else {},
    )


def _dispatch(message: Mapping[str, Any], ctx: Any) -> tuple[str, Any] | None:
    """Handle a non-terminal message. Returns ``(kind, payload)`` for terminal ones."""
    kind = str(message.get("type", ""))
    if kind == "log":
        level = str(message.get("level", "info"))
        text = str(message.get("message", ""))
        if text and hasattr(ctx, "log"):
            ctx.log(level, text)
        return None
    if kind == "progress":
        if hasattr(ctx, "progress"):
            try:
                ctx.progress(int(message.get("done", 0)), int(message.get("total", 0)),
                             str(message.get("label", "")))
            except (TypeError, ValueError):
                pass
        return None
    if kind == "state":
        if hasattr(ctx, "set_state"):
            ctx.set_state(str(message.get("value", "")))
        return None
    if kind == "stats":
        if hasattr(ctx, "set_stats"):
            data = message.get("stats")
            ctx.set_stats(dict(data) if isinstance(data, dict) else {})
        return None
    if kind == "event":
        if hasattr(ctx, "emit"):
            data = message.get("data")
            ctx.emit(str(message.get("event", "event")),
                     dict(data) if isinstance(data, dict) else {})
        return None
    if kind == "ready":
        return None
    if kind in ("planned", "issues", "result"):
        return kind, message
    raise BridgeError(f"The engine sent an unknown message type {kind!r}.")


class ScriptEngine:
    """A batch engine implemented by a script, loaded through the bridge."""

    def __init__(self, record: EngineRecord):
        self.record = record
        self.id = record.id
        self.name = record.name

    # -- validation ------------------------------------------------------
    def validate(self, settings: Mapping[str, Any]) -> Sequence[Issue]:
        issues = validate_specs(self.record, settings)
        if self.record.status != "ready":
            issues.append(Issue(
                f"'{self.record.id}' is {self.record.status}: "
                f"{self.record.diagnostic or 'not available'}", Severity.ERROR))
        return issues

    def _public(self, settings: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
        public, secrets = split_secrets(self.record, settings)
        return public, secrets

    def _start(self, settings: Mapping[str, Any]) -> tuple[_Child, dict[str, Any]]:
        public, secrets = self._public(settings)
        child = _Child(self.record)
        try:
            child.send({"type": "config", "api": 1, "settings": public})
            for name, value in secrets.items():
                child.send({"type": "secret", "name": name, "value": value})
        except BridgeError:
            child.close()
            raise
        return child, public

    # -- planning --------------------------------------------------------
    def plan(self, inputs: Sequence[FileRecord], settings: Mapping[str, Any],
             ctx: Any) -> Plan:
        checks = list(self.validate(settings))
        if any(issue.severity is Severity.ERROR for issue in checks):
            return Plan(issues=tuple(checks))

        child, public = self._start(settings)
        try:
            child.send({
                "type": "plan",
                "inputs": [
                    {
                        "path": str(Path(record.path).resolve()),
                        "size": int(record.size or 0),
                        "media_type": record.media_type,
                        "width": int(record.width or 0),
                        "height": int(record.height or 0),
                        "duration": float(record.duration or 0),
                    }
                    for record in inputs
                ],
                "settings": public,
            })
            while True:
                message = child.receive(ctx.cancelled)
                if message is _EOF:
                    raise BridgeError(
                        f"'{self.record.id}' exited before sending a plan: "
                        f"{_stderr_tail(child._stderr)}")
                terminal = _dispatch(message, ctx)
                if terminal is None:
                    continue
                kind, payload = terminal
                if kind == "issues":
                    raw = payload.get("issues")
                    issues = [_issue_from_dict(item) for item in raw] if isinstance(raw, list) else ()
                    return Plan(issues=tuple(checks) + tuple(issues))
                if kind == "result":
                    raise BridgeError(
                        f"'{self.record.id}' sent a run result while planning.")
                raw_items = payload.get("items")
                items = tuple(_plan_item(item) for item in raw_items) if isinstance(raw_items, list) else ()
                raw_issues = payload.get("issues")
                issues = (tuple(_issue_from_dict(item) for item in raw_issues)
                          if isinstance(raw_issues, list) else ())
                try:
                    estimated = int(payload.get("estimated_bytes") or 0)
                except (TypeError, ValueError):
                    estimated = 0
                return Plan(items=items, issues=tuple(checks) + issues,
                            summary=str(payload.get("summary") or ""),
                            estimated_bytes=estimated)
        finally:
            child.stop()

    # -- running ---------------------------------------------------------
    def run(self, item: PlanItem, ctx: Any) -> ItemResult:
        data = item.data if isinstance(item.data, Mapping) else {}
        settings = data.get("settings") if isinstance(data.get("settings"), Mapping) else {}
        spec = {
            "engine": self.id,
            "manifest": str(self.record.manifest_path),
            "fingerprint": self.record.fingerprint,
            "source": str(item.source),
            "target": str(item.target),
            "settings": dict(settings),
            "data": dict(data),
        }
        return run_spec(
            self.record, spec, ctx.cancelled,
            lambda done, total: ctx.progress(done, total),
            lambda point: ctx.emit("hook", {"point": point}) if hasattr(ctx, "emit") else None,
        )


class _Callbacks:
    """A tiny context for messages that arrive while one item runs."""

    def __init__(self, progress: Callable[[int, int], None] | None,
                 hook: Callable[[str], None] | None):
        self._progress = progress
        self._hook = hook

    def progress(self, done: int, total: int, label: str = "") -> None:
        if self._progress is not None:
            self._progress(done, total)

    def log(self, level: str, message: str) -> None:
        return None

    def emit(self, event: str, data: Mapping[str, Any]) -> None:
        if self._hook is not None and event == "hook":
            point = data.get("point") if isinstance(data, Mapping) else ""
            if isinstance(point, str) and point:
                self._hook(point)


def run_spec(record: EngineRecord, spec: Mapping[str, Any],
             cancelled: Callable[[], bool],
             progress: Callable[[int, int], None] | None = None,
             hook: Callable[[str], None] | None = None) -> ItemResult:
    """Run one frozen script specification from the shared job store."""
    if record.runtime != "script":
        raise BridgeError(f"'{record.id}' is not a script engine.")
    if record.status != "ready":
        raise BridgeError(f"'{record.id}' is {record.status}: {record.diagnostic or 'unavailable'}.")
    pinned = str(spec.get("fingerprint") or "")
    if pinned and record.fingerprint and pinned != record.fingerprint:
        raise BridgeError(
            f"'{record.id}' changed after it was planned. Preview the plan again "
            "to review the new script.")
    source = str(spec.get("source") or "")
    target = str(spec.get("target") or "")
    if not source or not target:
        raise BridgeError("This job item has no source or target path.")

    settings = spec.get("settings") if isinstance(spec.get("settings"), Mapping) else {}
    public, secrets = split_secrets(record, settings)
    callbacks = _Callbacks(progress, hook)
    child = _Child(record)
    try:
        child.send({"type": "config", "api": 1, "settings": public})
        for name, value in secrets.items():
            child.send({"type": "secret", "name": name, "value": value})
        child.send({
            "type": "run",
            "item": {
                "source": source,
                "target": target,
                "size": int(spec.get("size") or 0),
                "note": str(spec.get("note") or ""),
                "data": dict(spec.get("data") or {}) if isinstance(spec.get("data"), Mapping) else {},
            },
            "settings": public,
        })
        while True:
            message = child.receive(cancelled)
            if message is _EOF:
                raise BridgeError(
                    f"'{record.id}' exited before reporting a result: "
                    f"{_stderr_tail(child._stderr)}")
            terminal = _dispatch(message, callbacks)
            if terminal is None:
                continue
            kind, payload = terminal
            if kind == "issues":
                raw = payload.get("issues")
                issues = [_issue_from_dict(item) for item in raw] if isinstance(raw, list) else []
                message_text = "; ".join(issue.message for issue in issues) or "The engine refused this item."
                return ItemResult(False, Path(target), 0, message_text)
            if kind == "planned":
                raise BridgeError(f"'{record.id}' sent a plan while running.")
            ok = bool(payload.get("ok"))
            result_target = payload.get("target")
            try:
                written = int(payload.get("bytes_written") or 0)
            except (TypeError, ValueError):
                written = 0
            return ItemResult(
                ok,
                Path(result_target) if isinstance(result_target, str) and result_target else Path(target),
                written,
                str(payload.get("message") or ("Completed." if ok else "The engine reported a failure.")),
            )
    finally:
        child.stop()


class ScriptWatcher:
    """A long-lived script that pushes events until it is stopped."""

    def __init__(self, record: EngineRecord):
        self.record = record
        self.id = record.id
        self._child: _Child | None = None
        self._reader: threading.Thread | None = None
        self._lock = threading.Lock()
        self._stopping = False

    def validate(self, settings: Mapping[str, Any]) -> Sequence[Issue]:
        issues = validate_specs(self.record, settings)
        if self.record.status != "ready":
            issues.append(Issue(
                f"'{self.record.id}' is {self.record.status}: "
                f"{self.record.diagnostic or 'not available'}", Severity.ERROR))
        return issues

    def start(self, settings: Mapping[str, Any], ctx: Any) -> None:
        with self._lock:
            if self._child is not None:
                raise BridgeError(f"'{self.id}' is already running.")
            public, secrets = split_secrets(self.record, settings)
            child = _Child(self.record)
            self._child = child
            self._stopping = False
            try:
                child.send({"type": "config", "api": 1, "settings": public})
                for name, value in secrets.items():
                    child.send({"type": "secret", "name": name, "value": value})
            except BridgeError:
                self._child = None
                child.close()
                raise
        reader = threading.Thread(
            target=self._read, args=(child, ctx), name=f"watch-{self.id}", daemon=True)
        with self._lock:
            self._reader = reader
            reader.start()
        try:
            ctx.set_state("watching")
        except Exception:
            pass

    def _read(self, child: _Child, ctx: Any) -> None:
        try:
            while True:
                if self._stopping or ctx.cancelled():
                    break
                message = child.receive(ctx.cancelled)
                if message is _EOF:
                    break
                try:
                    _dispatch(message, ctx)
                except BridgeError as error:
                    try:
                        ctx.log("error", str(error))
                    except Exception:
                        pass
                    break
        except EngineCancelled:
            pass
        finally:
            with self._lock:
                still_active = self._child is child
                if still_active:
                    self._child = None
                    self._reader = None
            if still_active:
                child.stop()
            try:
                ctx.set_state("stopped")
            except Exception:
                pass

    def stop(self, ctx: Any = None) -> None:
        with self._lock:
            self._stopping = True
            child = self._child
            self._child = None
            reader = self._reader
            self._reader = None
        if child is not None:
            child.stop()
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=STOP_GRACE + 1.0)
        if ctx is not None:
            try:
                ctx.set_state("stopped")
            except Exception:
                pass


def engine_for_record(record: EngineRecord) -> Any:
    """The bridge object matching a script manifest's kind."""
    if record.runtime != "script":
        raise BridgeError(f"'{record.id}' is not a script engine.")
    if record.kind.value == "watcher":
        return ScriptWatcher(record)
    return ScriptEngine(record)


def record_for_spec(spec: Mapping[str, Any]) -> EngineRecord:
    """Load the manifest a frozen job was planned from."""
    raw = spec.get("manifest")
    if not isinstance(raw, str) or not raw:
        raise BridgeError("This script job does not name its manifest. Preview it again.")
    try:
        return load_manifest(Path(raw))
    except Exception as error:
        raise BridgeError(f"Cannot load the engine manifest: {error}") from error


def run_stored_spec(spec: Mapping[str, Any], cancelled: Callable[[], bool],
                    progress: Callable[[int, int], None] | None = None) -> ItemResult:
    """Entry point used by the shared job store for ``engine:<id>`` jobs."""
    record = record_for_spec(spec)
    engine_id = str(spec.get("engine") or record.id)
    if engine_id != record.id:
        raise BridgeError(
            f"This job was planned for '{engine_id}' but {record.manifest_path} "
            f"declares '{record.id}'.")
    return run_spec(record, spec, cancelled, progress)
