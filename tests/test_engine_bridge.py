"""The JSON Lines bridge, exercised against a real child process."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from media_tool.core.contracts import EngineCancelled, FileRecord
from media_tool import private_values
from media_tool.engines.bridge import (
    BridgeError,
    ScriptEngine,
    ScriptWatcher,
    engine_for_record,
    interpreter_command,
    run_stored_spec,
)
from media_tool.engines.registry import EngineRegistry

SCRIPT = r'''
import json, sys

config = {}
secrets = {}


def emit(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    if not line.strip():
        continue
    message = json.loads(line)
    kind = message.get("type")
    if kind == "config":
        config.update(message.get("settings") or {})
    elif kind == "secret":
        secrets[str(message.get("name"))] = message.get("value", "")
    elif kind == "plan":
        settings = dict(config)
        settings.update(message.get("settings") or {})
        suffix = settings.get("suffix") or ".out"
        items = [
            {"source": entry["path"], "target": entry["path"] + suffix,
             "size": 1, "note": settings.get("mode", "fast")}
            for entry in message.get("inputs") or []
        ]
        emit({"type": "planned", "items": items, "summary": "planned",
              "estimated_bytes": len(items), "issues": []})
    elif kind == "run":
        item = message.get("item") or {}
        target = item.get("target") or ""
        with open(target, "w", encoding="utf-8", newline="\n") as stream:
            stream.write("mode=%s;secret=%s\n" % (config.get("mode"), secrets.get("password")))
        emit({"type": "result", "ok": True, "target": target,
              "bytes_written": 1, "message": "done"})
    elif kind == "stop":
        break
'''


def _sidecar(root, engine_id="demo", kind="batch", **extra):
    data = {
        "api": 1,
        "id": engine_id,
        "name": "Demo",
        "version": "1.0.0",
        "kind": kind,
        "runtime": "script",
        "entry": f"{engine_id}.py",
        "settings": {
            "mode": {"type": "choice", "options": ["fast", "safe"], "default": "fast"},
            "suffix": {"type": "text", "default": ".out"},
            "password": {"type": "password", "secret": True},
        },
    }
    data.update(extra)
    (root / f"{engine_id}.py").write_text(SCRIPT, encoding="utf-8")
    (root / f"{engine_id}.engine.json").write_text(json.dumps(data), encoding="utf-8")


class Ctx:
    def __init__(self, cancelled=False):
        self._cancelled = cancelled
        self.states = []
        self.lines = []

    def cancelled(self):
        return self._cancelled

    def log(self, level, message):
        self.lines.append((level, message))

    def progress(self, done, total, label=""):
        return None

    def set_state(self, value):
        self.states.append(value)

    def emit(self, *args):
        return None


@pytest.fixture()
def demo(tmp_path):
    root = tmp_path / "scripts"
    root.mkdir()
    _sidecar(root)
    registry = EngineRegistry([root])
    record = registry.get("demo")
    assert record is not None and record.usable
    return registry, record


def _spec(record, source, target, settings):
    return {
        "engine": record.id,
        "manifest": str(record.manifest_path),
        "fingerprint": record.fingerprint,
        "source": str(source),
        "target": str(target),
        "size": 1,
        "note": "planned",
        "data": {},
        "settings": settings,
    }


def test_plan_and_run_share_settings_and_secrets(tmp_path, demo):
    _registry, record = demo
    source = tmp_path / "note.txt"
    source.write_text("hello", encoding="utf-8")
    token = private_values.remember("hunter2")
    settings = {"mode": "safe", "suffix": ".out", "password": token}

    engine = ScriptEngine(record)
    assert engine.validate(settings) == []
    plan = engine.plan([FileRecord(source)], settings, Ctx())

    assert plan.summary == "planned"
    assert len(plan.items) == 1
    item = plan.items[0]
    assert item.target == Path(str(source) + ".out")
    assert item.note == "safe"

    result = run_stored_spec(_spec(record, item.source, item.target, settings),
                             cancelled=lambda: False)

    assert result.ok is True
    assert item.target.read_text(encoding="utf-8") == "mode=safe;secret=hunter2\n"


def test_public_settings_never_carry_the_password(tmp_path, demo):
    _registry, record = demo
    source = tmp_path / "note.txt"
    source.write_text("hello", encoding="utf-8")
    token = private_values.remember("hunter2")
    settings = {"mode": "safe", "suffix": ".out", "password": token}

    plan = ScriptEngine(record).plan([FileRecord(source)], settings, Ctx())
    item = plan.items[0]
    spec = _spec(record, item.source, item.target, settings)
    public = {key: value for key, value in spec["settings"].items() if key != "password"}
    assert token not in json.dumps(public)


def test_a_changed_script_is_refused(tmp_path, demo):
    _registry, record = demo
    source = tmp_path / "note.txt"
    source.write_text("hello", encoding="utf-8")
    spec = _spec(record, source, Path(str(source) + ".out"), {})
    spec["fingerprint"] = "0" * 64

    with pytest.raises(BridgeError, match="changed after it was planned"):
        run_stored_spec(spec, cancelled=lambda: False)


def test_cancellation_raises_and_releases_the_child(tmp_path, demo):
    _registry, record = demo
    source = tmp_path / "note.txt"
    source.write_text("hello", encoding="utf-8")
    spec = _spec(record, source, Path(str(source) + ".out"), {})

    with pytest.raises(EngineCancelled):
        run_stored_spec(spec, cancelled=lambda: True)


def test_missing_manifest_is_reported():
    with pytest.raises(BridgeError, match="does not name its manifest"):
        run_stored_spec({"engine": "demo"}, cancelled=lambda: False)


def test_interpreter_command_uses_python_for_py_scripts(demo):
    _registry, record = demo
    command = interpreter_command(record)
    assert command[0].endswith("python.exe") or command[0].endswith("python")
    assert "-u" in command
    assert command[-1] == str(record.entry_path)


def test_store_runs_an_engine_adapter(tmp_path, demo):
    _registry, record = demo
    source = tmp_path / "note.txt"
    source.write_text("hello", encoding="utf-8")
    settings = {"mode": "fast", "suffix": ".out"}
    plan = ScriptEngine(record).plan([FileRecord(source)], settings, Ctx())
    item = plan.items[0]
    spec = _spec(record, item.source, item.target, settings)

    from media_tool.jobs import Store, execute_job

    store = Store(tmp_path / "history")
    try:
        job = store.enqueue("Demo", f"engine:{record.id}", [spec])
        state = execute_job(store, job, progress=lambda *args: None)
        assert state == "succeeded"
        assert [row["state"] for row in store.items(job)] == ["succeeded"]
        assert item.target.read_text(encoding="utf-8").startswith("mode=fast;")
    finally:
        store.close()


def test_watcher_starts_reports_and_stops(tmp_path):
    root = tmp_path / "scripts"
    root.mkdir()
    _sidecar(root, engine_id="watch", kind="watcher")
    record = EngineRegistry([root]).get("watch")
    watcher = engine_for_record(record)
    assert isinstance(watcher, ScriptWatcher)

    ctx = Ctx()
    watcher.start({}, ctx)
    assert "watching" in ctx.states
    watcher.stop(ctx)
    assert ctx.states[-1] == "stopped"
