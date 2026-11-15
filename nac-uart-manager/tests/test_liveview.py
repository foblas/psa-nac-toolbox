"""Live view: touch encoding, and the NAC helper run for real in a local sh
against a small fake double-buffered framebuffer."""

from __future__ import annotations

import json
import shutil
import socket
import struct
import subprocess
import time
import urllib.request
from pathlib import Path

import pytest

from nac_manager import liveview as lv

SH = shutil.which("sh")
needs_sh = pytest.mark.skipif(not SH or not all(shutil.which(t) for t in ("dd", "md5sum", "gzip")),
                              reason="no POSIX tools")
W, H = 64, 48  # 4 bytes per pixel, stride 256, double-buffered (virtual height 96)


def events(data: bytes) -> list[tuple[int, int, int]]:
    return [struct.unpack_from("<IIHHi", data, o)[2:] for o in range(0, len(data), 16)]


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


def test_bands_cover_every_row():
    rows, bands = lv.bands_of(720, 24)
    assert rows == 30 and len(bands) == 24 and bands[-1] == (690, 30)
    rows, bands = lv.bands_of(50, 4)
    assert rows == 13 and bands[-1] == (39, 11) and sum(h for _, h in bands) == 50


class FakeNac:
    """Paths the helper uses on the NAC, mapped into a temp folder."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.sys = tmp / "sys"
        self.sys.mkdir()
        attrs = {"name": "TEST BG", "virtual_size": f"{W},{H * 2}", "bits_per_pixel": "32",
                 "stride": str(W * 4), "mode": f"U:{W}x{H}p-60", "pan": f"0,{H}"}
        for k, v in attrs.items():
            (self.sys / k).write_text(v + "\n")
        self.fb = tmp / "fb0"
        self.events = tmp / "event0"
        self.events.write_bytes(b"")
        self.write_frame(0, (10, 20, 30))  # back buffer
        self.write_frame(H, (200, 100, 50))  # shown (pan y = H)
        self.mapped_agent = tmp / "agent.sh"
        self.mapped_agent.write_text(self.mapped(lv.AGENT.read_text()), newline="\n")

    def write_frame(self, y0: int, rgb: tuple[int, int, int], rows: range | None = None) -> None:
        r, g, b = rgb
        data = bytearray(self.fb.read_bytes() if self.fb.exists() else bytes(W * 4 * H * 2))
        for y in rows or range(H):
            o = (y0 + y) * W * 4
            data[o:o + W * 4] = bytes((b, g, r, 255)) * W
        self.fb.write_bytes(bytes(data))

    def mapped(self, text: str) -> str:
        p = lambda q: q.as_posix()  # noqa: E731
        return (text.replace("/sys/class/graphics/fb$a/pan", p(self.sys / "pan"))
                .replace("/dev/fb$a", p(self.fb))
                .replace("/sys/class/graphics/fb0", p(self.sys))
                .replace("> /dev/input/event0", ">> /dev/input/event0")  # a file, not a device
                .replace("/dev/input/event0", p(self.events))
                .replace("usleep 5000", "sleep 0.005")  # no usleep in Git Bash
                .replace("/tmp/", p(self.tmp) + "/"))

    # NacSsh interface
    target, port = "root@fake", 2222

    def argv(self, command: str) -> list[str]:
        return [SH, "-c", self.mapped(command)]

    def run(self, command: str, input: bytes | None = None) -> bytes:
        return subprocess.run(self.argv(command), input=input or b"", capture_output=True).stdout


@pytest.fixture
def nac(tmp_path, monkeypatch):
    if not SH:
        pytest.skip("no sh")
    fake = FakeNac(tmp_path)
    monkeypatch.setattr(lv, "AGENT", fake.mapped_agent)
    return fake


@needs_sh
def test_poll_fetches_only_changed_bands_and_touch_reaches_the_device(nac, monkeypatch):
    monkeypatch.setattr(lv, "MIN_PRESS", 0.0)
    view = lv.LiveView(nac, fb=0, bands=4)  # type: ignore[arg-type]
    screen = view.start()
    try:
        assert screen.info.height == H and screen.rows == 12
        assert view.poll() == [0, 1, 2, 3]
        assert screen.rgba[:4] == bytes((200, 100, 50, 255))  # the shown buffer, not the back one
        assert view.poll() == []  # nothing changed
        nac.write_frame(H, (0, 255, 0), rows=range(25, 30))  # inside band 2 (rows 24..35)
        assert view.poll() == [2]
        o = 26 * W * 4
        assert screen.rgba[o:o + 4] == bytes((0, 255, 0, 255)) and screen.band_version[2] == screen.version
        band = screen.band_rgba(2)
        assert len(band) == 12 * W * 4 and band[:4] == bytes((200, 100, 50, 255))
        png = screen.band_png(2)
        assert png.startswith(b"\x89PNG")

        view.touch("down", W - 1, 0)
        view.touch("up", W - 1, 0)
        sent = events(nac.events.read_bytes())
        assert (lv.EV_ABS, lv.ABS_MT_POSITION_X, lv.TOUCH_MAX) in sent
        assert (lv.EV_ABS, lv.ABS_MT_TRACKING_ID, -1) in sent
    finally:
        view.stop()


@needs_sh
def test_short_clicks_are_held_long_enough(nac):
    view = lv.LiveView(nac, fb=0, bands=4)  # type: ignore[arg-type]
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


@needs_sh
def test_web_server_serves_state_bands_and_touches(nac, monkeypatch):
    monkeypatch.setattr(lv, "MIN_PRESS", 0.0)
    port = free_port()
    server = lv.LiveViewServer(nac, fb=0, web_port=port)  # type: ignore[arg-type]
    server.start()
    try:
        base = f"http://127.0.0.1:{port}"
        assert b"NAC live view" in urllib.request.urlopen(base + "/", timeout=10).read()
        state = json.load(urllib.request.urlopen(base + "/state?v=0", timeout=20))
        assert state["width"] == W and state["touch"] and len(state["bands"]) == len(lv.bands_of(H)[1])
        assert state["version"] >= 1 and state["session"] == lv.SESSION
        b0 = state["bands"][0]
        band = urllib.request.urlopen(f"{base}/band?i=0&v={b0['v']}", timeout=10).read()
        assert len(band) == b0["h"] * W * 4  # raw RGBA for the canvas
        assert urllib.request.urlopen(f"{base}/band.png?i=0", timeout=10).read().startswith(b"\x89PNG")
        req = urllib.request.Request(base + "/touch", data=json.dumps({"t": "down", "x": 1, "y": 1}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        assert urllib.request.urlopen(req, timeout=10).status == 204
        assert (lv.EV_KEY, lv.BTN_TOUCH, 1) in events(nac.events.read_bytes())
        bad = urllib.request.Request(base + "/touch", data=b'{"t": "nope", "x": 1, "y": 1}', method="POST")
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(bad, timeout=10)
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
