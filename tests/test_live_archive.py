"""Live Archive: settle rules, rollover archives, pause/resume and the screen."""
from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from media_tool.engines.builtin.live_archive.queue import SettleQueue


class Clock:
    def __init__(self, value: float = 1000.0):
        self.value = value

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


def _write(path: Path, text: str, *, age: float = 0.0) -> None:
    path.write_text(text, encoding="utf-8")
    if age:
        old = time.time() - age
        os.utime(path, (old, old))


def test_a_new_file_waits_for_the_settle_window(tmp_path):
    clock = Clock()
    queue = SettleQueue(2.0, clock=clock)
    source = tmp_path / "note.txt"
    _write(source, "hello")

    assert queue.offer(source) is True
    assert queue.ready() == []
    assert queue.next_delay() == pytest.approx(2.0)

    clock.advance(2.0)
    assert queue.ready() == [source]
    assert queue.next_delay() is None


def test_a_write_restarts_the_quiet_period(tmp_path):
    clock = Clock()
    queue = SettleQueue(2.0, clock=clock)
    source = tmp_path / "note.txt"
    _write(source, "first")

    queue.offer(source)
    clock.advance(1.5)
    _write(source, "first, but longer")
    queue.offer(source)

    clock.advance(1.0)
    assert queue.ready() == []
    clock.advance(1.0)
    assert queue.ready() == [source]


def test_a_silent_write_is_caught_by_the_ready_check(tmp_path):
    clock = Clock()
    queue = SettleQueue(1.0, clock=clock)
    source = tmp_path / "note.txt"
    _write(source, "first")
    queue.offer(source)

    clock.advance(1.0)
    # The file grew without a second notification; the stat check postpones it.
    _write(source, "first, then more")
    assert queue.ready() == []
    clock.advance(1.0)
    assert queue.ready() == [source]


def test_a_deleted_file_is_forgotten(tmp_path):
    clock = Clock()
    queue = SettleQueue(1.0, clock=clock)
    source = tmp_path / "note.txt"
    _write(source, "temporary")
    queue.offer(source)
    source.unlink()

    clock.advance(1.0)
    assert queue.ready() == []
    assert len(queue) == 0


def test_folders_are_not_queued(tmp_path):
    clock = Clock()
    queue = SettleQueue(1.0, clock=clock)
    folder = tmp_path / "incoming"
    folder.mkdir()

    assert queue.offer(folder) is False
    assert queue.next_delay() is None


def test_offering_the_same_file_again_keeps_the_original_window(tmp_path):
    clock = Clock()
    queue = SettleQueue(2.0, clock=clock)
    source = tmp_path / "note.txt"
    _write(source, "stable")
    queue.offer(source)
    clock.advance(1.0)
    queue.offer(source)  # an event with no size or mtime change
    clock.advance(1.0)
    assert queue.ready() == [source]


def test_clear_drops_everything(tmp_path):
    clock = Clock()
    queue = SettleQueue(1.0, clock=clock)
    for name in ("a.txt", "b.txt"):
        source = tmp_path / name
        _write(source, name)
        queue.offer(source)
    queue.clear()
    assert len(queue) == 0
    clock.advance(5.0)
    assert queue.ready() == []


# ---------------------------------------------------------------------------
# The service: batches, rollover names, pause and the journal


class FakeWatcher:
    """Stands in for the OS watcher; the service only needs start/stop/join."""

    def __init__(self, folder, on_add, on_remove, *, on_rescan=None, on_error=None):
        self.folder = Path(folder)
        self.on_add = on_add
        self.on_remove = on_remove
        self.on_rescan = on_rescan
        self.on_error = on_error
        self.stopped = False

    def start(self) -> None:
        return None

    def stop(self) -> None:
        self.stopped = True

    def join(self, timeout: float | None = None) -> bool:
        return True


class Context:
    """The slice of ``ServiceContext`` the service uses."""

    def __init__(self, temp_dir: Path):
        self.temp_dir = Path(temp_dir)
        self.states: list[str] = []
        self.stats: list[dict[str, int]] = []
        self.events: list[tuple[str, dict]] = []

    def cancelled(self) -> bool:
        return False

    def progress(self, done: int, total: int, label: str = "") -> None:
        return None

    def log(self, level: str, message: str) -> None:
        return None

    def emit(self, event: str, data) -> None:
        self.events.append((event, dict(data)))

    def set_state(self, state: str) -> None:
        self.states.append(str(state))

    def set_stats(self, stats) -> None:
        self.stats.append({str(key): int(value) for key, value in dict(stats).items()})


