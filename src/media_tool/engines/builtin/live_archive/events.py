"""Blocking directory notifications for Live Archive.

A watcher thread waits in the operating system until the watched folder
changes; it never sleeps and re-scans on a timer. Windows uses
``ReadDirectoryChangesW`` and Linux uses ``inotify``. Both are wrapped behind
the same three callbacks (add, remove, rescan), so the service and its tests do
not care which platform is underneath.

Cancellation is a real unblock: ``CancelIoEx`` on Windows and a self-pipe on
Linux. If ``stop`` is called while the thread is inside the kernel call, the
call returns immediately instead of waiting for the next file event.
"""
from __future__ import annotations

import os
import struct
import sys
import threading
from pathlib import Path
from typing import Callable

Add = Callable[[Path], None]
Remove = Callable[[Path], None]
Rescan = Callable[[], None]
ErrorSink = Callable[[str], None]


class WatcherError(RuntimeError):
    """The folder could not be watched on this platform."""


def supports_watching() -> bool:
    return sys.platform.startswith(("win32", "linux"))


def create_watcher(folder: Path, on_add: Add, on_remove: Remove,
                   *, on_rescan: Rescan | None = None,
                   on_error: ErrorSink | None = None) -> "_BaseWatcher":
    if sys.platform.startswith("win32"):
        return WindowsWatcher(folder, on_add, on_remove, on_rescan, on_error)
    if sys.platform.startswith("linux"):
        return LinuxWatcher(folder, on_add, on_remove, on_rescan, on_error)
    raise WatcherError("Live Archive needs Windows or Linux in this build.")


