"""Live view of a NAC display in the browser, with remote touch.

    python -m nac_manager.liveview [--host IP] [--port 2222] [--fb 0] [--web-port 8765]

opens http://127.0.0.1:8765: the NAC's screen, refreshed as it changes, and
mouse clicks/drags on it are sent to the NAC as touches.

How it works:
- liveview_agent.sh runs on the NAC over an SSH session (Dropbear must be
  running). Each round it checksums the visible framebuffer in BANDS
  horizontal bands, 4 at a time (~0.2 s a round); only bands that changed are
  gzipped (4 at a time: gzip on the NAC is the slow part, ~0.85 s for a
  full 1920x720 frame) and streamed back one by one as they are ready.
- Touches go through a second session, so they never wait behind a frame.
  They are written to /dev/input/event0 ("Continental Local Gestures", the
  touchscreen device the Wayland compositor reads) as multi-touch protocol
  B events. The touch driver (lvds_ts.ko) registers ABS_MT_POSITION_X/Y with
  a range of 0..799 on both axes, stretched over the whole display, so
  screen pixels are scaled to that range.
- The browser gets each band as raw RGBA over localhost and draws it on a
  canvas (no image encoding on this PC). The server listens on 127.0.0.1 only.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import struct
import subprocess
import sys
import threading
import time
import webbrowser
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import parse_qs, urlparse

from nac_manager.nac_ssh import DEFAULT_HOST, DEFAULT_PORT, NacSsh, SshError
from nac_manager.screenshot import FramebufferInfo, encode_png, read_fb_info, to_rgb

AGENT = Path(__file__).with_name("liveview_agent.sh")
# Part of every band URL: versions restart at 1 with each server, and the
# browser must not show a cached band from an earlier run.
SESSION = str(int(time.time() * 1000))
BANDS = 24
POLL_INTERVAL = 0.05  # pause between rounds (a round itself takes ~0.12 s)
TOUCH_MAX = 799  # lvds_ts.ko: input_set_abs_params(ABS_MT_POSITION_X/Y, 0, 799, 0, 0)
TOUCH_DEVICE = "/dev/input/event0"
MIN_PRESS = 0.08  # seconds a touch is held at least (see LiveView.touch)

# linux/input-event-codes.h
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
ABS_X, ABS_Y = 0x00, 0x01
ABS_MT_SLOT, ABS_MT_POSITION_X, ABS_MT_POSITION_Y, ABS_MT_TRACKING_ID = 0x2F, 0x35, 0x36, 0x39
BTN_TOOL_FINGER, BTN_TOUCH = 0x145, 0x14A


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


def bands_of(height: int, count: int = BANDS) -> tuple[int, list[tuple[int, int]]]:
    """(rows per band, [(first row, rows)]) covering *height* rows."""
    rows = max(1, -(-height // count))
    return rows, [(y, min(rows, height - y)) for y in range(0, height, rows)]


def to_rgba(info: FramebufferInfo, raw: bytes) -> bytes:
    """Visible framebuffer rows -> RGBA (what the browser's ImageData takes)."""
    w, h = info.width, info.height
    if info.bpp == 32:  # little-endian ARGB8888 = bytes B, G, R, A
        row_len = w * 4
        px = raw[:row_len * h] if info.stride == row_len else b"".join(
            raw[y * info.stride:y * info.stride + row_len] for y in range(h))
        out = bytearray(len(px))
        out[0::4] = px[2::4]
        out[1::4] = px[1::4]
        out[2::4] = px[0::4]
        out[3::4] = b"\xff" * (len(px) // 4)
        return bytes(out)
    rgb = to_rgb(info, raw)
    out = bytearray(w * h * 4)
    out[0::4], out[1::4], out[2::4] = rgb[0::3], rgb[1::3], rgb[2::3]
    out[3::4] = b"\xff" * (w * h)
    return bytes(out)


class Agent:
    """liveview_agent.sh on the NAC, over one SSH session."""

    def __init__(self, ssh: NacSsh) -> None:
        self._ssh = ssh
        self._proc: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        script = AGENT.read_bytes().decode()
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = subprocess.Popen(self._ssh.argv(script), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, creationflags=flags)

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

    def bands(self, line: str) -> Iterator[tuple[int, bytes]]:
        """A `bands` request: (index, gzip data) for each band, as it arrives."""
        with self._lock:
            proc = self._send(line)
            assert proc.stdout is not None
            while True:
                head = self._line(proc)
                if head == "END":
                    return
                parts = head.split()
                if len(parts) != 3 or parts[0] != "DATA":
                    raise LiveViewError(f"unexpected answer: {head[:80]}")
                n = int(parts[2])
                data = proc.stdout.read(n)
                if len(data) != n:
                    raise LiveViewError("live view session ended mid-frame")
                yield int(parts[1]), data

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
    """The latest picture of one framebuffer, kept up to date band by band."""
    info: FramebufferInfo
    rows: int
    bands: list[tuple[int, int]]
    rgba: bytearray = field(init=False)
    sums: list[str] = field(default_factory=list)
    band_version: list[int] = field(default_factory=list)
    version: int = 0

    def __post_init__(self) -> None:
        self.rgba = bytearray(self.info.width * self.info.height * 4)
        self.band_version = [0] * len(self.bands)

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

    def __init__(self, ssh: NacSsh, fb: int = 0, bands: int = BANDS) -> None:
        self.ssh = ssh
        self.fb = fb
        self._band_count = bands
        self.agent = Agent(ssh)  # frames
        self.input = Agent(ssh)  # touches, so they don't wait behind a frame
        self.screen: Screen | None = None
        self.changed = threading.Condition()
        self.last_error = ""
        self.rounds = 0
        self.touch_enabled = fb == 0
        self._down_at = 0.0

    def start(self) -> Screen:
        info = read_fb_info(self.ssh, self.fb)
        rows, bands = bands_of(info.height, self._band_count)
        self.screen = Screen(info, rows, bands)
        self.agent.start()
        if self.touch_enabled:
            self.input.start()
        return self.screen

    def poll(self) -> list[int]:
        """One round: checksums, then the bands that changed (each published as
        soon as it arrives). Their indexes."""
        s = self.screen
        assert s is not None
        info = s.info
        reply = self.agent.request(f"sums {self.fb} {s.rows} {len(s.bands)} {info.stride}").split()
        if not reply or reply[0] != "SUMS" or len(reply) != 2 + len(s.bands):
            raise LiveViewError(f"unexpected answer: {' '.join(reply)[:80]}")
        pan_y, sums = int(reply[1]), reply[2:]
        changed = [i for i, sm in enumerate(sums) if i >= len(s.sums) or s.sums[i] != sm]
        # Bands that are read keep the checksum of what was read, not of what
        # was checked: the display is double-buffered and may have flipped in
        # between; then the next round sees the difference and reads it again.
        new_sums = list(sums)
        if changed:
            request = f"bands {self.fb} {s.rows} {info.stride} {pan_y} {' '.join(map(str, changed))}"
            for i, data in self.agent.bands(request):
                y, h = s.bands[i]
                raw = gzip.decompress(data)[:h * info.stride]
                band_info = FramebufferInfo(info.index, info.name, info.width, h, info.bpp, info.stride, 0)
                row = info.width * 4
                rgba = to_rgba(band_info, raw)
                new_sums[i] = hashlib.md5(raw).hexdigest()
                with self.changed:  # publish each band as soon as it is in
                    s.rgba[y * row:(y + h) * row] = rgba
                    s.version += 1
                    s.band_version[i] = s.version
                    self.changed.notify_all()
        with self.changed:
            s.sums = new_sums
            self.rounds += 1
            self.changed.notify_all()
        return changed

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
            wait = self._down_at + MIN_PRESS - time.monotonic()
            if wait > 0:
                time.sleep(wait)
        data = touch_events(kind, x, y)
        try:
            ok = self.input.request(f"touch {len(data)}", data) == "OK"
        except LiveViewError:
            self.input.stop()
            self.input.start()  # the session dropped: one retry on a new one
            ok = self.input.request(f"touch {len(data)}", data) == "OK"
        if not ok:
            raise LiveViewError("touch was not accepted")

    def run(self, stop: threading.Event, min_interval: float = POLL_INTERVAL) -> None:
        """Poll until *stop* is set. Errors are kept in last_error (and retried)."""
        while not stop.is_set():
            try:
                self.poll()
                self.last_error = ""
            except (LiveViewError, OSError, ValueError, EOFError) as e:
                self.last_error = str(e)
                with self.changed:
                    self.changed.notify_all()
                if "ended" in self.last_error:
                    try:
                        self.agent.stop()
                        self.agent.start()
                    except (OSError, SshError):
                        pass
                stop.wait(2.0)
                continue
            stop.wait(min_interval)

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
</style></head>
<body>
<div id="bar"><b>NAC live view</b><span id="info"></span><span id="status"></span>
  <label><input type="checkbox" id="touch" checked> send touches</label></div>
<div id="wrap"><canvas id="screen"></canvas></div>
<script>
const canvas = document.getElementById("screen"), ctx = canvas.getContext("2d");
const statusEl = document.getElementById("status"), info = document.getElementById("info");
const touchBox = document.getElementById("touch");
let version = 0, bandVersion = [], width = 0, height = 0, updates = [];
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
    } catch (e) { statusEl.className = "err"; statusEl.textContent = "connection to the tool lost";
                  await new Promise(r => setTimeout(r, 2000)); }
  }
}
let down = false, lastMove = 0;
function pos(e) { const r = canvas.getBoundingClientRect();
  return [Math.round((e.clientX - r.left) * width / r.width), Math.round((e.clientY - r.top) * height / r.height)]; }
