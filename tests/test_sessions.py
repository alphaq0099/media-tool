"""Session layer: lanes, activity, restore, window tabs and single instance.

The lane and hub tests are Qt-free and use controllable runners, so they prove
concurrency without sleeps or media tools. The window tests run offscreen and
skip if the Qt platform cannot create windows.
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

import test_foundation  # noqa: F401 - shared session-scoped QApplication

from media_tool.jobs import SCHEMA, Store
from media_tool.sessions import (
    ActivityHub,
    JobLane,
    SessionState,
    Workspace,
    engine_for_paths,
    restore,
)
from media_tool.sessions.lane import LaneEvent


# --------------------------------------------------------------------------- helpers
@pytest.fixture(scope="session")
def qapp():
    """The one QApplication every Qt test shares."""
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def wait_for(predicate, timeout=6.0, step=0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


def pump(predicate, timeout=6.0, step=0.01):
    from PySide6.QtWidgets import QApplication

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(step)
    QApplication.processEvents()
    return predicate()


class Gate:
    """Runners that report when they start and wait for permission to finish."""

    def __init__(self):
        self.started: dict[str, threading.Event] = {}
        self.release = threading.Event()
        self.calls: list[str] = []

    def wait_started(self, *job_ids: str, timeout: float = 5.0) -> bool:
        """Wait until every named job has entered its runner."""
        return wait_for(lambda: all(job_id in self.started for job_id in job_ids),
                        timeout=timeout)

    def runner(self, delay: float = 0.0):
        def run(job_id, cancelled, progress):
            self.calls.append(job_id)
            self.started.setdefault(job_id, threading.Event()).set()
            progress(1, 2)
            if delay:
                time.sleep(delay)
            else:
                assert self.release.wait(5), "lane serialised behind another lane"
            progress(2, 2)
            return "succeeded"

        return run


# --------------------------------------------------------------------------- state
def test_session_state_round_trip_and_dedupe():
    state = SessionState(
        id="s1", engine_id="images", title="Images",
        inputs=("C:/a.png", "C:/a.png", "", "C:/b.png"),
        settings={"extension": "webp"}, plan_summary="2 planned",
        scroll=42, selected=("C:/a.png",), window="main", position=3,
    )
    decoded = SessionState.from_json(
        state.id, state.engine_id, state.title, state.state_json(),
        window=state.window, position=state.position,
    )
    assert decoded.inputs == ("C:/a.png", "C:/b.png")
    assert decoded.settings == {"extension": "webp"}
    assert decoded.scroll == 42
    assert decoded.selected == ("C:/a.png",)
    assert decoded.plan_summary == "2 planned"


def test_restore_skips_broken_rows():
    rows = [
        {"id": "a", "engine_id": "images", "title": "Images", "state": "{not json"},
        {"id": "a", "engine_id": "video", "title": "Duplicate", "state": "{}"},
        {"id": "b", "engine_id": "", "title": "No engine", "state": "{}"},
        {"id": "c", "engine_id": "audio", "title": "Audio", "state": '{"inputs": ["x"]}'},
    ]
    restored = restore(rows)
    assert [state.id for state in restored] == ["a", "c"]
    assert restored[0].inputs == ()
    assert restored[1].inputs == ("x",)


def test_engine_for_paths_uses_the_first_known_kind(tmp_path):
    image = tmp_path / "photo.png"
    image.write_bytes(b"x")
    folder = tmp_path / "folder"
    folder.mkdir()
    assert engine_for_paths([str(image)]) == "images"
    assert engine_for_paths([str(folder)]) == "folders"
    assert engine_for_paths([str(image), str(folder)]) == "images"
    assert engine_for_paths(["C:/nowhere/thing.unknown"]) == "images"
    assert engine_for_paths([]) == "images"


# --------------------------------------------------------------------------- workspace
def test_workspace_opens_titles_detaches_and_restores(tmp_path):
    store = Store(tmp_path / "history")
    try:
        workspace = Workspace(store)
        first = workspace.open("images")
        second = workspace.open("images")
        video = workspace.open("video")
        assert first.id != second.id
        assert (first.title, second.title) == ("Images", "Images 2")

        detached = workspace.detach(video.id)
        assert detached.startswith("w")
        assert workspace.get(video.id).window == detached
        assert workspace.detach(video.id) == detached  # stable

        reopened = Workspace(store)
        states = reopened.restore()
        assert [state.id for state in states] == [first.id, second.id, video.id]
        assert reopened.get(video.id).window == detached

        reopened.close(second.id)
        assert [state.id for state in Workspace(store).restore()] == [first.id, video.id]
    finally:
        store.close()


def test_workspace_reorders_and_moves_between_windows(tmp_path):
    store = Store(tmp_path / "history")
    try:
        workspace = Workspace(store)
        a = workspace.open("images")
        b = workspace.open("video")
        c = workspace.open("audio")
        assert workspace.move(c.id, -2) == 0
        assert [state.id for state in workspace.sessions()] == [c.id, a.id, b.id]
        workspace.attach(a.id, "w1")
        assert [state.id for state in workspace.window_sessions("w1")] == [a.id]
        assert workspace.windows() == ("main", "w1")
    finally:
        store.close()


# --------------------------------------------------------------------------- store schema
def test_schema_22_history_upgrades_to_sessions(tmp_path):
    directory = tmp_path / "history"
    directory.mkdir()
    with sqlite3.connect(directory / "history.sqlite3") as connection:
        connection.executescript("""
            CREATE TABLE jobs(id TEXT PRIMARY KEY,title TEXT NOT NULL,adapter TEXT NOT NULL,
                created TEXT NOT NULL,state TEXT NOT NULL);
            CREATE TABLE items(id TEXT PRIMARY KEY,job_id TEXT NOT NULL,ordinal INTEGER NOT NULL,
                spec TEXT NOT NULL,state TEXT NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,
                message TEXT NOT NULL DEFAULT '',temp TEXT,temp_dev TEXT,temp_ino TEXT,
                digest TEXT,updated TEXT NOT NULL);
            INSERT INTO jobs VALUES ('saved','Old job','sample','2026','queued');
            PRAGMA user_version=22;
        """)
    store = Store(directory)
    try:
        assert store.db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA == 23
        columns = {row[1] for row in store.db.execute("PRAGMA table_info(jobs)")}
        assert {"session_id", "lane_position"} <= columns
        assert store.jobs()[0]["session_id"] is None

        store.save_session("s1", "images", "Images", "{}", "main", 0)
        store.save_window("main", "AAAA")
        assert [row["id"] for row in store.sessions()] == ["s1"]
        assert store.window_state() == {"main": "AAAA"}
        assert store.session_jobs("s1") == []
    finally:
        store.close()


def test_enqueue_tags_session_and_keeps_lane_order(tmp_path):
    store = Store(tmp_path / "history")
    try:
        first = store.enqueue("One", "sample", [{"name": "a", "seconds": 0}], session_id="s1")
        second = store.enqueue("Two", "sample", [{"name": "b", "seconds": 0}], session_id="s1")
        other = store.enqueue("Other", "sample", [{"name": "c", "seconds": 0}], session_id="s2")
        orders = {row["id"]: row["lane_position"] for row in store.jobs()}
        assert orders[first] == 1 and orders[second] == 2 and orders[other] == 1
        assert [row["id"] for row in store.session_jobs("s1")] == [first, second]
    finally:
        store.close()


# --------------------------------------------------------------------------- lanes
def test_lane_runs_jobs_in_order_and_exits_when_idle(tmp_path):
    gate = Gate()
    gate.release.set()
    events: list[LaneEvent] = []
    lane = JobLane("s1", tmp_path, runner=gate.runner(), on_event=events.append)
    for job_id in ("a", "b", "c"):
        lane.submit(job_id, job_id.upper())
    assert wait_for(lambda: not lane.busy)
    assert gate.calls == ["a", "b", "c"]
    assert wait_for(lambda: not lane.worker_alive)
    kinds = [event.kind for event in events]
    assert kinds.count("started") == 3
    assert kinds.count("finished") == 3
    assert lane.status().done == 3
    assert kinds[-1] == "idle"


def test_two_lanes_run_at_the_same_time(tmp_path):
    gate = Gate()
    first = JobLane("a", tmp_path, runner=gate.runner())
    second = JobLane("b", tmp_path, runner=gate.runner())
    first.submit("job-a")
    second.submit("job-b")
    # Both runners reached their gate: no global semaphore serialised them.
    assert gate.wait_started("job-a", "job-b")
    assert first.status().running == "job-a"
    assert second.status().running == "job-b"
    gate.release.set()
    assert wait_for(lambda: not first.busy and not second.busy)


def test_cancel_running_and_drop_queued(tmp_path):
    started = threading.Event()
    seen: list[str] = []

    def runner(job_id, cancelled, progress):
        seen.append(job_id)
        started.set()
        for _ in range(500):
            if cancelled():
                return "cancelled"
            time.sleep(0.01)
        return "succeeded"

    events: list[LaneEvent] = []
    lane = JobLane("s", tmp_path, runner=runner, on_event=events.append)
    lane.submit("first", "First")
    lane.submit("second", "Second")
    assert started.wait(5)
    lane.cancel()
    assert wait_for(lambda: not lane.busy)
    assert seen == ["first"]
    assert lane.pending() == ()
    assert lane.status().failed == 1
    assert "cancelled" in [event.kind for event in events]


def test_cancel_one_job_keeps_the_others(tmp_path):
    release = threading.Event()

    def runner(job_id, cancelled, progress):
        if job_id == "slow":
            release.wait(5)
        return "succeeded"

    lane = JobLane("s", tmp_path, runner=runner)
    lane.submit("slow")
    lane.submit("queued")
    assert wait_for(lambda: lane.status().running == "slow")
    lane.cancel("queued")
    assert lane.pending() == ()
    release.set()
    assert wait_for(lambda: not lane.busy)
    assert lane.status().done == 1


def test_lane_runs_a_real_job_through_the_shared_store(tmp_path):
    store = Store(tmp_path / "history")
    try:
        source = tmp_path / "note.txt"
        source.write_text("hello", encoding="utf-8")
        destination = tmp_path / "out"
        destination.mkdir()
        from media_tool.jobs import copy_snapshot

        specs = copy_snapshot([__import__("media_tool.domain", fromlist=["FileRecord"]).FileRecord.from_path(source)],
                              destination)
        job_id = store.enqueue("Copy", "copy", specs, session_id="s1")
        progress: list[float] = []
        lane = JobLane("s1", store.directory,
                       on_event=lambda event: progress.append(event.progress) if event.kind == "progress" else None)
        lane.submit(job_id, "Copy")
        assert wait_for(lambda: not lane.busy, timeout=10)
        assert (destination / "note.txt").read_text(encoding="utf-8") == "hello"
        assert next(row for row in store.jobs() if row["id"] == job_id)["state"] == "succeeded"
        assert progress and progress[-1] == 1.0
    finally:
        store.close()


def test_quitting_keeps_tabs_for_the_next_launch(tmp_path, qapp):
    from media_tool.sessions.window import SessionShell

    store = Store(tmp_path / "history")
    try:
        controller = SessionShell(store, None)
        controller.start(restore=False)
        first = next(iter(controller.views))
        second = controller.open("audio").state.id
        # No busy lane, so quitting closes views without a dialog.
        assert controller.window_closing(controller.main)
        assert controller.views == {}
        for window in list(controller.windows.values()):
            window.deleteLater()

        reopened = SessionShell(store, None)
        restored = {state.id for state in reopened.workspace.restore()}
        assert restored == {first, second}
    finally:
        store.close()


def test_theme_switch_rebuilds_panes_and_keeps_sessions(shell):
    second = shell.open("video").state.id
    before = {session_id: view.pane for session_id, view in shell.views.items()}
    shell.set_theme("light")
    assert shell.theme.name == "light"
    assert set(shell.views) == set(before)
    for session_id, old_pane in before.items():
        assert shell.views[session_id].pane is not old_pane
        assert shell.views[session_id].pane.theme.name == "light"
    assert shell.main.activity.theme.name == "light"
    assert second in shell.main.views


# --------------------------------------------------------------------------- activity
def test_activity_hub_counts_sessions_without_limiting_them(tmp_path):
    gate = Gate()
    hub = ActivityHub()
    lanes = [JobLane(f"s{index}", tmp_path, runner=gate.runner()) for index in range(3)]
    for index, lane in enumerate(lanes):
        hub.register(lane, f"Images {index + 1}", "image")
    assert hub.snapshot().summary() == "Nothing running"

    lanes[0].submit("a")
    lanes[1].submit("b")
    assert gate.wait_started("a", "b")
    for lane in lanes:
        hub.update(lane)
    activity = hub.snapshot()
    assert activity.running == 2 and activity.busy
    assert activity.summary() == "2 running"
    assert len(activity.entries) == 3
    gate.release.set()
    assert wait_for(lambda: not any(lane.busy for lane in lanes))


# --------------------------------------------------------------------------- IPC
def test_single_instance_forwards_paths_to_the_primary(qapp):
    from media_tool.sessions.ipc import SingleInstance

    name = f"MediaTool.Test.{uuid.uuid4().hex}"
    primary = SingleInstance(name)
    if not primary.listen():
        pytest.skip("local sockets are unavailable on this platform")
    received: list[list[str]] = []
    primary.opened.connect(received.append)
    try:
        assert primary.forward(["C:/one.png", "C:/two.png"])
        assert pump(lambda: bool(received))
        assert received[0] == ["C:/one.png", "C:/two.png"]
    finally:
        primary.close()


# --------------------------------------------------------------------------- window
@pytest.fixture()
def shell(tmp_path, qapp):
    from media_tool.sessions.window import SessionShell

    store = Store(tmp_path / "history")
    controller = SessionShell(store, None)
    controller.start(restore=False)
    yield controller
    for view in list(controller.views.values()):
        view.stop()
    for window in list(controller.windows.values()):
        window.deleteLater()
    store.close()


def test_tabs_open_close_and_detach(shell):
    main = shell.main
    assert main.views == [next(iter(shell.views))]
    images = main.views[0]
    video = shell.open("video").state.id
    assert main.views == [images, video]
    assert main.tabs._tabs[1].label == "Video"

    detached = shell.detach(video, main)
    assert detached is not None and detached.views == [video]
    assert main.views == [images]
    assert shell.views[video].lane is shell.views[video].lane

    shell.close_session(video)
    assert video not in shell.views
    assert detached.views == []


def test_simulated_job_updates_tab_and_activity(shell):
    view = shell.views[next(iter(shell.views))]
    view.simulate()
    assert pump(lambda: view.lane.status().done == 1, timeout=10)
    assert pump(lambda: not shell.main.tabs._tabs[0].running, timeout=10)
    assert shell.activity().done == 1
    assert shell.main.activity.summary.text() == "1 done"
    job = shell.store.session_jobs(view.state.id)[0]
    assert job["state"] == "succeeded"


def test_closing_a_busy_tab_can_keep_it_running(shell):
    from media_tool.sessions.window import CLOSE_BACKGROUND

    view = shell.views[next(iter(shell.views))]
    session_id = view.state.id
    view.simulate()
    assert pump(lambda: view.lane.status().running is not None, timeout=10)
    shell.close_session(session_id, CLOSE_BACKGROUND)
    # The tab is gone from every window, but the lane and its job survive.
    assert session_id in shell.views
    assert session_id in shell.background
    assert all(session_id not in window.views for window in shell.windows.values())
    assert shell.workspace.get(session_id) is not None
    shell.reveal(session_id)
    assert session_id not in shell.background
    assert session_id in shell.main.views
    assert pump(lambda: view.lane.status().done == 1, timeout=10)


def test_detach_keeps_the_running_job_in_the_new_window(shell):
    view = shell.open("video")
    session_id = view.state.id
    view.simulate()
    assert pump(lambda: view.lane.status().running is not None, timeout=10)
    window = shell.detach(session_id, shell.main)
    assert window is not None
    assert window.window_key != "main"
    assert window.views == [session_id]
    assert shell.workspace.get(session_id).window == window.window_key
    assert pump(lambda: view.lane.status().done == 1, timeout=10)
    assert window.tabs._tabs[0].badge is None
    shell.close_session(session_id)
    assert session_id not in shell.views
    assert session_id not in window.views
    assert shell.workspace.get(session_id) is None