class Recorder:
    """A fake archiver that grows the requested archive like an append."""

    def __init__(self):
        self.calls: list[tuple[str, tuple[Path, ...]]] = []

    def __call__(self, sources, settings, temp_dir, cancelled, progress, *, name="Inbox"):
        from media_tool.engines.builtin.live_archive.service import ArchiveOutcome

        batch = tuple(Path(source) for source in sources)
        self.calls.append((name, batch))
        target = Path(str(settings["destination"])) / name
        previous = target.stat().st_size if target.exists() else 0
        payload = sum(path.stat().st_size for path in batch)
        with target.open("ab") as stream:
            stream.write(b"x" * payload)
        return ArchiveOutcome(True, target, previous + payload,
                              "Appended and verified.")


def _workspace(tmp_path: Path):
    watch = tmp_path / "watch"
    destination = tmp_path / "dest"
    watch.mkdir()
    destination.mkdir()
    settings = {
        "watch_folder": str(watch),
        "destination": str(destination),
        "archive_name": "Inbox",
        "archive_format": "7z",
        "archive_level": 0,
        "limit_mb": 0,
        "password": "",
        "keep_originals": True,
        "skip_existing": True,
        "settle_seconds": 0.02,
    }
    return settings, watch, destination


def _service(tmp_path: Path, archiver=None, *, settings=None, skip_existing=False):
    from media_tool.engines.builtin.live_archive.service import Journal, LiveArchiveService

    if settings is None:
        settings, watch, destination = _workspace(tmp_path)
    else:
        watch = Path(str(settings["watch_folder"]))
        destination = Path(str(settings["destination"]))
    journal = Journal(tmp_path / "journal.jsonl")
    options = {} if archiver is None else {"archiver": archiver}
    service = LiveArchiveService(
        settings, Context(tmp_path), journal,
        watcher_factory=FakeWatcher, trash=None, skip_existing=skip_existing,
        **options)
    return service, journal, watch, destination


