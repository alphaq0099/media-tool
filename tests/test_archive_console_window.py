"""The 7-Zip password transport must never flash a console window.

A windowed (``pythonw``) parent has no console, so the worker allocates one.
``AllocConsole`` shows that window by default, which put a black console box on
screen for every archived file. The worker now hides the console it allocates
and still types the password into the console input buffer, so encryption keeps
working. A console that was already attached is left alone.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from media_tool.tool_paths import resolve_tool

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows console transport")


WORKER = Path(__file__).resolve().parents[1] / "src" / "media_tool" / "archive_worker.py"


class _Func:
    """A callable that also accepts ctypes' ``argtypes``/``restype`` writes."""

    def __init__(self, call):
        self._call = call
        self.argtypes = None
        self.restype = None

    def __call__(self, *args):
        return self._call(*args)


class _FakeConsole:
    """Enough of kernel32/user32 to observe what ``hide_console`` asks for."""

    def __init__(self, existing: bool, allocatable: bool = True):
        self.window = 4242 if existing else 0
        self.allocatable = allocatable
        self.alloc_calls = 0
        self.shown = []
        # kernel32 and user32 surfaces, tolerant of argtypes/restype writes.
        self.GetConsoleWindow = _Func(lambda: self.window)
        self.AllocConsole = _Func(self._allocate)
        self.ShowWindow = _Func(self._show)

    def _allocate(self):
        self.alloc_calls += 1
        if not self.allocatable:
            return 0
        self.window = 9001
        return 1

    def _show(self, hwnd, command):
        self.shown.append((hwnd, command))
        return 1


def test_allocated_console_is_hidden_immediately():
    fake = _FakeConsole(existing=False)
    from media_tool.archive_worker import hide_console

    assert hide_console(kernel=fake, user32=fake) is True
    assert fake.alloc_calls == 1
    assert fake.shown == [(9001, 0)], "the new console window must be hidden"


def test_existing_console_is_left_alone():
    """An attached console belongs to the parent; only our own is hidden."""
    fake = _FakeConsole(existing=True)
    from media_tool.archive_worker import hide_console

    assert hide_console(kernel=fake, user32=fake) is True
    assert fake.alloc_calls == 0
    assert fake.shown == [], "a caller's console must not be hidden"


def test_missing_console_and_failed_allocation_is_reported():
    fake = _FakeConsole(existing=False, allocatable=False)
    from media_tool.archive_worker import hide_console

    assert hide_console(kernel=fake, user32=fake) is False
    assert fake.shown == []


WORKER_PROBE = r"""
import json, os, sys
from pathlib import Path

sys.path.insert(0, os.environ["MEDIATOOL_SRC"])
from media_tool.seven_archive import seven_run

listing = seven_run(["l", "-slt", "-ba", "-sccUTF-8", "--", sys.argv[1]],
                    sys.argv[2], lambda: False)
Path(sys.argv[3]).write_text(json.dumps(
    {"listed": "hello.txt" in listing.decode("utf-8", "replace")}), encoding="utf-8")
"""


def test_worker_still_reads_an_encrypted_archive_under_pythonw(tmp_path):
    """Hiding the console must not break the password channel."""
    seven = resolve_tool("7z")
    if not seven:
        pytest.skip("Optional 7-Zip is unavailable")
    windowed = Path(sys.executable).with_name("pythonw.exe")
    if not windowed.is_file():
        pytest.skip("pythonw.exe is unavailable")

    work = tmp_path / "work"
    work.mkdir()
    (work / "hello.txt").write_text("hello world", encoding="utf-8")
    archive = work / "secret.7z"
    subprocess.run(
        [seven, "a", "-t7z", "-psecret-pass", "-mhe=on", str(archive), "hello.txt"],
        cwd=work, capture_output=True, check=True,
    )

    probe = tmp_path / "probe.py"
    probe.write_text(WORKER_PROBE, encoding="utf-8")
    result = tmp_path / "result.json"
    environment = dict(os.environ, MEDIATOOL_SRC=str(WORKER.parents[1]))
    started = subprocess.run(
        [str(windowed), str(probe), str(archive), "secret-pass", str(result)],
        capture_output=True, timeout=120, env=environment, cwd=str(tmp_path),
    )
    assert started.returncode == 0, started.stderr.decode("utf-8", "replace")[-800:]
    assert json.loads(result.read_text(encoding="utf-8"))["listed"]
