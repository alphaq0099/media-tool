import hashlib
import json
from pathlib import Path

import pytest

from media_tool.core import (
    EngineKind,
    Issue,
    Plan,
    PlanItem,
    Severity,
    is_batch_engine,
    is_watcher_engine,
)
from media_tool.engines.registry import (
    STATUS_BROKEN,
    STATUS_DISABLED,
    EngineRegistry,
    ManifestError,
    load_manifest,
    manifest_paths,
)


def _manifest(root, engine_id="demo", **overrides):
    folder = root / engine_id
    folder.mkdir(parents=True, exist_ok=True)
    data = {
        "api": 1,
        "id": engine_id,
        "name": "Demo Engine",
        "version": "1.0.0",
        "kind": "batch",
        "runtime": "native",
        "entry": "media_tool.demo",
    }
    data.update(overrides)
    path = folder / "manifest.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _sidecar(root, engine_id="watch", **overrides):
    data = {
        "api": 1,
        "id": engine_id,
        "name": "Watch",
        "version": "1.0.0",
        "kind": "watcher",
        "runtime": "script",
        "entry": "watch.ps1",
    }
    data.update(overrides)
    path = root / f"{engine_id}.engine.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_folder_and_sidecar_are_discovered(tmp_path):
    builtin = tmp_path / "builtin"
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    _manifest(builtin)
    _sidecar(scripts)
    (scripts / "watch.ps1").write_text("Write-Output 'hi'", encoding="utf-8")

    registry = EngineRegistry([builtin, scripts])

    assert {record.id for record in registry.records()} == {"demo", "watch"}
    assert registry.get("demo").kind is EngineKind.BATCH
    assert registry.get("watch").kind is EngineKind.WATCHER
    assert registry.get("watch").fingerprint == hashlib.sha256(
        (scripts / "watch.ps1").read_bytes()
    ).hexdigest()


def test_first_root_wins_on_duplicate_id(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    _manifest(first)
    _manifest(second, name="Second")

    registry = EngineRegistry([first, second])

    assert registry.get("demo").name == "Demo Engine"
    assert registry.get("demo").root == (first / "demo")
    assert len(registry.conflicts) == 1
    assert "duplicate id 'demo'" in registry.conflicts[0]


def test_broken_manifest_is_reported_not_raised(tmp_path):
    folder = tmp_path / "broken"
    folder.mkdir()
    (folder / "manifest.json").write_text("{not json", encoding="utf-8")

    registry = EngineRegistry([tmp_path])

    assert registry.records() == ()
    assert len(registry.problems) == 1
    assert "invalid JSON" in registry.problems[0].message


def test_invalid_kind_is_a_problem_with_best_effort_id(tmp_path):
    _manifest(tmp_path, kind="plugin")

    registry = EngineRegistry([tmp_path])

    assert registry.records() == ()
    assert registry.problems[0].engine_id == "demo"
    assert "unsupported kind" in registry.problems[0].message


def test_disabled_engine_is_kept_but_not_usable(tmp_path):
    _manifest(tmp_path)

    registry = EngineRegistry([tmp_path], disabled=["demo"])

    record = registry.get("demo")
    assert record is not None
    assert record.status == STATUS_DISABLED
    assert record.usable is False


def test_missing_script_entry_is_broken(tmp_path):
    _sidecar(tmp_path)

    registry = EngineRegistry([tmp_path])

    record = registry.get("watch")
    assert record.status == STATUS_BROKEN
    assert "entry not found" in record.diagnostic
    assert record.fingerprint == ""


def test_fingerprint_tracks_script_changes(tmp_path):
    _sidecar(tmp_path)
    script = tmp_path / "watch.ps1"
    script.write_text("one", encoding="utf-8")

    registry = EngineRegistry([tmp_path])
    first = registry.get("watch").fingerprint
    assert first == hashlib.sha256(b"one").hexdigest()

    script.write_text("two", encoding="utf-8")
    registry.reload()

    second = registry.get("watch").fingerprint
    assert second == hashlib.sha256(b"two").hexdigest()
    assert first != second


def test_settings_schema_is_parsed(tmp_path):
    _manifest(
        tmp_path,
        settings={
            "watch_folder": {"type": "folder", "required": True},
            "limit_mb": {"type": "number", "default": 0, "min": 0, "max": 4096},
            "password": {"type": "password", "secret": True},
            "mode": {"type": "choice", "options": ["fast", "safe"]},
        },
    )

    record = load_manifest(tmp_path / "demo" / "manifest.json")

    assert record.settings["watch_folder"].type == "folder"
    assert record.settings["watch_folder"].required is True
    assert record.settings["limit_mb"].minimum == 0
    assert record.settings["limit_mb"].maximum == 4096
    assert record.settings["password"].secret is True
    assert record.settings["mode"].options == ("fast", "safe")


def test_missing_roots_are_skipped(tmp_path):
    registry = EngineRegistry([tmp_path / "nope", tmp_path / "missing"])
    assert registry.records() == ()
    assert registry.problems == ()


def test_unknown_fields_are_ignored(tmp_path):
    _manifest(tmp_path, future={"anything": True})

    record = load_manifest(tmp_path / "demo" / "manifest.json")
    assert record.id == "demo"


def test_manifest_paths_do_not_recurse(tmp_path):
    deep = tmp_path / "one" / "two"
    deep.mkdir(parents=True)
    _manifest(deep, engine_id="deep")

    assert manifest_paths(tmp_path) == []


def test_manifest_rejects_unsupported_api(tmp_path):
    path = _manifest(tmp_path, api=99)
    with pytest.raises(ManifestError, match="unsupported api"):
        load_manifest(path)


def test_protocol_helpers_and_plan_runnable():
    class Batch:
        def validate(self, settings):
            return []

        def plan(self, inputs, settings, ctx):
            return Plan()

        def run(self, item, ctx):
            return None

    assert is_batch_engine(Batch())
    assert not is_watcher_engine(Batch())

    empty = Plan()
    assert empty.runnable is False

    planned = Plan(
        items=(PlanItem(source=Path("a.jpg"), target=Path("a.webp")),),
        issues=(Issue("ok", Severity.INFO),),
    )
    assert planned.runnable is True

    blocked = Plan(
        items=planned.items,
        issues=(Issue("no space", Severity.ERROR),),
    )
    assert blocked.runnable is False
