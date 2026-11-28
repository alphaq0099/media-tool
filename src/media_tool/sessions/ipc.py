"""One running workspace; later launches forward their paths and exit.

The queue lock decides which process is primary; only the primary listens on a
local socket. A second launch fails the lock, forwards
``{"type": "open", "paths": ...}`` and exits as soon as the primary closes the
peer. No files, no registry keys and no polling: a local socket is the whole
signal, and a stale socket is removed by the lock owner at startup.
"""
from __future__ import annotations

import json
import time
from typing import Iterable

from PySide6.QtCore import QCoreApplication, QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

SERVER_NAME = "MediaTool.Workspace.v1"
TIMEOUT_MS = 3000


class SingleInstance(QObject):
    """Primary-instance listener plus the client half that forwards a launch."""

    opened = Signal(list)
    activated = Signal()

    def __init__(self, name: str = SERVER_NAME, parent: QObject | None = None):
        super().__init__(parent)
        self.name = name
        self._server: QLocalServer | None = None
        self._buffers: dict[QLocalSocket, bytearray] = {}

    # -- primary ---------------------------------------------------------
    def listen(self, force: bool = False) -> bool:
        if self._server is not None:
            return True
        if force:
            QLocalServer.removeServer(self.name)
        server = QLocalServer(self)
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        if not server.listen(self.name):
            server.deleteLater()
            return False
        server.newConnection.connect(self._accept)
        self._server = server
        return True

    def is_listening(self) -> bool:
        return self._server is not None and self._server.isListening()

    def _accept(self) -> None:
        if self._server is None:
            return
        while (socket := self._server.nextPendingConnection()) is not None:
            socket.setParent(self)
            self._buffers[socket] = bytearray()
            socket.readyRead.connect(lambda s=socket: self._read(s))
            socket.disconnected.connect(lambda s=socket: self._drop(s))

    def _drop(self, socket: QLocalSocket) -> None:
        # A client may write one line and close immediately. Drain what is
        # already buffered before forgetting the socket, or a forwarded launch
        # is lost in the gap between readyRead and disconnected.
        self._read(socket)
        self._buffers.pop(socket, None)
        socket.deleteLater()

    def _read(self, socket: QLocalSocket) -> None:
        buffer = self._buffers.get(socket)
        if buffer is None:
            return
        buffer.extend(bytes(socket.readAll().data()))
        handled = False
        while b"\n" in buffer:
            line, _, rest = bytes(buffer).partition(b"\n")
            buffer[:] = rest
            self._handle(line)
            handled = True
        if handled:
            # Closing the peer is the acknowledgement a second launch waits
            # for, so it knows the primary took the paths before it exits.
            socket.disconnectFromServer()

    def _handle(self, line: bytes) -> None:
        try:
            payload = json.loads(line.decode("utf-8", "replace"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return
        if not isinstance(payload, dict):
            return
        paths = payload.get("paths")
        entries = [str(entry) for entry in paths] if isinstance(paths, list) else []
        if entries:
            self.opened.emit(entries)
        else:
            self.activated.emit()

    # -- second launch ---------------------------------------------------
    def forward(self, paths: Iterable[str] = (), timeout_ms: int = TIMEOUT_MS) -> bool:
        """Hand a launch to the primary instance; True when it took the paths.

        Qt's blocking socket waits do not drive the write notifier in every
        platform plugin, so this pumps the local event queue for at most
        ``timeout_ms`` instead. It only runs during a second launch.
        """
        socket = QLocalSocket()
        socket.connectToServer(self.name)
        if not socket.waitForConnected(timeout_ms):
            socket.abort()
            return False
        entries = [str(path) for path in paths]
        payload = json.dumps({"type": "open", "paths": entries}, ensure_ascii=False)
        data = payload.encode("utf-8") + b"\n"
        accepted = socket.write(data) == len(data)
        deadline = time.monotonic() + timeout_ms / 1000
        # The primary closes the peer once it has the message; that close is the
        # receipt. Pump the local event queue rather than blocking on a write,
        # which some platform plugins never report.
        while (accepted
               and socket.state() != QLocalSocket.LocalSocketState.UnconnectedState
               and time.monotonic() < deadline):
            QCoreApplication.processEvents()
            time.sleep(0.002)
        delivered = (accepted
                     and socket.state() == QLocalSocket.LocalSocketState.UnconnectedState
                     and socket.bytesToWrite() == 0)
        if not delivered:
            socket.abort()
        else:
            socket.close()
        return delivered

    def close(self) -> None:
        for socket in list(self._buffers):
            socket.abort()
            socket.deleteLater()
        self._buffers.clear()
        if self._server is not None:
            self._server.close()
            self._server.deleteLater()
            self._server = None
