"""Live view: touch encoding, tile decoding, installing the NAC program, and
the PC side run against a stand-in for nac-liveview (fake_liveview_agent.py)
on a small fake double-buffered framebuffer."""

from __future__ import annotations

import hashlib
import json
import socket
import struct
import sys
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path

import pytest

from nac_manager import liveview as lv
from nac_manager import remote_files

FAKE_AGENT = Path(__file__).with_name("fake_liveview_agent.py")
W, H = 300, 100  # 3 x 3 tiles of 128 x 48, the last ones partial; 4 bytes per pixel


def events(data: bytes) -> list[tuple[int, int, int]]:
    return [struct.unpack_from("<IIHHi", data, o)[2:] for o in range(0, len(data), 16)]


def deflate(data: bytes) -> bytes:
    z = zlib.compressobj(6, zlib.DEFLATED, -15)
    return z.compress(data) + z.flush()


def test_touch_coordinates_cover_the_screen():
    assert lv.to_touch(0, 0, 1920, 720) == (0, 0)
    assert lv.to_touch(1919, 719, 1920, 720) == (799, 799)
    assert lv.to_touch(383, 42, 1920, 720) == (159, 47)  # the back arrow, tapped on the NAC
    assert lv.to_touch(5000, -3, 1920, 720) == (799, 0)  # clamped


def test_touch_events_follow_multitouch_protocol_b():
    down = events(lv.touch_events("down", 10, 20))
    move = events(lv.touch_events("move", 11, 21))
    up = events(lv.touch_events("up", 0, 0))
    assert (lv.EV_ABS, lv.ABS_MT_POSITION_X, 10) in down and (lv.EV_KEY, lv.BTN_TOUCH, 1) in down
    tracking = [v for t, c, v in down if c == lv.ABS_MT_TRACKING_ID]
    assert tracking and tracking[0] >= 0
    assert (lv.EV_ABS, lv.ABS_MT_POSITION_Y, 21) in move
    assert (lv.EV_ABS, lv.ABS_MT_TRACKING_ID, -1) in up and (lv.EV_KEY, lv.BTN_TOUCH, 0) in up
    assert all(e[-1] == (lv.EV_SYN, 0, 0) for e in (down, move, up))
    with pytest.raises(ValueError):
        lv.touch_events("hover", 0, 0)


def test_multi_tap_puts_three_fingers_down_and_lifts_them():
    pts = [(100, 400), (125, 400), (150, 400)]
    down = events(lv.multi_tap_events("down", pts))
    up = events(lv.multi_tap_events("up", pts))
    ids = [v for t, c, v in down if c == lv.ABS_MT_TRACKING_ID]
    assert len(set(ids)) == 3 and all(i >= 0 for i in ids)
    assert [v for t, c, v in down if c == lv.ABS_MT_SLOT] == [0, 1, 2]
    assert [v for t, c, v in down if c == lv.ABS_MT_POSITION_X] == [100, 125, 150]
    assert (lv.EV_KEY, lv.BTN_TOOL_TRIPLETAP, 1) in down and (lv.EV_KEY, lv.BTN_TOUCH, 1) in down
    assert [v for t, c, v in up if c == lv.ABS_MT_TRACKING_ID] == [-1, -1, -1]
    assert (lv.EV_KEY, lv.BTN_TOOL_TRIPLETAP, 0) in up and down[-1] == up[-1] == (lv.EV_SYN, 0, 0)
    with pytest.raises(ValueError):
        lv.multi_tap_events("move", pts)


def test_screen_bands_are_tile_rows_and_tiles_apply_with_xor():
    s = lv.Screen(lv.FrameInfo(0, W, H, 32, W * 4, 128, 48))
    assert s.cols == 3 and s.bands == [(0, 48), (48, 48), (96, 4)]
    assert s.tile_box(2, 2) == (256, 96, 44, 4)
    with pytest.raises(lv.LiveViewError):
        s.tile_box(3, 0)
    tile = bytes((10, 20, 30)) * (44 * 4)
    s.apply(2, 2, False, deflate(tile))
    o = (96 * W + 256) * 4
    assert s.rgba[o:o + 4] == bytes((10, 20, 30, 255))
    delta = bytearray(len(tile))
    delta[0:3] = bytes((1, 1, 1))  # only the first pixel changes
    s.apply(2, 2, True, deflate(bytes(delta)))
    assert s.rgba[o:o + 8] == bytes((11, 21, 31, 255, 10, 20, 30, 255))
    with pytest.raises(lv.LiveViewError):
        s.apply(2, 2, False, deflate(b"short"))
    s.blacken(2, 2)
    assert s.rgba[o:o + 4] == bytes((0, 0, 0, 255))