def _wait(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_batches_append_to_one_archive(tmp_path):
    recorder = Recorder()
    service, journal, watch, destination = _service(tmp_path, recorder)
    first = watch / "first.txt"
    first.write_text("first", encoding="utf-8")
    second = watch / "second.txt"
    second.write_text("second", encoding="utf-8")

    service._stage(first)
    service._flush()
    service._stage(second)
    service._flush()

    assert [call[0] for call in recorder.calls] == ["Inbox.7z", "Inbox.7z"]
    assert [path.name for path in destination.iterdir()] == ["Inbox.7z"]
    snapshot = service.snapshot()
    assert snapshot["archives"] == [
        {"name": "Inbox.7z", "size": 11, "files": 2, "state": "active"}]
    assert snapshot["stats"]["archived"] == 2
    assert snapshot["stats"]["bytes"] == 11
    assert snapshot["stats"]["rolls"] == 0
    assert snapshot["current"]["name"] == "Inbox.7z"
    actions = [row["action"] for row in journal.recent()]
    assert actions == ["settled", "archived", "settled", "archived"]


def test_the_limit_rolls_to_the_next_name(tmp_path):
    settings, watch, destination = _workspace(tmp_path)
    settings["limit_mb"] = 1
    recorder = Recorder()
    service, journal, _watch, _destination = _service(
        tmp_path, recorder, settings=settings)

    for name in ("a.bin", "b.bin", "c.bin"):
        source = watch / name
        source.write_bytes(b"x" * 700_000)
        service._stage(source)
        service._flush()

    # The first two batches grow Inbox past the limit; only the third rolls.
    assert [call[0] for call in recorder.calls] == [
        "Inbox.7z", "Inbox.7z", "Inbox1.7z"]
    snapshot = service.snapshot()
    assert [row["name"] for row in snapshot["archives"]] == ["Inbox.7z", "Inbox1.7z"]
    assert [row["state"] for row in snapshot["archives"]] == ["full", "active"]
    assert snapshot["stats"]["rolls"] == 1
    assert snapshot["current"]["name"] == "Inbox1.7z"
    rollover = [row for row in journal.recent() if row["action"] == "rollover"]
    assert rollover and "reached 1 MB" in rollover[0]["message"]


def test_a_batch_can_cross_the_limit_without_splitting(tmp_path):
    settings, watch, destination = _workspace(tmp_path)
    settings["limit_mb"] = 1
    recorder = Recorder()
    service, journal, _watch, _destination = _service(
        tmp_path, recorder, settings=settings)
    paths = []
    for name in ("one.bin", "two.bin"):
        source = watch / name
        source.write_bytes(b"x" * 600_000)
        paths.append(source)

    # Both settled files belong to the same batch; the limit never skips one,
    # it only decides which archive the next batch joins.
    service._stage(paths[0])
    service._stage(paths[1])
    service._flush()

    assert [call[0] for call in recorder.calls] == ["Inbox.7z"]
    assert recorder.calls[0][1] == (paths[0], paths[1])
    snapshot = service.snapshot()
    assert snapshot["stats"]["archived"] == 2
    assert snapshot["stats"]["bytes"] == 1_200_000
    assert snapshot["stats"]["rolls"] == 1
    rollover = [row for row in journal.recent() if row["action"] == "rollover"]
    assert rollover and "reached 1 MB" in rollover[0]["message"]


def test_a_steady_stream_still_archives_while_it_arrives(tmp_path):
    """A file must not wait behind arrivals that never let the queue empty.

    The worker used to flush only when the settle queue was empty, so a
    continuous stream (a large copy of many videos) staged files and archived
    nothing until Stop drained them. Siblings may still group, but the batch
    has to land during the stream.
    """
    recorder = Recorder()
    settings, watch, _destination = _workspace(tmp_path)
    # Arrivals every 0.1 s with a 0.2 s window keep at least one path pending,
    # so the old "flush only when empty" rule never fired during the stream.
    settings["settle_seconds"] = 0.2
    service, _journal, _watch, _destination = _service(
        tmp_path, recorder, settings=settings)
    service.start()
    try:
        for n in range(20):
            source = watch / f"clip_{n:02d}.bin"
            source.write_bytes(b"x" * 10)
            service._on_add(source)
            time.sleep(0.1)
        # 0.05 s after the last arrival the queue is still busy; the grace
        # window should already have flushed most of the stream.
        time.sleep(0.05)
        archived = service.snapshot()["stats"]["archived"]
        assert archived >= 10, (archived, service.snapshot())
        # The rest lands once arrivals stop, without a stop.
        assert _wait(lambda: service.snapshot()["stats"]["archived"] >= 20,
                     timeout=5.0), service.snapshot()
    finally:
        service.stop()
    # Grouping is kept: far fewer archive calls than files.
    assert len(recorder.calls) < 20, recorder.calls


def test_pause_still_settles_but_stops_archiving(tmp_path):
    recorder = Recorder()
    service, _journal, watch, _destination = _service(tmp_path, recorder)
    service.start()
    worker = service._worker
    try:
        service.pause()
        assert service.state == "paused"
        source = watch / "while-paused.txt"
        source.write_text("wait for resume", encoding="utf-8")
        service._on_add(source)
        assert _wait(lambda: service.snapshot()["pending"] >= 1)
        assert recorder.calls == []

        service.resume()
        assert _wait(lambda: bool(recorder.calls))
        assert recorder.calls[0][0] == "Inbox.7z"
    finally:
        service.stop()
    assert service.state == "stopped"
    assert service._worker is None
    assert worker is not None and not worker.is_alive()


def test_stop_drains_a_staged_batch(tmp_path):
    recorder = Recorder()
    service, journal, watch, destination = _service(tmp_path, recorder)
    source = watch / "staged.txt"
    source.write_text("staged", encoding="utf-8")

    service._stage(source)
    assert recorder.calls == []
    service._drain()

    assert [path.name for path in destination.iterdir()] == ["Inbox.7z"]
    assert journal.recent()[-1]["action"] == "archived"


def test_a_failed_batch_can_be_retried(tmp_path):
    from media_tool.engines.builtin.live_archive.service import ArchiveOutcome

    calls: list[str] = []

    def archiver(sources, settings, temp_dir, cancelled, progress, *, name="Inbox"):
        calls.append(name)
        if len(calls) == 1:
            return ArchiveOutcome(False, message="disk full")
        target = Path(str(settings["destination"])) / name
        target.write_bytes(b"retry")
        return ArchiveOutcome(True, target, 5, "Verified and committed.")

    service, journal, watch, _destination = _service(tmp_path, archiver)
    source = watch / "retry.txt"
    source.write_text("retry", encoding="utf-8")

    service._stage(source)
    service._flush()
    service._stage(source)  # a fresh event re-offers the same file
    service._flush()

    assert calls == ["Inbox.7z", "Inbox.7z"]
    actions = [row["action"] for row in journal.recent()]
    assert actions.count("failed") == 1
    assert actions[-1] == "archived"


# ---------------------------------------------------------------------------
# The engine manifest and the screen


def test_zip_appends_verified_entries(tmp_path):
    import zipfile

    settings, watch, destination = _workspace(tmp_path)
    settings.update({"archive_format": "zip", "archive_level": 0})
    service, _journal, _watch, destination = _service(
        tmp_path, None, settings=settings)
    first = watch / "one.txt"
    first.write_bytes(b"first file")
    second = watch / "two.txt"
    second.write_bytes(b"second file")

    service._stage(first)
    service._flush()
    service._stage(second)
    service._flush()

    target = destination / "Inbox.zip"
    with zipfile.ZipFile(target) as archive:
        assert archive.namelist() == ["one.txt", "two.txt"]
        assert archive.read("one.txt") == b"first file"
        assert archive.read("two.txt") == b"second file"
        assert archive.testzip() is None
    snapshot = service.snapshot()
    assert [row["name"] for row in snapshot["archives"]] == ["Inbox.zip"]
    assert snapshot["archives"][0]["files"] == 2
    assert snapshot["stats"]["bytes"] == target.stat().st_size


def test_zip_appends_a_duplicate_name_without_overwriting(tmp_path):
    import zipfile

    settings, watch, destination = _workspace(tmp_path)
    settings.update({"archive_format": "zip", "archive_level": 0})
    service, _journal, _watch, destination = _service(
        tmp_path, None, settings=settings)
    first = tmp_path / "a" / "photo.jpg"
    second = tmp_path / "b" / "photo.jpg"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_bytes(b"one")
    second.write_bytes(b"two")

    service._stage(first)
    service._flush()
    service._stage(second)
    service._flush()

    with zipfile.ZipFile(destination / "Inbox.zip") as archive:
        assert archive.namelist() == ["photo.jpg", "photo (2).jpg"]
        assert archive.read("photo.jpg") == b"one"
        assert archive.read("photo (2).jpg") == b"two"


def test_seven_archive_appends_entries(tmp_path):
    from media_tool.seven_archive import seven_run
    from media_tool.tool_paths import resolve_tool

    if resolve_tool("7z") is None:
        pytest.skip("7-Zip is not installed")
    settings, watch, destination = _workspace(tmp_path)
    service, _journal, _watch, destination = _service(
        tmp_path, None, settings=settings)
    for name in ("one.txt", "two.txt"):
        source = watch / name
        source.write_bytes(name.encode())
        service._stage(source)
        service._flush()

    target = destination / "Inbox.7z"
    seven_run(["t", "-bso0", "-bsp0", "--", str(target)], None, lambda: False)
    listing = seven_run(["l", "-slt", "-ba", "--", str(target)], None,
                        lambda: False).decode("utf-8-sig")
    assert listing.count("Path = ") == 2


def test_engine_allows_a_destination_subfolder(tmp_path):
    from media_tool.core.contracts import Severity
    from media_tool.engines import default_registry
    from media_tool.engines.builtin.live_archive import LiveArchiveEngine

    record = default_registry().get("live_archive")
    engine = LiveArchiveEngine(record)
    watch = tmp_path / "watch"
    inside = watch / "archives"
    inside.mkdir(parents=True)
    settings = {
        "watch_folder": str(watch),
        "destination": str(inside),
        "archive_format": "zip",
        "archive_level": 0,
        "limit_mb": 0,
        "settle_seconds": 2,
    }

    errors = [issue.message for issue in engine.validate(settings)
              if issue.severity is Severity.ERROR]
    assert errors == []


def test_engine_refuses_the_watched_folder_as_the_destination(tmp_path):
    from media_tool.core.contracts import Severity
    from media_tool.engines import default_registry
    from media_tool.engines.builtin.live_archive import LiveArchiveEngine

    record = default_registry().get("live_archive")
    engine = LiveArchiveEngine(record)
    watch = tmp_path / "watch"
    watch.mkdir()
    settings = {
        "watch_folder": str(watch),
        "destination": str(watch),
        "archive_format": "zip",
        "archive_level": 0,
        "limit_mb": 0,
        "settle_seconds": 2,
    }

    messages = [issue.message for issue in engine.validate(settings)
                if issue.severity is Severity.ERROR]
    assert any("cannot be the watched folder itself" in message
               for message in messages)


def test_engine_refuses_encrypted_cbz(tmp_path):
    from media_tool.engines import default_registry
    from media_tool.engines.builtin.live_archive import LiveArchiveEngine

    record = default_registry().get("live_archive")
    engine = LiveArchiveEngine(record)
    watch = tmp_path / "watch"
    destination = tmp_path / "dest"
    watch.mkdir()
    destination.mkdir()
    settings = {
        "watch_folder": str(watch),
        "destination": str(destination),
        "archive_format": "cbz",
        "archive_level": 0,
        "limit_mb": 0,
        "settle_seconds": 2,
        "archive_encrypt": True,
        "password": "remembered-handle",
    }

    messages = [issue.message for issue in engine.validate(settings)]
    assert any("CBZ does not support encryption" in message for message in messages)


def test_engine_requires_a_password_when_encrypting(tmp_path):
    from media_tool.engines import default_registry
    from media_tool.engines.builtin.live_archive import LiveArchiveEngine

    record = default_registry().get("live_archive")
    engine = LiveArchiveEngine(record)
    watch = tmp_path / "watch"
    destination = tmp_path / "dest"
    watch.mkdir()
    destination.mkdir()
    settings = {
        "watch_folder": str(watch),
        "destination": str(destination),
        "archive_format": "zip",
        "archive_level": 0,
        "limit_mb": 0,
        "settle_seconds": 2,
        "archive_encrypt": True,
    }

    messages = [issue.message for issue in engine.validate(settings)]
    assert any("Enter an archive password" in message for message in messages)


def test_encrypted_live_archive_takes_a_second_file(tmp_path):
    """The reported stall: the first file archived, the second stayed waiting.

    Appending to an encrypted-header 7z asks 7-Zip for the password twice. The
    old transport answered once, so the append blocked forever and the second
    file never left the settle queue. Both files must now archive and trash.
    """
    from media_tool.private_values import forget, remember
    from media_tool.seven_archive import seven_run
    from media_tool.tool_paths import resolve_tool

    if resolve_tool("7z") is None:
        pytest.skip("7-Zip is not installed")
    settings, watch, destination = _workspace(tmp_path)
    settings.update(archive_encrypt=True, archive_encrypt_names=True, keep_originals=False)
    settings["password"] = token = remember("secret-pass")
    service, journal, _watch, destination = _service(
        tmp_path, None, settings=settings)
    trashed = []
    service._trash = lambda path: trashed.append(Path(path).name) or str(path)
    try:
        for name in ("photo_one.jpg", "photo_two.jpg"):
            source = watch / name
            source.write_bytes(name.encode())
            service._stage(source)
            service._flush()

        assert service.stats.archived == 2, service.stats.as_dict()
        assert service.stats.failed == 0
        assert trashed == ["photo_one.jpg", "photo_two.jpg"]
        target = destination / "Inbox.7z"
        listing = seven_run(["l", "-slt", "-ba", "--", str(target)],
                            "secret-pass", lambda: False)
        assert b"photo_one.jpg" in listing and b"photo_two.jpg" in listing
        actions = [row["action"] for row in journal.recent()]
        assert actions.count("archived") == 2
        assert "failed" not in actions
    finally:
        forget(token)


def test_live_archive_deletes_sources_permanently_when_asked(tmp_path):
    """Delete permanently removes each verified source with no Recycle Bin copy."""
    settings, watch, destination = _workspace(tmp_path)
    settings.update(keep_originals=False, delete_permanently=True,
                    archive_format="zip")
    service, journal, _watch, destination = _service(
        tmp_path, None, settings=settings)
    trashed = []
    service._trash = lambda path: trashed.append(path) or str(path)
    source = watch / "shot.jpg"
    source.write_bytes(b"payload")
    service._stage(source)
    service._flush()

    assert service.stats.archived == 1
    assert not source.exists()
    assert trashed == [], "a permanent delete must not use the Recycle Bin"
    actions = [row["action"] for row in journal.recent()]
    assert "deleted" in actions and "trashed" not in actions
    assert destination.joinpath("Inbox.zip").is_file()


def test_append_ignores_a_password_when_encryption_is_off(tmp_path):
    from media_tool.engines.builtin.live_archive.append import _password
    from media_tool.private_values import forget, remember

    token = remember("hunter2")
    try:
        assert _password({"archive_encrypt": False, "password": token}) is None
        assert _password({"archive_encrypt": True, "password": token}) == "hunter2"
    finally:
        forget(token)


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture()
def shell(tmp_path, qapp):
    from media_tool.engines import default_registry
    from media_tool.jobs import Store
    from media_tool.sessions.window import SessionShell

    store = Store(tmp_path / "history")
    controller = SessionShell(store, default_registry())
    controller.start(restore=False)
    yield controller
    for view in list(controller.views.values()):
        view.stop()
    for window in list(controller.windows.values()):
        window.deleteLater()
    store.close()


def test_live_archive_screen_matches_the_watcher_lane(tmp_path, shell):
    from media_tool.screens.live_archive import LiveArchiveScreen
    from media_tool.sessions.service import watcher_supported

    view = shell.open("live_archive")
    screen = view.pane.screen
    assert isinstance(screen, LiveArchiveScreen)
    assert view.watcher is not None
    assert screen.runbar.primary._text == "Start watching"
    assert screen.state_chip._text_label.text() == "Stopped"
    # Status lives in the header chip and the run bar sentence; the old
    # "Not watching" card is gone now that the watch folder is in the intake.
    assert not hasattr(screen, "hero")
    assert not screen.runbar.secondary.isVisibleTo(screen.runbar)

    watch = tmp_path / "incoming"
    destination = tmp_path / "archives"
    watch.mkdir()
    destination.mkdir()
    screen.watch_field.edit.setText(str(watch))
    screen._watch_changed()
    screen.destination_field.edit.setText(str(destination))
    screen._destination_changed()
    assert view.state.settings["watch_folder"] == str(watch)
    assert view.state.settings["destination"] == str(destination)
    assert screen.runbar._summary_labels[0][0].text() == "Stopped"

    if not watcher_supported():
        pytest.skip("Live Archive needs Windows or Linux")

    screen.start()
    try:
        assert view.watcher_snapshot()["state"] == "watching"
        assert screen.state_chip._text_label.text() == "Watching"
        assert screen.runbar.secondary.isVisibleTo(screen.runbar)
        assert shell.hub.snapshot().watching == 1
        screen.toggle_pause()
        assert view.watcher_snapshot()["state"] == "paused"
        assert screen.state_chip._text_label.text() == "Paused"
        assert screen.runbar.primary._text == "Resume"
        screen.toggle_pause()
        assert view.watcher_snapshot()["state"] == "watching"
        assert screen.runbar.primary._text == "Pause"
    finally:
        screen.stop()
    assert view.watcher_snapshot()["state"] == "stopped"
    assert screen.state_chip._text_label.text() == "Stopped"
    assert screen.runbar.primary._text == "Start watching"
    assert not screen.runbar.secondary.isVisibleTo(screen.runbar)


def test_screen_retires_permanent_delete_when_delete_original_turns_off(tmp_path, shell):
    """Delete permanently only qualifies Delete original, so off clears it."""
    view = shell.open("live_archive")
    screen = view.pane.screen
    assert screen.settings["keep_originals"] is True
    assert screen.permanent_switch.isHidden()

    screen.delete_switch.switch.setChecked(True)
    screen._delete_changed(True)
    assert not screen.permanent_switch.isHidden()
    screen.permanent_switch.switch.setChecked(True)
    screen._permanent_changed(True)
    assert view.state.settings["delete_permanently"] is True

    screen.delete_switch.switch.setChecked(False)
    screen._delete_changed(False)
    assert screen.permanent_switch.switch.isChecked() is False
    assert screen.permanent_switch.isHidden()
    assert view.state.settings["delete_permanently"] is False
    assert view.state.settings["keep_originals"] is True

    # Turning Delete original back on must start restorable, not permanent.
    screen.delete_switch.switch.setChecked(True)
    screen._delete_changed(True)
    assert screen.permanent_switch.switch.isChecked() is False
    assert view.state.settings["delete_permanently"] is False


def test_screen_redirects_the_watched_folder_to_a_subfolder(tmp_path, shell):
    view = shell.open("live_archive")
    screen = view.pane.screen
    watch = tmp_path / "incoming"
    watch.mkdir()

    screen.watch_field.edit.setText(str(watch))
    screen._watch_changed()
    screen.destination_field.edit.setText(str(watch))
    screen._destination_changed()

    archives = watch / "Archives"
    assert archives.is_dir()
    assert view.state.settings["destination"] == str(archives)
    assert screen.destination_field.edit.text() == str(archives)

    # Choosing the subfolder itself changes nothing.
    screen.destination_field.edit.setText(str(archives))
    screen._destination_changed()
    assert view.state.settings["destination"] == str(archives)


def test_live_archive_intake_card_owns_the_watch_folder(tmp_path, shell):
    from PySide6.QtWidgets import QLabel

    from media_tool.design.shell import Group

    view = shell.open("live_archive")
    screen = view.pane.screen
    groups = [screen.inspector.column.itemAt(index).widget()
              for index in range(screen.inspector.column.count())]
    titles = [group.header.findChild(QLabel, "GroupTitle").text()
              for group in groups if isinstance(group, Group)]
    # The watch folder is not a panel group; it lives in the canvas intake.
    assert "Source" not in titles
    assert not hasattr(screen, "source_group")
    assert screen.drop_zone.isAncestorOf(screen.watch_field)
    assert screen.watch_field.isVisibleTo(screen.drop_zone)

    # Choosing the folder in the intake card still reaches the lane settings.
    watch = tmp_path / "incoming"
    watch.mkdir()
    screen.watch_field.edit.setText(str(watch))
    screen._watch_changed()
    assert view.state.settings["watch_folder"] == str(watch)


def test_live_archive_intake_copies_files_into_the_watch_folder(tmp_path, shell):
    from media_tool.sessions.service import watcher_supported

    if not watcher_supported():
        pytest.skip("Live Archive needs Windows or Linux")

    view = shell.open("live_archive")
    screen = view.pane.screen
    watch = tmp_path / "incoming"
    destination = tmp_path / "archives"
    watch.mkdir()
    destination.mkdir()
    screen.watch_field.edit.setText(str(watch))
    screen._watch_changed()
    screen.destination_field.edit.setText(str(destination))
    screen._destination_changed()

    source = tmp_path / "note.txt"
    source.write_text("hello", encoding="utf-8")
    try:
        # Dropping starts the watcher first, then copies: the watcher treats
        # files already present as history, so copying into a stopped watcher
        # would leave the drop unarchived.
        screen.intake([str(source)])
        assert (watch / "note.txt").read_text(encoding="utf-8") == "hello"
        assert source.exists()  # a copy, never a move
        assert view.watcher_snapshot()["state"] == "watching"

        # A second drop never overwrites the file already waiting.
        screen.intake([str(source)])
        assert (watch / "note (2).txt").exists()
    finally:
        screen.stop()


def test_live_archive_intake_flattens_a_dropped_folder(tmp_path, shell):
    from media_tool.sessions.service import watcher_supported

    if not watcher_supported():
        pytest.skip("Live Archive needs Windows or Linux")

    view = shell.open("live_archive")
    screen = view.pane.screen
    watch = tmp_path / "incoming"
    destination = tmp_path / "archives"
    watch.mkdir()
    destination.mkdir()
    screen.watch_field.edit.setText(str(watch))
    screen._watch_changed()
    screen.destination_field.edit.setText(str(destination))
    screen._destination_changed()

    # The watcher never descends, so a nested tree must arrive as its files.
    drop = tmp_path / "bundle"
    (drop / "inner").mkdir(parents=True)
    (drop / "one.txt").write_text("1", encoding="utf-8")
    (drop / "inner" / "two.txt").write_text("2", encoding="utf-8")
    try:
        screen.intake([str(drop)])
        assert (watch / "one.txt").read_text(encoding="utf-8") == "1"
        assert (watch / "two.txt").read_text(encoding="utf-8") == "2"
        assert not (watch / "bundle").exists()
    finally:
        screen.stop()


def test_live_archive_intake_without_a_folder_keeps_the_drop(tmp_path, shell):
    view = shell.open("live_archive")
    screen = view.pane.screen
    assert not screen.settings.get("watch_folder")
    source = tmp_path / "note.txt"
    source.write_text("hello", encoding="utf-8")
    screen.intake([str(source)])
    # Nothing is copied into an unwatched folder and the source is untouched.
    assert source.read_text(encoding="utf-8") == "hello"
    assert view.watcher_snapshot().get("state", "stopped") == "stopped"


def test_live_archive_never_persists_the_password(tmp_path, shell):
    from media_tool.private_values import resolve

    view = shell.open("live_archive")
    screen = view.pane.screen
    screen.encrypt.switch.setChecked(True)
    screen.encrypt.switch.toggled.emit(True)
    screen.password_field.edit.setText("hunter2")
    screen._store_password()

    token = screen.settings["password"]
    assert token and token != "hunter2"
    assert resolve(token) == "hunter2"
    assert "hunter2" not in repr(view.state.settings)
    assert screen.password_field.edit.text() == ""
    assert screen._password_problem() == ""

    screen.reset()
    assert screen.settings["password"] == ""
    with pytest.raises(ValueError):
        resolve(token)


def test_live_archive_only_stores_a_password_while_encrypting(tmp_path, shell):
    from media_tool.private_values import resolve

    view = shell.open("live_archive")
    screen = view.pane.screen
    assert not screen.settings.get("archive_encrypt")
    screen.password_field.edit.setText("ignored")
    screen._store_password()
    assert screen.settings.get("password") == ""
    assert not screen.password_field.isVisibleTo(screen)

    # Turning encryption off again forgets the handle instead of keeping a
    # secret that no archive will use.
    screen.encrypt.switch.setChecked(True)
    screen.encrypt.switch.toggled.emit(True)
    screen.password_field.edit.setText("kept")
    screen._store_password()
    token = screen.settings["password"]
    assert resolve(token) == "kept"
    screen.encrypt.switch.setChecked(False)
    screen.encrypt.switch.toggled.emit(False)
    assert screen.settings.get("password") == ""
    with pytest.raises(ValueError):
        resolve(token)


def test_live_archive_refuses_cbz_encryption(tmp_path, shell):
    view = shell.open("live_archive")
    screen = view.pane.screen
    screen.encrypt.switch.setChecked(True)
    screen.encrypt.switch.toggled.emit(True)
    screen.password_field.edit.setText("hunter2")
    screen._store_password()
    token = screen.settings["password"]
    assert token

    screen.format_select.select.setCurrentIndex(2)  # CBZ
    assert not screen.settings.get("archive_encrypt")
    assert screen.settings.get("password") == ""
    assert not screen.encrypt.isEnabled()
    assert screen.encrypt.toolTip() == "CBZ readers cannot open encrypted pages"
    assert not screen.password_field.isVisibleTo(screen)


def test_live_archive_password_migrates_with_encryption(tmp_path, shell):
    from media_tool.private_values import remember

    view = shell.open("live_archive")
    token = remember("hunter2")
    view.state.settings["_live_password_token"] = token
    view.state.settings["password"] = token
    view.rebuild_pane()
    screen = view.pane.screen
    assert screen.settings.get("archive_encrypt")
    assert screen.encrypt.switch.isChecked()
    assert screen.password_field.isEnabled()

