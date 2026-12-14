"""Live view of a NAC display in the browser, with remote touch.

    python -m nac_manager.liveview [--host IP] [--port 2222] [--fb 0] [--web-port 8765] [--full-colour]

opens http://127.0.0.1:8765: the NAC's screen, refreshed as it changes, and
mouse clicks/drags on it are sent to the NAC as touches.

How it works:
- nac-liveview (nac/tools/liveview/, a small native program, copied to
  /Data/mnt-wt/custom/bin when it's missing or a different build) runs on the
  NAC over an SSH session. It keeps a copy of what it has sent, and on each
  request answers with the 128x48 tiles that changed since: compressed with its
  own deflate encoder on 4 threads, as an XOR with the old tile when most of
  the tile stayed the same. A check that finds nothing reads only every 4th
  row (~10 ms); it then looks again every 50 ms for up to a second before
  answering, so an idle screen costs one round trip a second.
- Colours are cut to 5 bits per channel by default (a full repaint is ~85 kB
  instead of ~300 kB; the NAC's Wi-Fi is the slow part). Full colour is a
  switch on the page.
- Touches go through a second session, so they never wait behind a frame.
  They are written to /dev/input/event0 ("Continental Local Gestures", the
  touchscreen device the Wayland compositor reads) as multi-touch protocol
  B events. The touch driver (lvds_ts.ko) registers ABS_MT_POSITION_X/Y with
  a range of 0..799 on both axes, stretched over the whole display, so
  screen pixels are scaled to that range.
- A right-click is a three-finger tap (opens the home menu). Multi-finger
  touches don't go to event0: the touch driver sends them to
  /dev/input/event1 ("Continental Global Gestures"), which only the HMI
  (HMIInternalApplication) reads, so that's where they are written.
- The browser gets each changed row of tiles as raw RGBA over localhost and
  draws it on a canvas. The server listens on 127.0.0.1 only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import struct
import subprocess
import sys
import threading
import time
import webbrowser
import zlib
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterator
from urllib.parse import parse_qs, urlparse

from nac_manager import remote_files
from nac_manager.nac_ssh import DEFAULT_HOST, DEFAULT_PORT, NacSsh, SshError
from nac_manager.screenshot import encode_png

AGENT_BIN = "/Data/mnt-wt/custom/bin/nac-liveview"
# Part of every band URL: versions restart at 1 with each server, and the
# browser must not show a cached band from an earlier run.
SESSION = str(int(time.time() * 1000))
FAST_BITS = 5  # colour bits per channel by default
WAIT_MS = 1000  # the NAC answers at once when something changed, else after this
CHECK_MS = 50  # how often it looks meanwhile
TOUCH_MAX = 799  # lvds_ts.ko: input_set_abs_params(ABS_MT_POSITION_X/Y, 0, 799, 0, 0)
TOUCH_DEVICE = "/dev/input/event0"
GESTURES_DEVICE = "/dev/input/event1"  # multi-finger touches (nac-liveview's touch device 1)
TAP_FINGERS = 3  # a three-finger tap opens the home menu
FINGER_GAP = 60  # screen pixels between the fingers of a multi-tap
MIN_PRESS = 0.08  # seconds a touch is held at least (see LiveView.touch)

# linux/input-event-codes.h
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
ABS_X, ABS_Y = 0x00, 0x01
ABS_MT_SLOT, ABS_MT_POSITION_X, ABS_MT_POSITION_Y, ABS_MT_TRACKING_ID = 0x2F, 0x35, 0x36, 0x39
BTN_TOOL_FINGER, BTN_TOUCH = 0x145, 0x14A
BTN_TOOL_TRIPLETAP = 0x14E


class LiveViewError(SshError):
    pass


def input_event(etype: int, code: int, value: int) -> bytes:
    """struct input_event on 32-bit ARM: timeval (2 x 32 bit), u16 type, u16 code, s32 value.
    The kernel stamps the time itself."""
    return struct.pack("<IIHHi", 0, 0, etype, code, value)


def to_touch(px: float, py: float, width: int, height: int) -> tuple[int, int]:
    """Screen pixel -> touch coordinate (0..TOUCH_MAX on both axes)."""
    def scale(v: float, size: int) -> int:
        return max(0, min(TOUCH_MAX, round(v * TOUCH_MAX / max(1, size - 1))))
    return scale(px, width), scale(py, height)


_tracking_id = 1000


def touch_events(kind: str, x: int, y: int) -> bytes:
    """One finger (slot 0), protocol B: kind is down, move or up. x, y in touch units."""
    global _tracking_id
    ev = input_event
    if kind == "down":
        _tracking_id = (_tracking_id + 1) % 65535
        return b"".join([ev(EV_ABS, ABS_MT_SLOT, 0), ev(EV_ABS, ABS_MT_TRACKING_ID, _tracking_id),
                         ev(EV_ABS, ABS_MT_POSITION_X, x), ev(EV_ABS, ABS_MT_POSITION_Y, y),
                         ev(EV_KEY, BTN_TOUCH, 1), ev(EV_KEY, BTN_TOOL_FINGER, 1),
                         ev(EV_ABS, ABS_X, x), ev(EV_ABS, ABS_Y, y), ev(EV_SYN, 0, 0)])
    if kind == "move":
        return b"".join([ev(EV_ABS, ABS_MT_SLOT, 0), ev(EV_ABS, ABS_MT_POSITION_X, x),
                         ev(EV_ABS, ABS_MT_POSITION_Y, y), ev(EV_ABS, ABS_X, x), ev(EV_ABS, ABS_Y, y),
                         ev(EV_SYN, 0, 0)])
    if kind == "up":
        return b"".join([ev(EV_ABS, ABS_MT_SLOT, 0), ev(EV_ABS, ABS_MT_TRACKING_ID, -1),
                         ev(EV_KEY, BTN_TOUCH, 0), ev(EV_KEY, BTN_TOOL_FINGER, 0), ev(EV_SYN, 0, 0)])
    raise ValueError(f"unknown touch kind {kind!r}")


def multi_tap_events(kind: str, points: list[tuple[int, int]]) -> bytes:
    """Several fingers (slots 0..n-1) down or up together, protocol B. Points in touch units."""
    global _tracking_id
    ev = input_event
    tool = BTN_TOOL_TRIPLETAP if len(points) == 3 else BTN_TOOL_FINGER
    out = []
    if kind == "down":
        for slot, (x, y) in enumerate(points):
            _tracking_id = (_tracking_id + 1) % 65535
            out += [ev(EV_ABS, ABS_MT_SLOT, slot), ev(EV_ABS, ABS_MT_TRACKING_ID, _tracking_id),
                    ev(EV_ABS, ABS_MT_POSITION_X, x), ev(EV_ABS, ABS_MT_POSITION_Y, y)]
        out += [ev(EV_KEY, BTN_TOUCH, 1), ev(EV_KEY, tool, 1),
                ev(EV_ABS, ABS_X, points[0][0]), ev(EV_ABS, ABS_Y, points[0][1]), ev(EV_SYN, 0, 0)]
    elif kind == "up":
        for slot in range(len(points)):
            out += [ev(EV_ABS, ABS_MT_SLOT, slot), ev(EV_ABS, ABS_MT_TRACKING_ID, -1)]
        out += [ev(EV_KEY, BTN_TOUCH, 0), ev(EV_KEY, tool, 0), ev(EV_SYN, 0, 0)]
    else:
        raise ValueError(f"unknown touch kind {kind!r}")
    return b"".join(out)


def ensure_agent(ssh: NacSsh) -> None:
    """Copy nac-liveview to the NAC if it isn't there or is a different build."""
    data = remote_files.read(AGENT_BIN)
    want = hashlib.sha256(data).hexdigest()
    path = shlex.quote(AGENT_BIN)
    check = f"sha256sum {path} 2>/dev/null || true"  # missing: no hash, not an error
    if want in ssh.run(check).decode(errors="replace"):
        return
    part = shlex.quote(AGENT_BIN + ".part")
    ssh.run(f"mkdir -p {shlex.quote(AGENT_BIN.rsplit('/', 1)[0])} && cat > {part} && chmod 755 {part} "
            f"&& [ \"$(sha256sum {part} | cut -c1-64)\" = {want} ] && mv -f {part} {path}", input=data)
    if want not in ssh.run(check).decode(errors="replace"):
        raise LiveViewError(f"copying {AGENT_BIN} to the NAC failed")


