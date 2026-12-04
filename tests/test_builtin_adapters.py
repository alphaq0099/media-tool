"""Contract tests for the built-in engine adapters.

These tests exercise the real planners and runners with disposable files. They
do not need Qt, FFmpeg or PDF tooling: engines that need those tools are checked
at the settings/contract level, while Images, Archives, Rename and Folders run
end to end with the standard library and Pillow. Live Archive is a watcher, so it
is checked for its kind and settings rather than the batch plan/run contract.
"""
from __future__ import annotations

from dataclasses import fields
from pathlib import Path

import pytest

from media_tool.core import (
    EngineCancelled,
    EngineKind,
    FileRecord,
    Severity,
    is_batch_engine,
)
from media_tool.engines import builtin_root, default_registry, load_engine
from media_tool.engines.loader import EngineLoadError
from media_tool.planning import PlanRequest

IDS = {"archives", "audio", "documents", "folders", "images", "rename", "video"}
WATCHERS = {"live_archive"}
PLAN_FIELDS = {field.name for field in fields(PlanRequest)}
FOLDER_FIELDS = {"root", "include_files", "collision", "remove_empty"}


class Ctx:
    def __init__(self, temp: Path, cancelled: bool = False):
        self.temp_dir = Path(temp)
        self.cancelled_flag = cancelled
        self.progress_calls: list[tuple[int, int, str]] = []
        self.events: list[tuple[str, object]] = []

    def cancelled(self) -> bool:
        return self.cancelled_flag

    def progress(self, done: int, total: int, label: str = "") -> None:
        self.progress_calls.append((done, total, label))

    def log(self, level: str, message: str) -> None:
        self.events.append(("log", (level, message)))

    def emit(self, event: str, data: object) -> None:
        self.events.append((event, data))


@pytest.fixture(scope="module")
def records():
    return {record.id: record for record in default_registry().records()}


@pytest.fixture(scope="module")
def engines(records):
    return {engine_id: load_engine(record) for engine_id, record in records.items()}


def make_image(path: Path, size=(32, 24), color=(200, 40, 40)) -> Path:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


def test_all_builtin_manifests_are_ready_and_discovered(records):
    assert set(records) == IDS | WATCHERS
    for engine_id, record in records.items():
        assert record.kind is (EngineKind.WATCHER if engine_id in WATCHERS
                              else EngineKind.BATCH)
        assert record.runtime == "native"
        assert record.usable
        assert record.entry.startswith("media_tool.engines.builtin.")


def test_manifest_settings_match_the_request_fields(records):
    for engine_id, record in records.items():
        if engine_id in WATCHERS:
            assert {"watch_folder", "destination"} <= set(record.settings)
            continue
        if engine_id == "folders":
            assert set(record.settings) == FOLDER_FIELDS
            continue
        unknown = set(record.settings) - PLAN_FIELDS
        assert not unknown, f"{engine_id} declares settings with no PlanRequest field: {unknown}"


def test_loader_returns_batch_protocol_objects(engines):
    assert set(engines) == IDS | WATCHERS
    for engine_id, engine in engines.items():
        assert engine.id == engine_id
        if engine_id in WATCHERS:
            continue
        assert is_batch_engine(engine)


def test_loader_reports_a_disabled_engine():
    registry = default_registry(disabled=("images",))
    record = registry.get("images")
    with pytest.raises(EngineLoadError, match="disabled"):
        load_engine(record)


def test_builtin_root_contains_the_manifests():
    manifests = sorted(path.parent.name for path in builtin_root().glob("*/manifest.json"))
    assert manifests == sorted(IDS | WATCHERS)


def test_images_plan_run_and_manifest_defaults(tmp_path):
    source = make_image(tmp_path / "src" / "photo.png")
    destination = tmp_path / "out"
    destination.mkdir()
    engine = load_engine(default_registry().get("images"))

    plan = engine.plan([FileRecord(source)], {"destination": str(destination)}, Ctx(tmp_path))

    assert not [issue for issue in plan.issues if issue.severity is Severity.ERROR]
    assert plan.summary == "1 planned"
    assert plan.runnable
    assert len(plan.items) == 1
    assert plan.items[0].target.suffix == ".webp"  # manifest default

    result = engine.run(plan.items[0], Ctx(tmp_path))

    assert result.ok
    assert result.target == destination / "photo.webp"
    assert result.target.is_file()
    assert result.bytes_written > 0
    assert source.is_file()


def test_images_skip_and_invalid_inputs_are_reported(tmp_path):
    source = tmp_path / "broken.jpg"
    source.write_text("not an image", encoding="utf-8")
    destination = tmp_path / "out"
    destination.mkdir()
    engine = load_engine(default_registry().get("images"))

    plan = engine.plan(
        [FileRecord(source), FileRecord(source)],
        {"destination": str(destination), "extension": "webp"},
        Ctx(tmp_path),
    )

    assert plan.items == ()
    assert not plan.runnable
    messages = [issue.message for issue in plan.issues if issue.severity is Severity.ERROR]
    assert any("Cannot convert" in message for message in messages)
    assert any("Duplicate input path" in issue.message for issue in plan.issues)


def test_images_validation_rejects_bad_settings(tmp_path):
    engine = load_engine(default_registry().get("images"))
    issues = engine.validate({
        "destination": "relative/out",
        "extension": "gif",
        "image_quality": 500,
        "alpha_background": "red",
    })
    messages = " ".join(issue.message for issue in issues)
    assert "absolute folder" in messages
    assert "JPG, PNG or WebP" in messages
    assert "between 1 and 100" in messages
    assert "six-digit color" in messages


