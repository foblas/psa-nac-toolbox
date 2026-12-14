"""The bridge's monitor (a small WebSocket client against a fake server), the
bridge <-> NAC comparison, and the VUC tab's Bridge view."""

from __future__ import annotations

import base64
import hashlib
import json
import socket
import struct
import threading
import time

import pytest

from nac_manager import bridge, canmon


def test_parse_monitor_line():
    m = bridge.parse_monitor_line("0F6 1E FF 38 31 0F FF FF 00 ")
    assert isinstance(m, bridge.MonitorLine) and m.can_id == 0x0F6 and m.data == bytes.fromhex("1eff38310fffff00")
    assert bridge.parse_monitor_line("126 00 10 00").data == b"\x00\x10\x00"
    assert bridge.parse_monitor_line("# dropped 7") == 7
    assert bridge.parse_monitor_line("") is None and bridge.parse_monitor_line("zz 00") is None


# --- a fake WebSocket server -------------------------------------------------------------

def _frame(opcode: int, payload: bytes, fin: bool = True) -> bytes:
    head = bytes([(0x80 if fin else 0) | opcode])
    n = len(payload)
    if n < 126:
        head += bytes([n])
    elif n < 65536:
        head += bytes([126]) + struct.pack(">H", n)
    else:
        head += bytes([127]) + struct.pack(">Q", n)
    return head + payload