class FakeSsh:
    """Records commands; answers sha256sum with whatever *have* holds."""

    def __init__(self, have: str = "") -> None:
        self.have = have
        self.commands: list[str] = []
        self.uploaded = b""

    def run(self, command: str, input: bytes | None = None) -> bytes:
        self.commands.append(command)
        if input:
            self.uploaded = input
            self.have = hashlib.sha256(input).hexdigest()
        return f"{self.have}  {lv.AGENT_BIN}\n".encode() if command.startswith("sha256sum") else b""


def test_agent_is_copied_only_when_missing_or_different():
    want = hashlib.sha256(remote_files.read(lv.AGENT_BIN)).hexdigest()
    ssh = FakeSsh(have=want)
    lv.ensure_agent(ssh)  # type: ignore[arg-type]
    assert len(ssh.commands) == 1 and not ssh.uploaded
    ssh = FakeSsh(have="")
    lv.ensure_agent(ssh)  # type: ignore[arg-type]
    assert ssh.uploaded == remote_files.read(lv.AGENT_BIN)
    upload = ssh.commands[1]
    assert ".part" in upload and want in upload and "chmod 755" in upload


class FakeNac:
    """A framebuffer file, its pan file and a touch 'device', for the stand-in agent."""

    def __init__(self, tmp: Path) -> None:
        self.fb = tmp / "fb0"
        self.pan = tmp / "pan"
        self.events = tmp / "event0"
        self.events.write_bytes(b"")
        self.gestures = tmp / "event01"  # the stand-in's touch device 1
        self.gestures.write_bytes(b"")
        self.fb.write_bytes(bytes(W * 4 * H * 2))
        self.write_frame(0, (10, 20, 30))  # back buffer
        self.write_frame(H, (200, 100, 50))  # shown (pan y = H)
        self.show(H)

    def show(self, y: int) -> None:
        self.pan.write_text(f"0,{y}\n")

    def write_frame(self, y0: int, rgb: tuple[int, int, int], rows: range | None = None,
                    cols: range | None = None) -> None:
        r, g, b = rgb
        data = bytearray(self.fb.read_bytes())
        for y in rows or range(H):
            for x in cols or range(W):
                o = ((y0 + y) * W + x) * 4
                data[o:o + 4] = bytes((b, g, r, 255))
        self.fb.write_bytes(bytes(data))

    # NacSsh interface
    target, port = "root@fake", 2222

    def argv(self, command: str) -> list[str]:
        assert lv.AGENT_BIN in command
        return [sys.executable, str(FAKE_AGENT), str(self.fb), str(self.pan), str(self.events), str(W), str(H)]


@pytest.fixture
def nac(tmp_path, monkeypatch):
    monkeypatch.setattr(lv, "ensure_agent", lambda ssh: None)
    return FakeNac(tmp_path)


def pixel(screen: lv.Screen, x: int, y: int) -> bytes:
    o = (y * W + x) * 4
    return bytes(screen.rgba[o:o + 4])


def test_poll_fetches_only_changed_tiles_and_touch_reaches_the_device(nac, monkeypatch):
    monkeypatch.setattr(lv, "MIN_PRESS", 0.0)
    view = lv.LiveView(nac, fb=0, full_colour=True)  # type: ignore[arg-type]
    screen = view.start()
    try:
        assert (screen.info.width, screen.info.height, screen.info.tile_w) == (W, H, 128)
        assert len(view.poll()) == 9
        assert pixel(screen, 0, 0) == bytes((200, 100, 50, 255))  # the shown buffer, not the back one
        assert view.poll() == []  # nothing changed
        nac.write_frame(H, (0, 255, 0), rows=range(60, 62), cols=range(140, 150))  # inside tile (1, 1)
        assert view.poll() == [(1, 1)]
        assert pixel(screen, 141, 61) == bytes((0, 255, 0, 255)) and pixel(screen, 160, 61)[0] == 200
        assert screen.band_version[1] == screen.version
        band = screen.band_rgba(1)
        assert len(band) == 48 * W * 4 and band[:4] == bytes((200, 100, 50, 255))
        assert screen.band_png(1).startswith(b"\x89PNG")
        assert "1 tiles" in view.last_update

        view.touch("down", W - 1, 0)
        view.touch("up", W - 1, 0)
        sent = events(nac.events.read_bytes())
        assert (lv.EV_ABS, lv.ABS_MT_POSITION_X, lv.TOUCH_MAX) in sent
        assert (lv.EV_ABS, lv.ABS_MT_TRACKING_ID, -1) in sent
        assert nac.gestures.read_bytes() == b""  # one finger: the touchscreen only

        start = time.monotonic()
        view.multi_tap(W - 1, 50)  # near the edge: the fingers stay on the screen
        assert time.monotonic() - start >= lv.MIN_PRESS
        tap = events(nac.gestures.read_bytes())
        xs = [v for t, c, v in tap if c == lv.ABS_MT_POSITION_X]
        assert len(xs) == 3 and max(xs) == lv.TOUCH_MAX and xs == sorted(xs)
        assert (lv.EV_KEY, lv.BTN_TOOL_TRIPLETAP, 0) in tap
        assert len(events(nac.events.read_bytes())) == len(sent)  # nothing more on the touchscreen
    finally:
        view.stop()