@dataclass
class FrameInfo:
    """The geometry nac-liveview reports for a framebuffer."""
    index: int
    width: int
    height: int
    bpp: int
    stride: int
    tile_w: int
    tile_h: int

    @property
    def name(self) -> str:
        return f"fb{self.index}"


class Agent:
    """nac-liveview on the NAC, over one SSH session."""

    def __init__(self, ssh: NacSsh) -> None:
        self._ssh = ssh
        self._proc: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        # nice: the NAC's own programs come first
        self._proc = subprocess.Popen(self._ssh.argv(f"exec nice -n 10 {AGENT_BIN}"), stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags)

    def _pipes(self) -> subprocess.Popen[bytes]:
        proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None or proc.stdout is None:
            err = proc.stderr.read().decode(errors="replace").strip() if proc and proc.stderr else ""
            raise LiveViewError(f"live view session ended{': ' + err if err else ''}")
        return proc

    def _send(self, line: str, payload: bytes = b"") -> subprocess.Popen[bytes]:
        proc = self._pipes()
        try:
            assert proc.stdin is not None
            proc.stdin.write(line.encode() + b"\n" + payload)
            proc.stdin.flush()
        except OSError as e:
            raise LiveViewError(f"live view session: {e}") from e
        return proc

    @staticmethod
    def _line(proc: subprocess.Popen[bytes]) -> str:
        assert proc.stdout is not None
        head = proc.stdout.readline().decode(errors="replace").strip()
        if not head:
            raise LiveViewError("live view session ended")
        if head.startswith("ERR"):
            raise LiveViewError(head)
        return head

    def request(self, line: str, payload: bytes = b"") -> str:
        """A request with a one-line answer."""
        with self._lock:
            return self._line(self._send(line, payload))

    def info(self, fb: int) -> FrameInfo:
        parts = self.request(f"info {fb}").split()
        if len(parts) != 7 or parts[0] != "INFO":
            raise LiveViewError(f"unexpected answer: {' '.join(parts)[:80]}")
        return FrameInfo(fb, *map(int, parts[1:]))

    def frame(self, fb: int, bits: int, wait_ms: int, check_ms: int
              ) -> Iterator[tuple[int, int, bool, bytes] | list[int]]:
        """A `frame` request: (column, row, xor, deflate data) for each changed
        tile as it arrives, then the END numbers [rounds, busy ms, y offset]."""
        with self._lock:
            proc = self._send(f"frame {fb} {bits} {wait_ms} {check_ms}")
            assert proc.stdout is not None
            while True:
                head = self._line(proc)
                parts = head.split()
                if parts[0] == "END" and len(parts) == 4:
                    yield [int(p) for p in parts[1:]]
                    return
                if len(parts) != 5 or parts[0] != "T":
                    raise LiveViewError(f"unexpected answer: {head[:80]}")
                n = int(parts[4])
                data = proc.stdout.read(n)
                if len(data) != n:
                    raise LiveViewError("live view session ended mid-frame")
                yield int(parts[1]), int(parts[2]), parts[3] == "1", data

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc and proc.poll() is None:
            try:
                assert proc.stdin is not None
                proc.stdin.write(b"quit\n")
                proc.stdin.flush()
                proc.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill()


