"""A shell on the NAC over a WebSocket relay, used like the serial port.

The relay (an ESP32, e.g. ws://192.168.4.1/ws/shell) is transparent: the bytes
of every message go to a bare `/bin/sh` on the NAC that has a TCP connection to
the relay for its input and output, and back. So, other than on the UART:

- no terminal: no echo, prompt or login, and Ctrl+C is just a byte. A command
  that hangs keeps the shell busy until it ends;
- the shell belongs to the relay, not to this connection: it stays the same
  when we reconnect, with whatever it was doing;
- the relay accepts us also when the NAC isn't connected to it, and then
  silently drops what we send.
"""

from __future__ import annotations

import logging
import socket
import threading
import time
from typing import Callable
from urllib.parse import urlsplit

from nac_manager.bridge import WebSocket
from nac_manager.relay_log import RelayLog
from nac_manager.transports.base import Transport

log = logging.getLogger(__name__)

DEFAULT_PATH = "/ws/shell"


def parse_relay_url(text: str) -> tuple[str, int, str]:
    """(host, port, path) of a relay's address. "ws://" and the path may be
    left out: "192.168.4.1" is ws://192.168.4.1/ws/shell."""
    text = text.strip()
    url = urlsplit(text if "://" in text else f"ws://{text}")
    if url.scheme != "ws":
        raise ValueError(f"The relay address must start with ws:// (not {url.scheme}://)")
    if not url.hostname or any(c.isspace() or not c.isprintable() for c in text):
        raise ValueError(f"Not a relay address: {text!r}")
    path = url.path if url.path not in ("", "/") else DEFAULT_PATH
    return url.hostname, url.port or 80, path + (f"?{url.query}" if url.query else "")


def _enable_keepalive(sock: socket.socket) -> None:
    """Notice within ~25 s that the relay is gone (Wi-Fi lost, power cut),
    also while nothing is being sent."""
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    for option, value in (("TCP_KEEPIDLE", 10), ("TCP_KEEPINTVL", 5), ("TCP_KEEPCNT", 3)):
        if hasattr(socket, option):
            try:
                sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, option), value)
            except OSError:
                pass


class WsShellTransport(Transport):
    name = "relay"
    has_terminal = False
    # The shell takes any length, but the relay passes a message on without
    # waiting for room (MSG_DONTWAIT): what doesn't fit is lost. One TCP
    # segment, and more than the UART's 1000, which uploads are cut to.
    max_line = 1400

    def __init__(self, url: str, connect_timeout: float = 5.0,
                 on_lost: Callable[[str], None] | None = None, log: RelayLog | None = None) -> None:
        """*on_lost(reason)* is called, from another thread, when the
        connection ends other than through close(). *log* gets every message."""
        self._log = log
        self._host, self._port, self._path = parse_relay_url(url)
        self._connect_timeout = connect_timeout
        self._on_lost = on_lost
        self._ws: WebSocket | None = None
        self._buf = bytearray()
        self._cond = threading.Condition()
        self._error = ""

    @property
    def url(self) -> str:
        port = f":{self._port}" if self._port != 80 else ""
        return f"ws://{self._host}{port}{self._path}"

    def open(self) -> None:
        if self.is_open():
            return
        ws = WebSocket(self._host, self._path, port=self._port, timeout=self._connect_timeout,
                       trace=self._log)
        _enable_keepalive(ws.sock)
        ws.sock.settimeout(None)  # the reader waits as long as it takes
        with self._cond:
            self._ws = ws
            self._buf.clear()
            self._error = ""
        threading.Thread(target=self._reader, args=(ws,), name="relay-reader", daemon=True).start()
        log.info("Opened relay %s", self.url)

    def _reader(self, ws: WebSocket) -> None:
        reason = "closed by the relay"
        try:
            while (data := ws.recv_bytes()) is not None:
                with self._cond:
                    if ws is not self._ws:
                        return
                    self._buf.extend(data)
                    self._cond.notify_all()
        except OSError as e:
            reason = str(e)
        with self._cond:
            if ws is not self._ws:
                return  # close() was called
            self._ws = None
            self._error = reason
            self._cond.notify_all()
        ws.close()
        log.info("Relay connection lost: %s", reason)
        self.note(f"connection lost: {reason}")
        if self._on_lost:
            self._on_lost(reason)

    def close(self) -> None:
        with self._cond:
            ws, self._ws = self._ws, None
            self._cond.notify_all()
        if ws:
            ws.close()
            log.info("Closed relay connection")
            self.note("closed by this PC")

    def note(self, text: str) -> None:
        """Add a line of our own to the traffic log."""
        if self._log:
            self._log.note(text)

    def is_open(self) -> bool:
        return self._ws is not None

    def _not_open(self) -> ConnectionError:
        return ConnectionError(f"Relay connection lost: {self._error}" if self._error else "Relay not connected")

    def write(self, data: bytes, text: bool = False) -> None:
        """Send *data* as one binary message (*text*: as a text message)."""
        self._send(lambda ws: ws.send_text(data.decode()) if text else ws.send_binary(data))

    def ping(self, data: bytes = b"") -> None:
        self._send(lambda ws: ws.ping(data))

    def _send(self, send: Callable[[WebSocket], None]) -> None:
        ws = self._ws
        if ws is None:
            raise self._not_open()
        try:
            send(ws)
        except OSError as e:
            raise ConnectionError(f"Relay connection lost: {e}") from e

    def read(self, size: int = 4096, timeout: float | None = None) -> bytes:
        """What has arrived, up to *size* bytes; waits at most *timeout*
        seconds (default 1) for the first of it."""
        with self._cond:
            self._cond.wait_for(lambda: self._buf or self._ws is None, 1.0 if timeout is None else timeout)
            if not self._buf and self._ws is None:
                raise self._not_open()
            data = bytes(self._buf[:size])
            del self._buf[:size]
            return data

    def read_until(self, marker: bytes, timeout: float = 10.0) -> bytes:
        """Read until *marker* is seen (inclusive) or *timeout* expires."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while (idx := self._buf.find(marker)) < 0:
                if self._ws is None:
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