class _BaseWatcher:
    def __init__(self, folder: Path, on_add: Add, on_remove: Remove,
                 on_rescan: Rescan | None, on_error: ErrorSink | None):
        self.folder = Path(folder)
        self.on_add = on_add
        self.on_remove = on_remove
        self.on_rescan = on_rescan
        self.on_error = on_error
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._open()
        self._thread = threading.Thread(
            target=self._run, name=f"live-watch-{self.folder.name[:16]}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake()

    def join(self, timeout: float | None = 5.0) -> bool:
        thread = self._thread
        if thread is None or thread is threading.current_thread():
            return True
        thread.join(timeout)
        return not thread.is_alive()

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    def _error(self, message: str) -> None:
        if self.on_error is not None and not self._stop.is_set():
            try:
                self.on_error(message)
            except Exception:
                pass

    # -- overridden per platform ----------------------------------------
    def _open(self) -> None:
        raise NotImplementedError

    def _wake(self) -> None:
        raise NotImplementedError

    def _run(self) -> None:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Windows


FILE_LIST_DIRECTORY = 0x0001
FILE_SHARE_READ = 0x0000001
FILE_SHARE_WRITE = 0x0000002
FILE_SHARE_DELETE = 0x0000004
OPEN_EXISTING = 3
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
ERROR_OPERATION_ABORTED = 995

NOTIFY_FILE_NAME = 0x00000001
NOTIFY_DIR_NAME = 0x00000002
NOTIFY_SIZE = 0x00000008
NOTIFY_LAST_WRITE = 0x00000010
NOTIFY_FILTER = NOTIFY_FILE_NAME | NOTIFY_DIR_NAME | NOTIFY_SIZE | NOTIFY_LAST_WRITE

ACTION_ADDED = 1
ACTION_REMOVED = 2
ACTION_MODIFIED = 3
ACTION_RENAMED_OLD = 4
ACTION_RENAMED_NEW = 5


def parse_notify_buffer(data: bytes) -> list[tuple[int, str]]:
    """Parse FILE_NOTIFY_INFORMATION records from one ReadDirectoryChangesW call."""
    events: list[tuple[int, str]] = []
    offset = 0
    while offset + 12 <= len(data):
        next_offset, action, length = struct.unpack_from("<III", data, offset)
        raw = data[offset + 12: offset + 12 + length]
        name = raw.decode("utf-16-le", "surrogatepass")
        events.append((action, name))
        if not next_offset:
            break
        offset += next_offset
    return events


class WindowsWatcher(_BaseWatcher):
    def __init__(self, folder: Path, on_add: Add, on_remove: Remove,
                 on_rescan: Rescan | None = None, on_error: ErrorSink | None = None):
        super().__init__(folder, on_add, on_remove, on_rescan, on_error)
        self._handle = None
        self._kernel = None
        self._buffer = None

    def _open(self) -> None:
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.ReadDirectoryChangesW.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, wintypes.BOOL,
            wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
            ctypes.c_void_p]
        kernel.ReadDirectoryChangesW.restype = wintypes.BOOL
        kernel.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        kernel.CancelIoEx.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL

        handle = kernel.CreateFileW(
            str(self.folder), FILE_LIST_DIRECTORY,
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
            None, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, None)
        invalid = ctypes.c_void_p(-1).value
        if handle is None or int(handle) == invalid:
            import ctypes as _ctypes
            error = _ctypes.get_last_error()
            raise WatcherError(
                f"Windows cannot watch {self.folder} (error {error}). "
                "Check that the folder exists and can be read.")
        self._handle_lock = threading.Lock()
        self._kernel = kernel
        self._handle = handle
        self._buffer = ctypes.create_string_buffer(64 * 1024)

    def _wake(self) -> None:
        lock = getattr(self, "_handle_lock", None)
        if lock is None:
            return
        with lock:
            if self._handle is None or self._kernel is None:
                return
            try:
                self._kernel.CancelIoEx(self._handle, None)
            except Exception:
                pass

    def _close(self) -> None:
        lock = getattr(self, "_handle_lock", None)
        if lock is None:
            return
        with lock:
            if self._handle is not None and self._kernel is not None:
                try:
                    self._kernel.CloseHandle(self._handle)
                except Exception:
                    pass
                self._handle = None

    def _run(self) -> None:
        from ctypes import wintypes
        import ctypes

        kernel = self._kernel
        handle = self._handle
        try:
            while not self.stopping:
                returned = wintypes.DWORD()
                ok = kernel.ReadDirectoryChangesW(
                    handle, ctypes.cast(self._buffer, ctypes.c_void_p),
                    len(self._buffer), False, NOTIFY_FILTER,
                    ctypes.byref(returned), None, None)
                if not ok:
                    error = ctypes.get_last_error()
                    if self.stopping or error == ERROR_OPERATION_ABORTED:
                        break
                    self._error(f"Windows stopped reporting folder changes (error {error}).")
                    break
                if returned.value == 0:
                    if self.on_rescan is not None:
                        try:
                            self.on_rescan()
                        except Exception:
                            pass
                    continue
                for action, name in parse_notify_buffer(
                        self._buffer.raw[:returned.value]):
                    if not name or name.startswith("\\"):
                        continue
                    path = self.folder / name
                    if action in (ACTION_REMOVED, ACTION_RENAMED_OLD):
                        self.on_remove(path)
                    elif action in (ACTION_ADDED, ACTION_MODIFIED, ACTION_RENAMED_NEW):
                        self.on_add(path)
        finally:
            self._close()


# ---------------------------------------------------------------------------
# Linux


IN_MODIFY = 0x00000002
IN_ATTRIB = 0x00000004
IN_CLOSE_WRITE = 0x00000008
IN_MOVED_FROM = 0x00000040
IN_MOVED_TO = 0x00000080
IN_CREATE = 0x00000100
IN_DELETE = 0x00000200
IN_DELETE_SELF = 0x00000400
IN_MOVE_SELF = 0x00000800
IN_UNMOUNT = 0x00002000
IN_Q_OVERFLOW = 0x00004000
IN_IGNORED = 0x00008000
IN_ISDIR = 0x40000000
IN_ONLYDIR = 0x01000000
INOTIFY_MASK = (IN_MODIFY | IN_ATTRIB | IN_CLOSE_WRITE | IN_MOVED_FROM
                | IN_MOVED_TO | IN_CREATE | IN_DELETE | IN_DELETE_SELF
                | IN_MOVE_SELF | IN_ONLYDIR)