@dataclass
class Screen:
    """The latest picture of one framebuffer, kept up to date tile by tile.
    A band is one row of tiles: what the browser fetches."""
    info: FrameInfo
    rgb: bytearray = field(init=False)  # what nac-liveview has sent (masked colours)
    rgba: bytearray = field(init=False)  # what the browser shows
    band_version: list[int] = field(default_factory=list)
    version: int = 0

    def __post_init__(self) -> None:
        self.rgb = bytearray(self.info.width * self.info.height * 3)
        self.rgba = bytearray(b"\x00\x00\x00\xff" * (self.info.width * self.info.height))
        self.band_version = [0] * len(self.bands)

    @property
    def cols(self) -> int:
        return -(-self.info.width // self.info.tile_w)

    @property
    def bands(self) -> list[tuple[int, int]]:
        th, h = self.info.tile_h, self.info.height
        return [(y, min(th, h - y)) for y in range(0, h, th)]

    def tile_box(self, col: int, row: int) -> tuple[int, int, int, int]:
        """x, y, width, height of a tile."""
        i = self.info
        x, y = col * i.tile_w, row * i.tile_h
        if not (0 <= x < i.width and 0 <= y < i.height):
            raise LiveViewError(f"tile {col},{row} is off the screen")
        return x, y, min(i.tile_w, i.width - x), min(i.tile_h, i.height - y)

    def apply(self, col: int, row: int, xor: bool, data: bytes) -> None:
        """One tile from nac-liveview (deflate of RGB rows, maybe XORed with the old tile)."""
        x, y, tw, th = self.tile_box(col, row)
        pixels = zlib.decompress(data, -15)
        line, w3, w4 = tw * 3, self.info.width * 3, self.info.width * 4
        if len(pixels) != line * th:
            raise LiveViewError(f"tile {col},{row}: {len(pixels)} bytes, expected {line * th}")
        old = b"".join(self.rgb[(y + r) * w3 + x * 3:(y + r) * w3 + x * 3 + line] for r in range(th))
        if xor:
            pixels = (int.from_bytes(pixels, "little") ^ int.from_bytes(old, "little")).to_bytes(len(old), "little")
        rgba = bytearray(b"\xff" * (tw * th * 4))
        rgba[0::4], rgba[1::4], rgba[2::4] = pixels[0::3], pixels[1::3], pixels[2::3]
        for r in range(th):
            o = (y + r) * w3 + x * 3
            self.rgb[o:o + line] = pixels[r * line:(r + 1) * line]
            o = (y + r) * w4 + x * 4
            self.rgba[o:o + tw * 4] = rgba[r * tw * 4:(r + 1) * tw * 4]

    def blacken(self, col: int, row: int) -> None:
        x, y, tw, th = self.tile_box(col, row)
        w4 = self.info.width * 4
        for r in range(th):
            o = (y + r) * w4 + x * 4
            self.rgba[o:o + tw * 4] = b"\x00\x00\x00\xff" * tw

    def band_rgba(self, i: int) -> bytes:
        y, h = self.bands[i]
        row = self.info.width * 4
        return bytes(self.rgba[y * row:(y + h) * row])

    def band_png(self, i: int) -> bytes:
        rgba = self.band_rgba(i)
        rgb = bytearray(len(rgba) // 4 * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = rgba[0::4], rgba[1::4], rgba[2::4]
        return encode_png(self.info.width, self.bands[i][1], bytes(rgb))


class LiveView:
    """Keeps a Screen current and sends touches. Thread-safe."""

    def __init__(self, ssh: NacSsh, fb: int = 0, full_colour: bool = False) -> None:
        self.ssh = ssh
        self.fb = fb
        self.bits = 8 if full_colour else FAST_BITS
        self.agent = Agent(ssh)  # frames
        self.input = Agent(ssh)  # touches, so they don't wait behind a frame
        self.screen: Screen | None = None
        self.changed = threading.Condition()
        self.last_error = ""
        self.rounds = 0
        self.last_update = ""  # e.g. "12 tiles, 30 kB, 0.21 s"
        self.touch_enabled = fb == 0
        self._down_at = 0.0
        self._sent_bits = 0  # colour bits of what the agent holds; 0 = it starts from black

    def start(self) -> Screen:
        ensure_agent(self.ssh)
        self.agent.start()
        self.screen = Screen(self.agent.info(self.fb))
        if self.touch_enabled:
            self.input.start()
        return self.screen

    def set_full_colour(self, full: bool) -> None:
        self.bits = 8 if full else FAST_BITS

    def poll(self, wait_ms: int = 0, check_ms: int = CHECK_MS) -> list[tuple[int, int]]:
        """One request: the tiles that changed (each published as soon as it is
        in). With wait_ms the NAC waits that long for a change. Their (col, row)."""
        s = self.screen
        assert s is not None
        bits = self.bits
        resync = bits != self._sent_bits  # the agent starts from black: so must we
        if resync:
            s.rgb[:] = bytes(len(s.rgb))
        got: list[tuple[int, int]] = []
        start = time.monotonic()
        size = 0
        end: list[int] = []
        for item in self.agent.frame(self.fb, bits, wait_ms, check_ms):
            if isinstance(item, list):
                end = item
                break
            col, row, xor, data = item
            with self.changed:  # publish each tile as soon as it is in
                s.apply(col, row, xor, data)
                s.version += 1
                s.band_version[row] = s.version
                self.changed.notify_all()
            got.append((col, row))
            size += len(data)
        self._sent_bits = bits
        with self.changed:
            if resync:  # tiles not sent now are black (in the new colours)
                for row in range(len(s.bands)):
                    missing = [c for c in range(s.cols) if (c, row) not in got]
                    for c in missing:
                        s.blacken(c, row)
                    if missing:
                        s.version += 1
                        s.band_version[row] = s.version
            if got:
                wall = time.monotonic() - start
                busy = f", NAC {end[1] / 1000:.2f} s" if end else ""
                self.last_update = f"{len(got)} tiles, {size / 1000:.0f} kB in {wall:.2f} s{busy}"
            self.rounds += end[0] if end else 1
            self.changed.notify_all()
        return got

    def touch(self, kind: str, px: float, py: float) -> None:
        s = self.screen
        if s is None or not self.touch_enabled:
            raise LiveViewError("touch is only available on the main display (fb0)")
        x, y = to_touch(px, py, s.info.width, s.info.height)
        if kind == "down":
            self._down_at = time.monotonic()
        elif kind == "up":
            # A mouse click lasts a few ms; the NAC's UI ignores such short
            # touches, so hold every touch for at least MIN_PRESS.
            # (in a loop: on Windows sleep can end a little before the clock says)
            while (wait := self._down_at + MIN_PRESS - time.monotonic()) > 0:
                time.sleep(wait)
        self._write_touch(touch_events(kind, x, y), 0)

    def multi_tap(self, px: float, py: float, fingers: int = TAP_FINGERS) -> None:
        """A tap with several fingers side by side around (px, py), held MIN_PRESS."""
        s = self.screen
        if s is None or not self.touch_enabled:
            raise LiveViewError("touch is only available on the main display (fb0)")
        w = s.info.width
        left = min(max(0.0, px - FINGER_GAP * (fingers - 1) / 2), w - 1 - FINGER_GAP * (fingers - 1))
        points = [to_touch(max(0.0, left) + i * FINGER_GAP, py, w, s.info.height) for i in range(fingers)]
        self._write_touch(multi_tap_events("down", points), 1)
        until = time.monotonic() + MIN_PRESS
        while (wait := until - time.monotonic()) > 0:
            time.sleep(wait)
        self._write_touch(multi_tap_events("up", points), 1)

    def _write_touch(self, data: bytes, device: int) -> None:
        """device 0: the touchscreen, 1: the global gestures device."""
        line = f"touch {len(data)} {device}"
        try:
            ok = self.input.request(line, data) == "OK"
        except LiveViewError:
            self.input.stop()
            self.input.start()  # the session dropped: one retry on a new one
            ok = self.input.request(line, data) == "OK"
        if not ok:
            raise LiveViewError("touch was not accepted")

    def run(self, stop: threading.Event, wait_ms: int = WAIT_MS) -> None:
        """Poll until *stop* is set. Errors are kept in last_error (and retried)."""
        while not stop.is_set():
            try:
                self.poll(wait_ms)
                self.last_error = ""
            except (LiveViewError, OSError, ValueError, EOFError, zlib.error) as e:
                self.last_error = str(e)
                with self.changed:
                    self.changed.notify_all()
                try:  # start over on a new session (it starts from black)
                    self.agent.stop()
                    self.agent.start()
                    self._sent_bits = 0
                except (OSError, SshError):
                    pass
                stop.wait(2.0)

    def stop(self) -> None:
        self.agent.stop()
        self.input.stop()


# --- the web page ---------------------------------------------------------------

PAGE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>NAC live view</title>
<style>
  body { margin: 0; background: #111; color: #ccc; font: 13px system-ui, sans-serif; }
  #bar { padding: 6px 10px; display: flex; gap: 16px; align-items: center; }
  #bar b { color: #fff; }
  #wrap { padding: 0 10px 10px; }
  canvas { width: 100%; height: auto; background: #000; cursor: crosshair; touch-action: none;
           border: 1px solid #333; }
  .err { color: #f66; }
  #last { color: #888; }
  button { background: #333; color: #ddd; border: 1px solid #555; border-radius: 3px; padding: 2px 10px;
           font: inherit; cursor: pointer; }
  button:hover { background: #444; }
</style></head>
<body>
<div id="bar"><b>NAC live view</b><span id="info"></span><span id="status"></span><span id="last"></span>
  <label title="Right-click: a three-finger tap (opens the home menu)"><input type="checkbox" id="touch" checked>
    send touches</label>
  <label title="5 bits per colour is ~3.5x less data over the NAC's Wi-Fi"><input type="checkbox" id="full">
    full colour</label>
  <button id="shot" title="Save the picture shown here as PNG">Save screenshot</button></div>
<div id="wrap"><canvas id="screen"></canvas></div>
<script>
const canvas = document.getElementById("screen"), ctx = canvas.getContext("2d");
const statusEl = document.getElementById("status"), info = document.getElementById("info");
const lastEl = document.getElementById("last");
const touchBox = document.getElementById("touch"), fullBox = document.getElementById("full");
let version = 0, bandVersion = [], width = 0, height = 0, updates = [], first = true;
async function drawBand(i, b, session) {
  const r = await fetch("/band?i=" + i + "&v=" + b.v + "&s=" + session);
  if (!r.ok) return;
  const px = new Uint8ClampedArray(await r.arrayBuffer());
  if (px.length === width * b.h * 4) ctx.putImageData(new ImageData(px, width, b.h), 0, b.y);
}
async function loop() {
  for (;;) {
    try {
      const r = await fetch("/state?v=" + version);
      const s = await r.json();
      if (s.width !== width || s.height !== height) {
        width = canvas.width = s.width; height = canvas.height = s.height; bandVersion = [];
        info.textContent = s.name + " " + s.width + "x" + s.height + (s.touch ? "" : " (no touch)");
        touchBox.disabled = !s.touch; touchBox.checked = s.touch;
      }
      if (first) { fullBox.checked = s.bits === 8; first = false; }
      const loads = [];
      s.bands.forEach((b, i) => {
        if (b.v > (bandVersion[i] || 0)) { bandVersion[i] = b.v; loads.push(drawBand(i, b, s.session)); }
      });
      await Promise.all(loads);
      const now = performance.now();
      if (s.version > version) updates.push(now);
      updates = updates.filter(t => now - t < 5000);
      version = s.version;
      statusEl.className = s.error ? "err" : "";
      statusEl.textContent = s.error ? s.error : (updates.length / 5).toFixed(1) + " updates/s";
      lastEl.textContent = s.last ? "last: " + s.last : "";
    } catch (e) { statusEl.className = "err"; statusEl.textContent = "connection to the tool lost";
                  await new Promise(r => setTimeout(r, 2000)); }
  }
}
document.getElementById("shot").addEventListener("click", () => {
  if (!width) return;
  const d = new Date(), p = n => String(n).padStart(2, "0");
  const name = "nac-" + info.textContent.split(" ")[0] + "-" + d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate())
             + "-" + p(d.getHours()) + p(d.getMinutes()) + p(d.getSeconds()) + ".png";
  canvas.toBlob(b => { const a = document.createElement("a"); a.href = URL.createObjectURL(b); a.download = name;
                       document.body.appendChild(a); a.click(); a.remove();
                       setTimeout(() => URL.revokeObjectURL(a.href), 10000); }, "image/png");
});
fullBox.addEventListener("change", () => fetch("/colour", {method: "POST",
  headers: {"Content-Type": "application/json"}, body: JSON.stringify({full: fullBox.checked})}));
let down = false, lastMove = 0;
function pos(e) { const r = canvas.getBoundingClientRect();
  return [Math.round((e.clientX - r.left) * width / r.width), Math.round((e.clientY - r.top) * height / r.height)]; }
function send(t, e) { if (!touchBox.checked) return; const [x, y] = pos(e);
  fetch("/touch", {method: "POST", headers: {"Content-Type": "application/json"},
                   body: JSON.stringify({t, x, y})}); }
canvas.addEventListener("contextmenu", e => { e.preventDefault(); send("tap3", e); });
canvas.addEventListener("pointerdown", e => { if (e.button !== 0) return; down = true; canvas.setPointerCapture(e.pointerId); send("down", e); });
canvas.addEventListener("pointermove", e => { if (!down) return; const now = performance.now();
  if (now - lastMove > 40) { lastMove = now; send("move", e); } });
canvas.addEventListener("pointerup", e => { if (!down) return; down = false; send("up", e); });
canvas.addEventListener("pointercancel", e => { if (!down) return; down = false; send("up", e); });
loop();
</script></body></html>
"""


def make_handler(view: LiveView) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:  # quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            url = urlparse(self.path)
            q = parse_qs(url.query)
            s = view.screen
            if url.path == "/":
                self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            elif url.path == "/state" and s is not None:
                since = int(q.get("v", ["0"])[0] or 0)
                with view.changed:
                    view.changed.wait_for(lambda: s.version > since or bool(view.last_error), timeout=15)
                    state = {
                        "session": SESSION, "version": s.version, "width": s.info.width,
                        "height": s.info.height, "name": s.info.name, "touch": view.touch_enabled,
                        "error": view.last_error, "bits": view.bits, "last": view.last_update,
                        "bands": [{"y": y, "h": h, "v": v} for (y, h), v in zip(s.bands, s.band_version)],
                    }
                self._send(200, json.dumps(state).encode(), "application/json")
            elif url.path in ("/band", "/band.png") and s is not None:
                try:
                    i = int(q["i"][0])
                    with view.changed:
                        body = s.band_png(i) if url.path == "/band.png" else s.band_rgba(i)
                except (KeyError, ValueError, IndexError):
                    self._send(404, b"", "text/plain")
                    return
                self._send(200, body, "image/png" if url.path == "/band.png" else "application/octet-stream")
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path not in ("/touch", "/colour"):
                self._send(404, b"", "text/plain")
                return
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                if path == "/colour":
                    view.set_full_colour(bool(body["full"]))
                elif body["t"] == "tap3":
                    view.multi_tap(float(body["x"]), float(body["y"]))
                else:
                    view.touch(str(body["t"]), float(body["x"]), float(body["y"]))
                self._send(204, b"", "text/plain")
            except (LiveViewError, KeyError, ValueError, TypeError) as e:
                self._send(400, str(e).encode(), "text/plain")

    return Handler


class LiveViewServer:
    """The poller plus the local web server, started and stopped together."""

    def __init__(self, ssh: NacSsh, fb: int = 0, web_port: int = 8765, full_colour: bool = False) -> None:
        self.view = LiveView(ssh, fb, full_colour)
        self.web_port = web_port
        self._stop = threading.Event()
        self._httpd: ThreadingHTTPServer | None = None
        self._threads: list[threading.Thread] = []

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.web_port}/"

    def start(self) -> None:
        self.view.start()
        self._httpd = ThreadingHTTPServer(("127.0.0.1", self.web_port), make_handler(self.view))
        self._httpd.daemon_threads = True
        for target in (lambda: self.view.run(self._stop), self._httpd.serve_forever):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        self._stop.set()
        with self.view.changed:
            self.view.changed.notify_all()
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()
        self.view.stop()


def serve(ssh: NacSsh, fb: int, web_port: int, open_browser: bool, stop: threading.Event,
          status: Callable[[str], None] | None = None, full_colour: bool = False) -> None:
    """Run the live view until *stop* is set, reporting progress to *status*."""
    server = LiveViewServer(ssh, fb, web_port, full_colour)
    server.start()
    try:
        if open_browser:
            webbrowser.open(server.url)
        while not stop.wait(1.0):
            if status:
                v = server.view
                err = f"  ({v.last_error})" if v.last_error else ""
                last = f"  ·  last: {v.last_update}" if v.last_update else ""
                status(f"Live view at {server.url}  ·  {v.rounds} checks, {v.screen.version if v.screen else 0} "
                       f"tile updates{last}{err}")
    finally:
        server.stop()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default=DEFAULT_HOST)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help="SSH port")
    ap.add_argument("--user", default="root")
    ap.add_argument("--fb", type=int, default=0, help="framebuffer (0 = main display, has touch)")
    ap.add_argument("--web-port", type=int, default=8765)
    ap.add_argument("--full-colour", action="store_true", help="start with 8 bits per colour (more data)")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args(argv)
    stop = threading.Event()
    try:
        serve(NacSsh(args.host, args.port, args.user), args.fb, args.web_port, not args.no_browser, stop,
              status=lambda m: print("\r" + m, end="", flush=True), full_colour=args.full_colour)
    except KeyboardInterrupt:
        print()
    except (SshError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