def test_images_plan_observes_cancellation(tmp_path):
    source = make_image(tmp_path / "photo.png")
    engine = load_engine(default_registry().get("images"))

    with pytest.raises(EngineCancelled):
        engine.plan([FileRecord(source)], {}, Ctx(tmp_path, cancelled=True))


def test_rename_is_one_atomic_batch_item(tmp_path):
    folder = tmp_path / "files"
    folder.mkdir()
    first = folder / "b.txt"
    second = folder / "a.txt"
    first.write_text("first", encoding="utf-8")
    second.write_text("second", encoding="utf-8")
    engine = load_engine(default_registry().get("rename"))

    plan = engine.plan(
        [FileRecord(first), FileRecord(second)],
        {"rename_style": "sequence", "prefix": "Shot_", "padding": 3},
        Ctx(tmp_path),
    )

    assert plan.runnable
    assert len(plan.items) == 1
    assert len(plan.items[0].data["specs"]) == 2
    assert len(plan.items[0].data["preview"]) == 2

    result = engine.run(plan.items[0], Ctx(tmp_path))

    assert result.ok
    assert sorted(path.name for path in folder.iterdir()) == ["Shot_001.txt", "Shot_002.txt"]
    assert (folder / "Shot_001.txt").read_text(encoding="utf-8") == "second"
    assert (folder / "Shot_002.txt").read_text(encoding="utf-8") == "first"


def test_rename_rejects_an_invalid_style(tmp_path):
    engine = load_engine(default_registry().get("rename"))
    issues = engine.validate({"rename_style": "shuffle"})
    assert any("supported naming style" in issue.message for issue in issues)


def test_rename_uses_the_shared_store_when_the_context_has_one(tmp_path):
    from media_tool import jobs

    folder = tmp_path / "files"
    folder.mkdir()
    source = folder / "one.txt"
    source.write_text("one", encoding="utf-8")
    engine = load_engine(default_registry().get("rename"))
    context = Ctx(tmp_path)
    context.store = jobs.Store(tmp_path / "history")
    try:
        plan = engine.plan([FileRecord(source)], {"prefix": "Done_"}, context)
        result = engine.run(plan.items[0], context)

        assert result.ok
        assert (folder / "Done_0001.txt").is_file()
        recorded = context.store.jobs()
        assert len(recorded) == 1
        assert recorded[0]["adapter"] == "rename"
        assert recorded[0]["state"] == "succeeded"
    finally:
        context.store.close()


def test_folders_plan_and_run_one_level(tmp_path):
    root = tmp_path / "root"
    (root / "one" / "sub").mkdir(parents=True)
    (root / "one" / "sub" / "note.txt").write_text("note", encoding="utf-8")
    engine = load_engine(default_registry().get("folders"))

    plan = engine.plan([], {"root": str(root)}, Ctx(tmp_path))

    assert plan.runnable
    assert len(plan.items) == 1
    assert plan.items[0].data["preview"][0]["status"] == "Ready"
    assert plan.items[0].data["preview"][0]["target"] == str(root / "sub")

    result = engine.run(plan.items[0], Ctx(tmp_path))

    assert result.ok
    assert (root / "sub" / "note.txt").is_file()
    assert not (root / "one").exists()


def test_folders_validation_requires_an_absolute_existing_root(tmp_path):
    engine = load_engine(default_registry().get("folders"))
    issues = engine.validate({"root": "relative"})
    assert any(issue.severity is Severity.ERROR for issue in issues)
    assert any("absolute folder" in issue.message for issue in issues)


def test_archives_plan_and_run(tmp_path):
    source = tmp_path / "data"
    source.mkdir()
    (source / "one.txt").write_text("one", encoding="utf-8")
    (source / "two.txt").write_text("two", encoding="utf-8")
    engine = load_engine(default_registry().get("archives"))

    plan = engine.plan(
        [FileRecord(source)],
        {"destination": str(tmp_path), "archive_name": "Bundle", "archive_format": "zip"},
        Ctx(tmp_path),
    )

    assert plan.runnable
    result = engine.run(plan.items[0], Ctx(tmp_path))

    assert result.ok
    archive = tmp_path / "Bundle.zip"
    assert archive.is_file()
    assert archive.stat().st_size > 0


def test_archives_validation_rejects_unknown_format(tmp_path):
    engine = load_engine(default_registry().get("archives"))
    issues = engine.validate({"archive_format": "rar"})
    assert any("ZIP, 7z or CBZ" in issue.message for issue in issues)


def test_tool_engines_validate_without_running(tmp_path):
    """Video, audio and documents need external tools; validation stays cheap."""
    expected = {
        "video": ({"video_preset": "turbo"}, "encoding speed"),
        "audio": ({"extension": "aiff"}, "MP3, M4A, FLAC, WAV or Opus"),
        "documents": ({"document_task": "shred"}, "document task"),
    }
    for engine_id, (settings, message) in expected.items():
        engine = load_engine(default_registry().get(engine_id))
        issues = engine.validate(settings)
        assert any(message in issue.message for issue in issues), engine_id


def test_packaging_bundles_the_engine_manifests_and_modules():
    """PyInstaller only imports what it sees, so the spec must name both."""
    spec = (Path(__file__).resolve().parents[1] / "MediaTool.spec").read_text(encoding="utf-8")
    assert 'builtin").glob("*/manifest.json")' in spec
    assert "media_tool/engines/builtin/" in spec
    assert "hiddenimports=[\"PIL.Image\"] + engine_modules" in spec