function send(t, e) { if (!touchBox.checked) return; const [x, y] = pos(e);
  fetch("/touch", {method: "POST", headers: {"Content-Type": "application/json"},
                   body: JSON.stringify({t, x, y})}); }
canvas.addEventListener("pointerdown", e => { down = true; canvas.setPointerCapture(e.pointerId); send("down", e); });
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
                        "error": view.last_error,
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
            if urlparse(self.path).path != "/touch":
                self._send(404, b"", "text/plain")
                return
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                view.touch(str(body["t"]), float(body["x"]), float(body["y"]))
                self._send(204, b"", "text/plain")
            except (LiveViewError, KeyError, ValueError, TypeError) as e:
                self._send(400, str(e).encode(), "text/plain")

    return Handler


class LiveViewServer:
    """The poller plus the local web server, started and stopped together."""

    def __init__(self, ssh: NacSsh, fb: int = 0, web_port: int = 8765) -> None:
        self.view = LiveView(ssh, fb)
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
          status: Callable[[str], None] | None = None) -> None:
    """Run the live view until *stop* is set, reporting progress to *status*."""
    server = LiveViewServer(ssh, fb, web_port)
    server.start()
    try:
        if open_browser:
            webbrowser.open(server.url)
        while not stop.wait(1.0):
            if status:
                v = server.view
                err = f"  ({v.last_error})" if v.last_error else ""
                status(f"Live view at {server.url}  ·  {v.rounds} checks, {v.screen.version if v.screen else 0} "
                       f"updates{err}")
    finally:
        server.stop()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default=DEFAULT_HOST)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help="SSH port")
    ap.add_argument("--user", default="root")
    ap.add_argument("--fb", type=int, default=0, help="framebuffer (0 = main display, has touch)")
    ap.add_argument("--web-port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args(argv)
    stop = threading.Event()
    try:
        serve(NacSsh(args.host, args.port, args.user), args.fb, args.web_port, not args.no_browser, stop,
              status=lambda m: print("\r" + m, end="", flush=True))
    except KeyboardInterrupt:
        print()
    except (SshError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
