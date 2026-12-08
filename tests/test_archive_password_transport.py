"""The 7-Zip password transport: a stdin pipe, no console, no hang.

7-Zip asks for a password once to open an encrypted archive and a second time
when it writes encrypted headers. The old transport allocated a private console
and typed one answer, so an append waited on the second prompt forever: Live
Archive stayed on "Waiting for ..." after the first file. It also flashed a
console window and took the foreground away from the user.

The password now travels over a plain stdin pipe with ``-sccUTF-8`` so Unicode
survives, several answers are written up front, and the pipe is closed so
7-Zip can never block on a prompt. No console is ever created.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from media_tool import seven_archive
from media_tool.seven_archive import PASSWORD_PROMPTS, seven_run
from media_tool.tool_paths import resolve_tool

pytestmark = pytest.mark.skipif(
    not resolve_tool("7z"), reason="Optional 7-Zip is unavailable")


class _FakeProcess:
    """Enough of ``subprocess.Popen`` for one immediate, successful run."""

    def __init__(self, command, **options):
        self.command = command
        self.options = options
        self.returncode = 0
        self.stdin = _FakeStdin()
        self.stdout = _FakeStdout()

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        pass


class _FakeStdin:
    def __init__(self):
        self.written = b""
        self.closed = False

    def write(self, data):
        self.written += data

    def flush(self):
        pass

    def close(self):
        self.closed = True


class _FakeStdout:
    def read(self, size=-1):
        return b""

    def close(self):
        pass


def _capture(monkeypatch, password):
    started = {}

    def fake_popen(command, **options):
        process = _FakeProcess(command, **options)
        started["process"] = process
        return process

    monkeypatch.setattr(seven_archive.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(seven_archive, "resolve_tool", lambda name: "7z.exe")
    seven_run(["a", "-t7z", "-p", "--", "out.7z", "in.txt"], password, lambda: False)
    return started["process"]


def test_password_never_enters_the_command_line(monkeypatch):
    """The secret must travel over stdin only, never argv."""
    process = _capture(monkeypatch, "swordfish-日本-🔐")
    joined = "\0".join(process.command)
    assert "swordfish" not in joined
    assert process.stdin.written == ("swordfish-日本-🔐\n").encode("utf-8") * PASSWORD_PROMPTS


def test_no_console_is_created_for_the_password(monkeypatch):
    """A windowed parent must stay in the background: no console window."""
    process = _capture(monkeypatch, "secret-pass")
    flags = process.options.get("creationflags", 0)
    assert not flags & getattr(subprocess, "CREATE_NEW_CONSOLE", 0), (
        "a new console would flash a window and steal the foreground")
    assert flags & getattr(subprocess, "CREATE_NO_WINDOW", 0)


def test_unicode_pipes_are_requested(monkeypatch):
    """Without -sccUTF-8 a Unicode password is decoded with the OEM code page."""
    process = _capture(monkeypatch, "Ünïcödé-日本-🔐")
    assert "-sccUTF-8" in process.command
    assert process.command.count("-sccUTF-8") == 1


def test_more_than_one_password_answer_is_ready(monkeypatch):
    """An encrypted-header append asks twice; one answer used to hang."""
    assert PASSWORD_PROMPTS >= 2
    process = _capture(monkeypatch, "secret-pass")
    assert process.stdin.written.count(b"\n") == PASSWORD_PROMPTS
    assert process.stdin.closed, "EOF keeps 7-Zip from waiting forever"


def _seven(*args, password, cwd, timeout=90):
    return subprocess.run(
        [resolve_tool("7z"), *args[:1], "-p" + password, *args[1:]], cwd=cwd,
        capture_output=True, timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def test_appending_to_an_encrypted_archive_completes(tmp_path):
    """The exact Live Archive stall: a second file appended to a 7z archive."""
    work = tmp_path / "work"
    work.mkdir()
    password = "secret-pass"
    (work / "a.txt").write_text("first", encoding="utf-8")
    made = _seven("a", "-t7z", "-mhe=on", "--", "live.7z", "a.txt",
                  password=password, cwd=work)
    assert made.returncode == 0
    (work / "b.txt").write_text("second", encoding="utf-8")

    # The transport under test, not a hand-built 7-Zip call.
    seven_run(["a", "-t7z", "-mx=0", "-mmt=2", "-bso0", "-bsp0", "-y", "-mhe=on",
               "-p", "--", str(work / "live.7z"), "b.txt"],
              password, lambda: False, cwd=str(work))

    listing = seven_run(["l", "-slt", "-ba", "-p", "--", str(work / "live.7z")],
                        password, lambda: False)
    assert b"a.txt" in listing and b"b.txt" in listing


def test_unicode_password_round_trips_through_the_transport(tmp_path):
    """A Unicode/emoji password must recreate exactly the original bytes."""
    work = tmp_path / "work"
    work.mkdir()
    password = "Pässwört-中文-🔐-!"
    payload = bytes(range(256)) * 40
    (work / "page.bin").write_bytes(payload)

    seven_run(["a", "-t7z", "-p", "-mhe=on", "--", str(work / "u.7z"), "page.bin"],
              password, lambda: False, cwd=str(work))
    got = seven_run(["x", "-so", "-bso0", "-bsp0", "-p", "--", str(work / "u.7z"),
                     "page.bin"], password, lambda: False)
    assert got == payload


def test_wrong_password_fails_instead_of_waiting(tmp_path):
    """A refused password must raise quickly; EOF on the pipe prevents a hang."""
    work = tmp_path / "work"
    work.mkdir()
    (work / "a.txt").write_text("alpha", encoding="utf-8")
    seven_run(["a", "-t7z", "-p", "-mhe=on", "--", str(work / "w.7z"), "a.txt"],
              "secret-pass", lambda: False, cwd=str(work))

    with pytest.raises(ValueError):
        seven_run(["t", "-bso0", "-bsp0", "-p", "--", str(work / "w.7z")],
                  "wrong-password", lambda: False)


def test_reading_an_encrypted_archive_needs_no_console(tmp_path):
    """The read path must work under a windowed parent with no console."""
    work = tmp_path / "work"
    work.mkdir()
    (work / "hello.txt").write_text("hello world", encoding="utf-8")
    password = "secret-pass"
    _seven("a", "-t7z", "-mhe=on", "--", "read.7z", "hello.txt",
           password=password, cwd=work)

    listing = seven_run(["l", "-slt", "-ba", "-p", "--", str(work / "read.7z")],
                        password, lambda: False)
    assert b"hello.txt" in listing
