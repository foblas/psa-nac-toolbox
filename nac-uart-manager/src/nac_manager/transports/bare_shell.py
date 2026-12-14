"""A bare `/bin/sh` on the NAC over a network connection, used like the serial
port: through a WebSocket relay (WsShellTransport) or straight over TCP
(TcpShellTransport).

Other than on the UART there is no terminal: no echo, prompt or login, and
Ctrl+C is just a byte. A command that hangs keeps the shell busy until it ends.

A reader thread collects what arrives, so read() and read_until() work as on
the serial port, and a lost connection is noticed also while nothing is sent.
"""

from __future__ import annotations

import abc
import logging
import socket
import threading
import time
from typing import Any, Callable

from nac_manager.relay_log import RelayLog
from nac_manager.transports.base import Transport

log = logging.getLogger(__name__)


def enable_keepalive(sock: socket.socket) -> None:
    """Notice within ~25 s that the far end is gone (Wi-Fi lost, power cut),
    also while nothing is being sent."""
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    for option, value in (("TCP_KEEPIDLE", 10), ("TCP_KEEPINTVL", 5), ("TCP_KEEPCNT", 3)):
        if hasattr(socket, option):
            try:
                sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, option), value)
            except OSError:
                pass


class BareShellTransport(Transport):
    has_terminal = False
    # Told to the user when the connection opens but no shell answers.
    no_shell_hint = "Is no earlier command still running there?"
    closed_reason = "closed by the far end"

    def __init__(self, on_lost: Callable[[str], None] | None = None, log: RelayLog | None = None) -> None:
        """*on_lost(reason)* is called, from another thread, when the
        connection ends other than through close(). *log* gets all traffic."""
        self._log = log
        self._on_lost = on_lost
        self._conn: Any = None
        self._buf = bytearray()
        self._cond = threading.Condition()
        self._error = ""

    # What a subclass provides

    @property
    @abc.abstractmethod
    def url(self) -> str:
        """The address, as shown to the user."""

    @abc.abstractmethod
    def _connect(self) -> Any:
        """Open the connection, ready for _recv from another thread."""

    @abc.abstractmethod
    def _recv(self, conn: Any) -> bytes | None:
        """The next bytes that arrive; None when the far end closed."""

    @abc.abstractmethod
    def _send(self, conn: Any, data: bytes) -> None: ...

    @abc.abstractmethod
    def _close(self, conn: Any) -> None: ...

    # The transport

    def open(self) -> None:
        if self.is_open():
            return
        conn = self._connect()
        with self._cond:
            self._conn = conn
            self._buf.clear()
            self._error = ""
        threading.Thread(target=self._reader, args=(conn,), name=f"{self.name}-reader", daemon=True).start()
        log.info("Opened %s %s", self.name, self.url)

    def _reader(self, conn: Any) -> None:
        reason = self.closed_reason
        try:
            while (data := self._recv(conn)) is not None:
                with self._cond:
                    if conn is not self._conn:
                        return
                    self._buf.extend(data)
                    self._cond.notify_all()
        except OSError as e:
            reason = str(e)
        with self._cond:
            if conn is not self._conn:
                return  # close() was called
            self._conn = None
            self._error = reason
            self._cond.notify_all()
        self._close(conn)
        log.info("%s connection lost: %s", self.title, reason)
        self.note(f"connection lost: {reason}")
        if self._on_lost:
            self._on_lost(reason)

    def close(self) -> None:
        with self._cond:
            conn, self._conn = self._conn, None
            self._cond.notify_all()
        if conn is not None:
            self._close(conn)
            log.info("Closed %s connection", self.name)
            self.note("closed by this PC")

    def note(self, text: str) -> None:
        """Add a line of our own to the traffic log."""
        if self._log:
            self._log.note(text)

    def is_open(self) -> bool:
        return self._conn is not None

    @property
    def title(self) -> str:
        """The name, capitalized, to start a sentence."""
        return self.name[:1].upper() + self.name[1:]

    def _not_open(self) -> ConnectionError:
        return ConnectionError(f"{self.title} connection lost: {self._error}" if self._error
                               else f"{self.title} not connected")

    def write(self, data: bytes) -> None:
        self._call(lambda conn: self._send(conn, data))

    def _call(self, send: Callable[[Any], None]) -> None:
        conn = self._conn
        if conn is None:
            raise self._not_open()
        try:
            send(conn)
        except OSError as e:
            raise ConnectionError(f"{self.title} connection lost: {e}") from e

    def read(self, size: int = 4096, timeout: float | None = None) -> bytes:
        """What has arrived, up to *size* bytes; waits at most *timeout*
        seconds (default 1) for the first of it."""
        with self._cond:
            self._cond.wait_for(lambda: self._buf or self._conn is None, 1.0 if timeout is None else timeout)
            if not self._buf and self._conn is None:
                raise self._not_open()
            data = bytes(self._buf[:size])
            del self._buf[:size]
            return data

    def read_until(self, marker: bytes, timeout: float = 10.0) -> bytes:
        """Read until *marker* is seen (inclusive) or *timeout* expires."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while (idx := self._buf.find(marker)) < 0:
                if self._conn is None:
                    raise self._not_open()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    data = bytes(self._buf)
                    self._buf.clear()
                    return data
                self._cond.wait(remaining)
            end = idx + len(marker)
            data = bytes(self._buf[:end])
            del self._buf[:end]
            return data

    def interrupt(self) -> None:
        # Ctrl+C would only become a part of the next command. That one waits
        # in the shell's input until the current one ends.
        self.note("the command can't be stopped: no terminal")

    def flush_input(self) -> None:
        with self._cond:
            self._buf.clear()