class FakeServer:
    """Accepts one WebSocket client, then sends *frames* (bytes), records what
    the client sent back (unmasked payloads by opcode)."""

    def __init__(self, frames: list[bytes], status: str = "101 Switching Protocols") -> None:
        self.frames, self.status = frames, status
        self.received: list[tuple[int, bytes]] = []
        self.path = ""
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        conn, _ = self.sock.accept()
        conn.settimeout(5)
        head = b""
        while b"\r\n\r\n" not in head:
            head += conn.recv(1024)
        self.path = head.split(b" ")[1].decode()
        key = [line.split(b": ")[1] for line in head.split(b"\r\n") if line.lower().startswith(b"sec-websocket-key")][0]
        accept = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
        conn.sendall(f"HTTP/1.1 {self.status}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                     f"Sec-WebSocket-Accept: {accept.decode()}\r\n\r\n".encode())
        for f in self.frames:
            conn.sendall(f)
        try:  # read what the client sends (pong, close)
            buf = b""
            while True:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                buf += chunk
                while len(buf) >= 6:
                    op, n = buf[0] & 0x0F, buf[1] & 0x7F
                    if len(buf) < 6 + n:
                        break
                    mask, payload = buf[2:6], buf[6:6 + n]
                    self.received.append((op, bytes(b ^ mask[i % 4] for i, b in enumerate(payload))))
                    buf = buf[6 + n:]
        except OSError:
            pass
        conn.close()


def test_websocket_client_reads_text_pings_and_close():
    srv = FakeServer([
        _frame(0x1, b"0F6 1E FF\n"),
        _frame(0x9, b"hi"),                                   # ping: answered with a pong
        _frame(0x1, b"036 40 ", fin=False), _frame(0x0, b"00\n"),  # fragmented
        _frame(0x1, b"x" * 300),                             # 16-bit length
        _frame(0x8, struct.pack(">H", 1000)),
    ])
    ws = bridge.WebSocket("127.0.0.1", "/ws?monitor=1", port=srv.port)
    assert ws.recv() == "0F6 1E FF\n"
    assert ws.recv() == "036 40 00\n"
    assert ws.recv() == "x" * 300
    assert ws.recv() is None  # closed by the server
    ws.close()
    time.sleep(0.2)
    assert srv.path == "/ws?monitor=1"
    assert (0xA, b"hi") in srv.received  # the pong


def test_websocket_refused():
    srv = FakeServer([], status="404 Not Found")
    with pytest.raises(bridge.BridgeError, match="404"):
        bridge.WebSocket("127.0.0.1", "/ws", port=srv.port)


def test_api_command(monkeypatch):
    srv = FakeServer([_frame(0x1, b'{"ok": true, "data": null}')])
    real_ws = bridge.WebSocket
    monkeypatch.setattr(bridge, "WebSocket", lambda host, path, timeout=5.0: real_ws(host, path, port=srv.port))
    bridge.multimedia("127.0.0.1", "volumeUp")
    time.sleep(0.2)
    assert srv.path == "/?api=1"
    sent = [json.loads(p) for op, p in srv.received if op == 0x1]
    assert sent == [{"method": "POST", "path": "multimediaControl", "data": {"action": "volumeUp"}}]

    srv = FakeServer([_frame(0x1, b'{"ok": false, "error": "A remote button press is already in progress."}')])
    with pytest.raises(bridge.BridgeError, match="already in progress"):
        bridge.multimedia("127.0.0.1", "volumeUp")


def test_monitor_feeds_frames_and_switches_off(monkeypatch):
    srv = FakeServer([_frame(0x1, b"0F6 1E FF\n036 40 00\n# dropped 3\n")])
    calls = []
    monkeypatch.setattr(bridge, "set_monitor", lambda host, n, d: calls.append((n, d)))
    real_ws = bridge.WebSocket
    monkeypatch.setattr(bridge, "WebSocket", lambda host, path: real_ws(host, path, port=srv.port))
    got = []
    mon = bridge.BridgeMonitor("127.0.0.1", lambda f, t: got.append((f.can_id, f.data)))
    mon.start()
    for _ in range(50):
        if len(got) == 2:
            break
        time.sleep(0.05)
    mon.stop()
    assert got == [(0x0F6, b"\x1e\xff"), (0x036, b"\x40\x00")]
    assert mon.dropped == 3
    assert calls[0] == (bridge.DESTINATION, bridge.OUTGOING) and calls[-1] == (bridge.OFF, bridge.OFF)


# --- the comparison ---------------------------------------------------------------------------

def _nac(link: canmon.LinkCompare, can_id: int, data: bytes, wall: float) -> None:
    f = canmon.CanFrame(int(wall * 1000), can_id, data)
    link.nac.add(f, wall)
    link.nac.listener(f, wall)


def test_link_delivered_missed_overtaken_and_early():
    link = canmon.LinkCompare(canmon.spy_monitor())
    link.bridge_frame(0x161, b"\xff", 10.0)          # first sight: not a change
    link.bridge_frame(0x161, b"\x32", 11.0)          # change ...
    _nac(link, 0x161, b"\x32", 11.03)                # ... delivered after 30 ms
    _nac(link, 0x036, b"\x01", 12.0)                 # the NAC's copy arrives first ...
    link.bridge_frame(0x036, b"\x00", 11.9)
    link.bridge_frame(0x036, b"\x01", 12.05)         # ... the bridge's report 50 ms later
    link.bridge_frame(0x0E6, b"\x00", 13.0)
    link.bridge_frame(0x0E6, b"\x01", 13.1)          # overtaken by \x02
    link.bridge_frame(0x0E6, b"\x02", 13.2)
    _nac(link, 0x0E6, b"\x02", 13.25)
    link.bridge_frame(0x2A1, b"\x7d", 14.0)
    link.bridge_frame(0x2A1, b"\x00", 14.1)          # never reaches the NAC
    link.sweep(14.1 + canmon.DELIVERY_TIMEOUT_S + 1)
    done, _ = link.deliveries_since(0)
    lat = {d.can_id: d.latency_ms for d in done}
    assert round(lat[0x161]) == 30 and round(lat[0x036]) == -50 and round(lat[0x0E6]) == 50
    assert lat[0x2A1] is None
    rows = {r.can_id: r for r in link.rows()}
    assert rows[0x0E6].delivered == 1 and rows[0x0E6].overtaken == 1 and rows[0x0E6].missed == 0
    assert rows[0x2A1].forwarding == "not forwarded" and rows[0x2A1].status == "not seen yet"
    assert rows[0x161].status == "same" and rows[0x161].last_latency_ms == pytest.approx(30, abs=1)


def test_link_novel_and_statuses():
    link = canmon.LinkCompare(canmon.spy_monitor())
    for i, v in enumerate((b"\xbc", b"\xfc", b"\x7c", b"\xbc")):  # cycles (multiplexed)
        link.bridge_frame(0x120, v, 20.0 + i)
        _nac(link, 0x120, v, 20.01 + i)
    done, _ = link.deliveries_since(0)
    assert [d.novel for d in done] == [True, True, False]
    _nac(link, 0x3F0, b"\x01", 30.0)
    link.bridge_frame(0x0F6, b"\x01", 30.0)
    _nac(link, 0x0F6, b"\x02", 30.1)
    rows = {r.can_id: r for r in link.rows()}
    assert rows[0x3F0].status == "NAC only" and rows[0x0F6].status == "differs"


def test_steering_wheel_keys():
    assert canmon.steering_key(b"\x0c\x7d\x00") == ("mute", 0x1B)
    assert canmon.steering_key(b"\x08\x7d\x00") == ("volume +", 0x0C)
    assert canmon.steering_key(b"\x00\x7d\x40") == ("source", 0x11)
    assert canmon.steering_key(b"\x00\x7d\x00") is None

    link = canmon.LinkCompare(canmon.spy_monitor())
    key = link.nac.key_listener
    link.bridge_frame(0x21F, b"\x00\x7d\x00", 40.0)   # released: nothing to follow
    link.bridge_frame(0x21F, b"\x08\x7d\x00", 41.0)   # volume + pressed ...
    link.bridge_frame(0x21F, b"\x08\x7d\x00", 41.1)   # ... held: same press
    key(0x0C, 0x00, 41.02)                            # ... arrives as vuc_key 0C after 20 ms
    key(0x0C, 0x10, 41.2)                             # later states are ignored
    link.bridge_frame(0x21F, b"\x00\x7d\x00", 41.5)
    key(0x0D, 0x00, 42.0)                             # volume - reaches the NAC first ...
    link.bridge_frame(0x21F, b"\x04\x7d\x00", 42.04)  # ... than the bridge's report
    link.bridge_frame(0x21F, b"\x00\x7d\x00", 42.5)
    link.bridge_frame(0x21F, b"\x80\x7d\x00", 43.0)   # next: never arrives
    link.sweep(43.0 + canmon.DELIVERY_TIMEOUT_S + 1)
    done, _ = link.deliveries_since(0)
    got = [(d.key, d.key_code, None if d.latency_ms is None else round(d.latency_ms)) for d in done]
    assert got == [("volume +", 0x0C, 20), ("volume -", 0x0D, -40), ("next", 0x0A, None)]
    row = {r.can_id: r for r in link.rows()}[0x21F]
    assert row.status == "as keys" and row.forwarding == "as vuc_key"
    assert row.delivered == 2 and row.missed == 1


async def test_bridge_view(tmp_path):
    from textual.widgets import Checkbox, DataTable, RichLog, Static
    from nac_manager.config import AppConfig
    from nac_manager.tui.app import NACManagerApp

    cfg = AppConfig()
    cfg.journal.path = str(tmp_path / "j.db")
    app = NACManagerApp(cfg)
    async with app.run_test(size=(170, 50)) as pilot:
        await pilot.press("f11")
        screen = app.query_one("VucScreen")
        app.query_one("#can-bridge", Checkbox).value = True  # no [bridge] host: says so
        await pilot.pause(0.3)
        assert "bridge" in str(app.query_one("#can-status", Static).render())
        assert not app.query_one("#can-bridge", Checkbox).value

        link = screen.link
        link.bridge_frame(0x161, b"\xff\xff", 40.0)
        link.bridge_frame(0x161, b"\x00\x32", 41.0)
        _nac(link, 0x161, b"\x00\x32", 41.02)
        link.bridge_frame(0x0A2, b"\x00", 41.0)
        app.query_one("#vuc-views").active = "vuc-cmp"
        screen._refresh(force=True)
        await pilot.pause(0.3)
        table = app.query_one("#cmp-table", DataTable)
        assert table.row_count == 2
        assert str(table.get_row("161")[1]) == "same" and str(table.get_row("0A2")[1]) == "not seen yet"
        log = " | ".join(s.text for s in app.query_one("#cmp-log", RichLog).lines)
        assert "161" in log and "got it after 20 ms" in log
