"""A bare `/bin/sh` on the NAC straight over TCP, used like the serial port.

For a shell the NAC serves itself on a TCP port, e.g. with
`nc -llp31337 -e/bin/sh`: whatever this PC sends goes to the shell's input and
its output comes back, with no relay in between. Besides having no terminal
(see bare_shell), unlike the relay:

- each connection gets its own shell: one that was left busy is not met again
  on the next connection;
- if nothing listens on the port (or the NAC's firewall drops it), connecting
  fails instead of seeming to work.
"""

from __future__ import annotations

import socket
from typing import Callable

from nac_manager.relay_log import RelayLog
from nac_manager.transports.bare_shell import BareShellTransport, enable_keepalive

DEFAULT_PORT = 31337


def parse_shell_address(text: str) -> tuple[str, int]:
    """(host, port) of "host:port"; the port may be left out (31337)."""
    text = text.strip()
    if text.startswith("tcp://"):
        text = text[len("tcp://"):]
    host, sep, port_text = text.rpartition(":")
    if not sep:
        host, port_text = text, ""
    host = host.strip("[]")
    if not host or any(c.isspace() or not c.isprintable() or c in "/?#@" for c in host):
        raise ValueError(f"Not a shell address (host:port): {text!r}")
    try:
        port = int(port_text) if port_text else DEFAULT_PORT
    except ValueError:
        raise ValueError(f"Not a port number: {port_text!r}") from None
    if not 0 < port < 65536:
        raise ValueError(f"Not a port number: {port}")
    return host, port


class TcpShellTransport(BareShellTransport):
    name = "TCP shell"
    # Straight to the shell, which takes any length; keep a line to a few
    # TCP segments all the same.
    max_line = 4000
    closed_reason = "closed by the NAC"

    def __init__(self, address: str, connect_timeout: float = 5.0,
                 on_lost: Callable[[str], None] | None = None, log: RelayLog | None = None) -> None:
        super().__init__(on_lost=on_lost, log=log)
        self._host, self._port = parse_shell_address(address)
        self._connect_timeout = connect_timeout

    @property
    def url(self) -> str:
        host = f"[{self._host}]" if ":" in self._host else self._host
        return f"{host}:{self._port}"

    def _connect(self) -> socket.socket:
        self.note(f"connecting to {self.url}")
        try:
            sock = socket.create_connection((self._host, self._port), timeout=self._connect_timeout)
        except OSError as e:
            self.note(f"connect failed: {e}")
            raise
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        enable_keepalive(sock)
        sock.settimeout(None)  # the reader waits as long as it takes
        self.note(f"connected from {sock.getsockname()[0]}:{sock.getsockname()[1]}")
        return sock

    def _recv(self, conn: socket.socket) -> bytes | None:
        data = conn.recv(65536)
        if self._log and data:
            self._log("RX", "data", data)
        return data or None

    def _send(self, conn: socket.socket, data: bytes) -> None:
        if self._log:
            self._log("TX", "data", data)
        conn.sendall(data)

    def _close(self, conn: socket.socket) -> None:
        try:
            conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        conn.close()
