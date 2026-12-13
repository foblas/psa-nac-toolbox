"""The PSA VAN/CAN bridge (ESP32 firmware, a separate project) seen from the PC.

The bridge feeds the NAC's CAN bus. It has a bus monitor: a WebSocket at
ws://<host>/ws?monitor=1 that sends the frames of one network and direction
as text lines "<ID, %03X> <byte %02X> ...", several per message, and
"# dropped <n>" when it had to drop some. What's streamed is chosen with
POST /api/setmonitor {"network": 1 source | 2 destination | 0 off,
"direction": 1 incoming | 2 outgoing | 0 off}; one combination at a time.
Destination + outgoing = what the bridge sends towards the NAC.

Its car state (the shared translation model) can be read and changed:
GET /api/carstate.json, POST /api/carstate {field: value, ...}.

Standard library only: a small RFC 6455 client is enough to receive the
monitor (text frames, ping/pong, close).
"""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import threading
import time
import urllib.request
from dataclasses import dataclass
from typing import Callable

DESTINATION, SOURCE, OFF = 2, 1, 0
OUTGOING, INCOMING = 2, 1


class BridgeError(OSError):
    pass


def _http(host: str, path: str, body: dict | None = None, timeout: float = 5.0, attempts: int = 2) -> bytes:
    """One request; tried again once after a short pause, as the ESP32 can be
    busy serving the monitor and drop a connection now and then."""
    data = json.dumps(body).encode() if body is not None else None
    for attempt in range(attempts):
        req = urllib.request.Request(f"http://{host}{path}", data=data, method="POST" if data else "GET",
                                     headers={"Content-Type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except OSError as e:
            if attempt + 1 >= attempts:
                raise BridgeError(f"{host}{path}: {e}") from e
            time.sleep(0.5)
    raise BridgeError(f"{host}{path}: no attempts")


def set_monitor(host: str, network: int, direction: int) -> None:
    """Choose what the monitor streams (OFF, OFF: nothing)."""
    _http(host, "/api/setmonitor", {"network": network, "direction": direction})


def get_carstate(host: str) -> dict:
    return json.loads(_http(host, "/api/carstate.json"))


def set_carstate(host: str, values: dict) -> None:
    """Change car-state fields, e.g. {"ExternalTemperature": 60}."""
    _http(host, "/api/carstate", values)


def api(host: str, method: str, path: str, data: dict | None = None, timeout: float = 5.0):
    """One command of the bridge's app API (the web app's channel): a
    WebSocket at /?api=1 takes one {"method", "path", "data"} message and
    answers {"ok": true, "data": ...} or {"ok": false, "error": ...}.
    Returns the data; raises BridgeError on "ok": false."""
    ws = WebSocket(host, "/?api=1", timeout=timeout)
    try:
        ws._send(0x1, json.dumps({"method": method, "path": path, "data": data or {}}).encode())
        reply = ws.recv()
    finally:
        ws.close()
    if reply is None:
        raise BridgeError(f"{method} {path}: no reply")
    answer = json.loads(reply)
    if not answer.get("ok"):
        raise BridgeError(f"{method} {path}: {answer.get('error', reply)}")
    return answer.get("data")


def multimedia(host: str, action: str) -> None:
    """A virtual steering-wheel press on the bridge's 0x21F: previous, next,
    volumeDown, volumeUp, mute or source."""
    api(host, "POST", "multimediaControl", {"action": action})


# --- a minimal WebSocket client ------------------------------------------------

OPCODES = {0x0: "continuation", 0x1: "text", 0x2: "binary", 0x8: "close", 0x9: "ping", 0xA: "pong"}


class WebSocket:
    """Client side of RFC 6455, enough for the monitor and the console relay:
    send and receive messages (fragmented or not), answer pings, close."""

    def __init__(self, host: str, path: str, port: int = 80, timeout: float = 5.0,
                 *, origin: str | None = None,
                 trace: Callable[[str, str, bytes | None], None] | None = None) -> None:
        """*trace("TX" | "RX", what, bytes)* is called for the handshake and
        every frame (see relay_log.py)."""
        self._trace = trace or (lambda direction, what, data=None: None)
        self._send_lock = threading.Lock()  # recv() answers pings while another thread sends
        self.sock = socket.create_connection((host, port), timeout=timeout)
        try:
            self._handshake(host, path, origin)
        except BaseException:
            self.sock.close()
            raise

    def _handshake(self, host: str, path: str, origin: str | None) -> None:
        key = base64.b64encode(os.urandom(16)).decode()
        origin_header = f"Origin: {origin}\r\n" if origin is not None else ""
        request = (f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n"
                   f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                   f"Sec-WebSocket-Version: 13\r\n{origin_header}\r\n").encode()
        self._trace("TX", "handshake", request)
        self.sock.sendall(request)
        head = b""
        try:
            while b"\r\n\r\n" not in head:
                chunk = self.sock.recv(1024)
                if not chunk:
                    raise BridgeError("connection closed during the handshake")
                head += chunk
        finally:
            self._trace("RX", "handshake", head)
        status, _, rest = head.partition(b"\r\n\r\n")
        first = status.split(b"\r\n")[0]
        if b" 101 " not in first:
            raise BridgeError("WebSocket refused: " + first.decode(errors="replace"))
        self._buf = rest

    def _read(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise BridgeError("connection closed")
            self._buf += chunk
        data, self._buf = self._buf[:n], self._buf[n:]
        return data

    def _send(self, opcode: int, payload: bytes = b"") -> None:
        mask = os.urandom(4)
        n = len(payload)
        head = bytes([0x80 | opcode])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        frame = head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        with self._send_lock:
            self._trace("TX", OPCODES.get(opcode, str(opcode)), payload)
            self.sock.sendall(frame)

    def send_text(self, text: str) -> None:
        self._send(0x1, text.encode("utf-8"))

    def send_binary(self, data: bytes) -> None:
        self._send(0x2, data)

    def ping(self, data: bytes = b"") -> None:
        self._send(0x9, data)

    def recv(self) -> str | None:
        """The next message as text; None when the server closed the socket.
        socket.timeout propagates (the caller decides how long to wait)."""
        data = self.recv_bytes()
        return None if data is None else data.decode("utf-8", "replace")

    def recv_bytes(self) -> bytes | None:
        """Like recv(), with the message's bytes as they are."""
        parts: list[bytes] = []
        while True:
            b0, b1 = self._read(2)
            opcode, fin = b0 & 0x0F, b0 & 0x80
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            mask = self._read(4) if b1 & 0x80 else b""
            what = OPCODES.get(opcode, f"unknown opcode {opcode}") + ("" if fin else " (more follows)")
            if len(self._buf) < n:  # a wrong length would leave us waiting here
                self._trace("RX", f"{what}: header announcing {n} bytes", None)
            payload = self._read(n)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            self._trace("RX", what, payload)
            if opcode == 0x8:  # close
                try:
                    self._send(0x8, payload[:2])
                except OSError:
                    pass
                return None
            if opcode == 0x9:  # ping
                self._send(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            parts.append(payload)
            if fin:
                return b"".join(parts)

    def close(self) -> None:
        try:
            self._send(0x8, struct.pack(">H", 1000))
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


# --- the monitor -----------------------------------------------------------------

@dataclass
class MonitorLine:
    can_id: int
    data: bytes


def parse_monitor_line(line: str) -> MonitorLine | int | None:
    """'0F6 1E FF 38' -> MonitorLine; '# dropped 5' -> 5; else None."""
    line = line.strip()
    if not line:
        return None
    if line.startswith("#"):
        parts = line.split()
        if len(parts) == 3 and parts[1] == "dropped" and parts[2].isdigit():
            return int(parts[2])
        return None
    parts = line.split()
    try:
        return MonitorLine(int(parts[0], 16), bytes(int(p, 16) for p in parts[1:]))
    except ValueError:
        return None


class BridgeMonitor:
    """Streams the bridge's destination/outgoing frames in a thread and hands
    each one to *on_frame(line, wall_time)*; *on_status(text)* gets status
    changes. stop() switches the monitor off on the bridge again."""

    def __init__(self, host: str, on_frame: Callable[[MonitorLine, float], None],
                 on_status: Callable[[str], None] = lambda s: None,
                 network: int = DESTINATION, direction: int = OUTGOING) -> None:
        self.host, self.on_frame, self.on_status = host, on_frame, on_status
        self.network, self.direction = network, direction
        self.dropped = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._ws: WebSocket | None = None

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="bridge-monitor", daemon=True)
        self._thread.start()

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def stop(self) -> None:
        self._stop.set()
        if self._ws:
            self._ws.close()
        if self._thread:
            self._thread.join(timeout=5)
        try:
            set_monitor(self.host, OFF, OFF)
        except BridgeError:
            pass

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._ws = WebSocket(self.host, "/ws?monitor=1")
                set_monitor(self.host, self.network, self.direction)
                self.on_status(f"bridge {self.host}: streaming")
                self._ws.sock.settimeout(1.0)
                while not self._stop.is_set():
                    try:
                        msg = self._ws.recv()
                    except socket.timeout:
                        continue
                    if msg is None:
                        raise BridgeError("the bridge closed the monitor")
                    now = time.time()
                    for line in msg.split("\n"):
                        parsed = parse_monitor_line(line)
                        if isinstance(parsed, MonitorLine):
                            self.on_frame(parsed, now)
                        elif isinstance(parsed, int):
                            self.dropped += parsed
            except (OSError, BridgeError, ValueError) as e:
                if self._stop.is_set():
                    break
                self.on_status(f"bridge {self.host}: {e}; retrying")
                self._stop.wait(3.0)
            finally:
                if self._ws:
                    self._ws.close()
                    self._ws = None
        self.on_status(f"bridge {self.host}: stopped")