def test_colour_switch_resends_and_clears_tiles_that_turned_black(nac):
    view = lv.LiveView(nac, fb=0, full_colour=True)  # type: ignore[arg-type]
    screen = view.start()
    try:
        nac.write_frame(H, (3, 3, 3), cols=range(0, 128))  # very dark: black with 5 bits
        view.poll()
        assert pixel(screen, 5, 5) == bytes((3, 3, 3, 255))
        view.set_full_colour(False)
        got = view.poll()
        assert (0, 0) not in got and len(got) == 6  # column 0 is black now: not sent
        assert pixel(screen, 5, 5) == bytes((0, 0, 0, 255))  # ...but cleared on the PC
        assert pixel(screen, 200, 5) == bytes((200 & 0xF8, 100 & 0xF8, 50 & 0xF8, 255))
    finally:
        view.stop()


def test_short_clicks_are_held_long_enough(nac):
    view = lv.LiveView(nac, fb=0)  # type: ignore[arg-type]
    view.start()
    try:
        start = time.monotonic()
        view.touch("down", 1, 1)
        view.touch("up", 1, 1)
        assert time.monotonic() - start >= lv.MIN_PRESS
    finally:
        view.stop()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_web_server_serves_state_bands_touches_and_colour(nac, monkeypatch):
    monkeypatch.setattr(lv, "MIN_PRESS", 0.0)
    port = free_port()
    server = lv.LiveViewServer(nac, fb=0, web_port=port)  # type: ignore[arg-type]
    server.start()
    try:
        base = f"http://127.0.0.1:{port}"
        assert b"NAC live view" in urllib.request.urlopen(base + "/", timeout=10).read()
        state = json.load(urllib.request.urlopen(base + "/state?v=0", timeout=20))
        assert state["width"] == W and state["touch"] and len(state["bands"]) == 3
        assert state["version"] >= 1 and state["session"] == lv.SESSION and state["bits"] == lv.FAST_BITS
        b0 = state["bands"][0]
        band = urllib.request.urlopen(f"{base}/band?i=0&v={b0['v']}", timeout=10).read()
        assert len(band) == b0["h"] * W * 4  # raw RGBA for the canvas
        assert urllib.request.urlopen(f"{base}/band.png?i=0", timeout=10).read().startswith(b"\x89PNG")
        req = urllib.request.Request(base + "/touch", data=json.dumps({"t": "down", "x": 1, "y": 1}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        assert urllib.request.urlopen(req, timeout=10).status == 204
        assert (lv.EV_KEY, lv.BTN_TOUCH, 1) in events(nac.events.read_bytes())
        tap3 = urllib.request.Request(base + "/touch", data=b'{"t": "tap3", "x": 150, "y": 50}', method="POST")
        assert urllib.request.urlopen(tap3, timeout=10).status == 204
        assert (lv.EV_KEY, lv.BTN_TOOL_TRIPLETAP, 1) in events(nac.gestures.read_bytes())
        page = urllib.request.urlopen(base + "/", timeout=10).read()
        assert b'id="shot"' in page and b"contextmenu" in page
        bad = urllib.request.Request(base + "/touch", data=b'{"t": "nope", "x": 1, "y": 1}', method="POST")
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(bad, timeout=10)
        colour = urllib.request.Request(base + "/colour", data=b'{"full": true}', method="POST")
        assert urllib.request.urlopen(colour, timeout=10).status == 204
        assert server.view.bits == 8
    finally:
        server.stop()


def test_live_view_task_needs_only_ssh():
    import nac_manager.app  # noqa: F401  registers the actions
    from nac_manager.models import DangerLevel
    from nac_manager.tasks import coerce_values, get_task

    task = get_task("live_view")
    values, errors = coerce_values(task, {"nac_ip": "192.168.100.29"})
    assert errors == {} and not task.needs_console() and task.danger(values) == DangerLevel.LOW
    plan = task.plans(values, None)[0][1]  # type: ignore[arg-type]
    assert any("8765" in c for c in plan.host_commands) and plan.warnings