def parse_inotify_buffer(data: bytes) -> list[tuple[int, str]]:
    """Parse ``struct inotify_event`` records (wd, mask, cookie, len, name)."""
    events: list[tuple[int, str]] = []
    offset = 0
    while offset + 16 <= len(data):
        _wd, mask, _cookie, length = struct.unpack_from("iIII", data, offset)
        raw = data[offset + 16: offset + 16 + length]
        name = raw.split(b"\0", 1)[0].decode("utf-8", "surrogateescape")
        events.append((mask, name))
        offset += 16 + length
    return events


class LinuxWatcher(_BaseWatcher):
    def __init__(self, folder: Path, on_add: Add, on_remove: Remove,
                 on_rescan: Rescan | None = None, on_error: ErrorSink | None = None):
        super().__init__(folder, on_add, on_remove, on_rescan, on_error)
        self._fd = -1
        self._stop_r = -1
        self._stop_w = -1
        self._libc = None

    def _open(self) -> None:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        libc.inotify_init1.argtypes = [ctypes.c_int]
        libc.inotify_init1.restype = ctypes.c_int
        libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        libc.inotify_add_watch.restype = ctypes.c_int
        libc.inotify_rm_watch.argtypes = [ctypes.c_int, ctypes.c_int]
        libc.inotify_rm_watch.restype = ctypes.c_int

        fd = libc.inotify_init1(os.O_CLOEXEC)
        if fd < 0:
            error = ctypes.get_errno()
            raise WatcherError(f"Linux cannot open an inotify handle (error {error}).")
        watch = libc.inotify_add_watch(fd, os.fsencode(self.folder), INOTIFY_MASK)
        if watch < 0:
            error = ctypes.get_errno()
            os.close(fd)
            raise WatcherError(
                f"Linux cannot watch {self.folder} (error {error}). "
                "Check that the folder exists and can be read.")
        try:
            stop_r, stop_w = os.pipe()
        except OSError:
            os.close(fd)
            raise
        os.set_blocking(stop_r, False)
        self._fd = fd
        self._stop_r = stop_r
        self._stop_w = stop_w
        self._libc = libc

    def _wake(self) -> None:
        if self._stop_w >= 0:
            try:
                os.write(self._stop_w, b"x")
            except OSError:
                pass

    def _close(self) -> None:
        for name in ("_fd", "_stop_r", "_stop_w"):
            descriptor = getattr(self, name)
            if descriptor >= 0:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
                setattr(self, name, -1)

    def _run(self) -> None:
        import select

        try:
            while not self.stopping:
                ready, _, _ = select.select([self._fd, self._stop_r], [], [])
                if self._stop_r in ready:
                    break
                if self._fd not in ready:
                    continue
                try:
                    data = os.read(self._fd, 64 * 1024)
                except OSError as error:
                    if not self.stopping:
                        self._error(f"Linux stopped reporting folder changes ({error}).")
                    break
                if not data:
                    break
                for mask, name in parse_inotify_buffer(data):
                    if mask & IN_Q_OVERFLOW:
                        if self.on_rescan is not None:
                            try:
                                self.on_rescan()
                            except Exception:
                                pass
                        continue
                    if mask & (IN_IGNORED | IN_DELETE_SELF | IN_MOVE_SELF):
                        if not self.stopping:
                            self._error("The watched folder was moved or removed.")
                        return
                    if mask & IN_ISDIR or not name:
                        continue
                    path = self.folder / name
                    if mask & (IN_DELETE | IN_MOVED_FROM):
                        self.on_remove(path)
                    elif mask & (IN_CREATE | IN_MOVED_TO | IN_CLOSE_WRITE | IN_MODIFY | IN_ATTRIB):
                        self.on_add(path)
        finally:
            self._close()
