"""A shell on the NAC over a WebSocket relay, used like the serial port.

The relay (an ESP32, e.g. ws://192.168.4.1/ws/shell) is transparent: the bytes
of every message go to a bare `/bin/sh` on the NAC that has a TCP connection to
the relay for its input and output, and back. So, besides having no terminal
(see bare_shell):

- the shell belongs to the relay, not to this connection: it stays the same
  when we reconnect, with whatever it was doing;
- the relay accepts us also when the NAC isn't connected to it, and then
  silently drops what we send.
"""

from __future__ import annotations

from typing import Callable
from urllib.parse import urlsplit

from nac_manager.bridge import WebSocket
from nac_manager.relay_log import RelayLog
from nac_manager.transports.bare_shell import BareShellTransport, enable_keepalive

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


class WsShellTransport(BareShellTransport):
    name = "relay"
    # The shell takes any length, but the relay passes a message on without
    # waiting for room (MSG_DONTWAIT): what doesn't fit is lost. One TCP
    # segment, and more than the UART's 1000, which uploads are cut to.
    max_line = 1400
    no_shell_hint = "Is the NAC connected to the relay, and is no earlier command still running there?"
    closed_reason = "closed by the relay"

    def __init__(self, url: str, connect_timeout: float = 5.0,
                 on_lost: Callable[[str], None] | None = None, log: RelayLog | None = None) -> None:
        super().__init__(on_lost=on_lost, log=log)
        self._host, self._port, self._path = parse_relay_url(url)
        self._connect_timeout = connect_timeout

    @property
    def url(self) -> str:
        port = f":{self._port}" if self._port != 80 else ""
        return f"ws://{self._host}{port}{self._path}"

    def _connect(self) -> WebSocket:
        ws = WebSocket(self._host, self._path, port=self._port, timeout=self._connect_timeout,
                       trace=self._log)
        enable_keepalive(ws.sock)
        ws.sock.settimeout(None)  # the reader waits as long as it takes
        return ws

    def _recv(self, conn: WebSocket) -> bytes | None:
        return conn.recv_bytes()

    def _send(self, conn: WebSocket, data: bytes) -> None:
        conn.send_binary(data)

    def _close(self, conn: WebSocket) -> None:
        conn.close()

    def write(self, data: bytes, text: bool = False) -> None:
        """Send *data* as one binary message (*text*: as a text message)."""
        self._call(lambda ws: ws.send_text(data.decode()) if text else ws.send_binary(data))

    def ping(self, data: bytes = b"") -> None:
        self._call(lambda ws: ws.ping(data))
