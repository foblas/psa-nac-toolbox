"""Live view of a NAC display in the browser, with remote touch.

    python -m nac_manager.liveview [--host IP] [--port 2222] [--fb 0] [--web-port 8765]

opens http://127.0.0.1:8765: the NAC's screen, refreshed as it changes, and
mouse clicks/drags on it are sent to the NAC as touches.

How it works:
- liveview_agent.sh runs on the NAC over one SSH session (Dropbear must be
  running). Each round it checksums the visible framebuffer in BANDS
  horizontal bands (~0.25 s for 24 bands); only bands that changed are
  gzipped and sent (gzip on the NAC is the slow part: ~2.6 s for a full
  1920x720 frame).
- Touches are written to /dev/input/event0 ("Continental Local Gestures",
  the touchscreen device the Wayland compositor reads) as multi-touch
  protocol B events. The touch driver (lvds_ts.ko) registers
  ABS_MT_POSITION_X/Y with a range of 0..799 on both axes, stretched over
  the whole display, so screen pixels are scaled to that range.
- The web server listens on 127.0.0.1 only.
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
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from nac_manager.nac_ssh import DEFAULT_HOST, DEFAULT_PORT, NacSsh, SshError
from nac_manager.screenshot import FramebufferInfo, encode_png, read_fb_info, to_rgb

AGENT = Path(__file__).with_name("liveview_agent.sh")
# Part of every band URL: versions restart at 1 with each server, and the
# browser must not show a cached band image from an earlier run.
SESSION = str(int(time.time() * 1000))
BANDS = 24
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

    def _request(self, line: str, payload: bytes = b"") -> bytes:
        proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None or proc.stdout is None:
            err = proc.stderr.read().decode(errors="replace").strip() if proc and proc.stderr else ""
            raise LiveViewError(f"live view session ended{': ' + err if err else ''}")
        try:
            proc.stdin.write(line.encode() + b"\n" + payload)
            proc.stdin.flush()
            head = proc.stdout.readline().decode(errors="replace").strip()
            if not head:
                raise LiveViewError("live view session ended")
            if head.startswith("DATA "):
                n = int(head.split()[1])
                data = proc.stdout.read(n)
                if len(data) != n:
                    raise LiveViewError("live view session ended mid-frame")
                return data
            if head.startswith("ERR"):
                raise LiveViewError(head)
            return head.encode()
        except OSError as e:
            raise LiveViewError(f"live view session: {e}") from e

    def request(self, line: str, payload: bytes = b"") -> bytes:
        with self._lock:
            return self._request(line, payload)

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
    rgb: bytearray = field(init=False)
    sums: list[str] = field(default_factory=list)
    band_version: list[int] = field(default_factory=list)
    version: int = 0

    def __post_init__(self) -> None:
        self.rgb = bytearray(self.info.width * self.info.height * 3)
        self.band_version = [0] * len(self.bands)

    def band_png(self, i: int) -> bytes:
        y, h = self.bands[i]
        row = self.info.width * 3
        return encode_png(self.info.width, h, bytes(self.rgb[y * row:(y + h) * row]))


class LiveView:
    """Keeps a Screen current and sends touches. Thread-safe."""

    def __init__(self, ssh: NacSsh, fb: int = 0, bands: int = BANDS) -> None:
        self.ssh = ssh
        self.fb = fb
        self._band_count = bands
        self.agent = Agent(ssh)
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
        return self.screen

    def poll(self) -> list[int]:
        """One round: checksums, then the bands that changed. Their indexes."""
        s = self.screen
        assert s is not None
        info = s.info
        reply = self.agent.request(f"sums {self.fb} {s.rows} {len(s.bands)} {info.stride}").decode().split()
        if not reply or reply[0] != "SUMS" or len(reply) != 2 + len(s.bands):
            raise LiveViewError(f"unexpected answer: {' '.join(reply)[:80]}")
        pan_y, sums = int(reply[1]), reply[2:]
        changed = [i for i, sm in enumerate(sums) if i >= len(s.sums) or s.sums[i] != sm]
        for i in changed:
            y, h = s.bands[i]
            raw = gzip.decompress(self.agent.request(f"band {self.fb} {pan_y + y} {h} {info.stride}"))
            # Remember the checksum of what was read, not of what was checked:
            # the display is double-buffered and may have flipped in between,
            # and then the next round sees the difference and reads it again.
            sums[i] = hashlib.md5(raw).hexdigest()
            band_info = FramebufferInfo(info.index, info.name, info.width, h, info.bpp, info.stride, 0)
            row = info.width * 3
            s.rgb[y * row:(y + h) * row] = to_rgb(band_info, raw)
        with self.changed:
            if changed:
                s.version += 1
                for i in changed:
                    s.band_version[i] = s.version
            s.sums = sums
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
        if self.agent.request(f"touch {len(data)}", data) != b"OK":
            raise LiveViewError("touch was not accepted")

    def run(self, stop: threading.Event, min_interval: float = 0.15) -> None:
        """Poll until *stop* is set. Errors are kept in last_error (and retried)."""
        while not stop.is_set():
            start = time.monotonic()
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
            stop.wait(max(0.0, min_interval - (time.monotonic() - start)))

    def stop(self) -> None:
        self.agent.stop()


# --- the web page ---------------------------------------------------------------

PAGE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>NAC live view</title>
<style>
  body { margin: 0; background: #111; color: #ccc; font: 13px system-ui, sans-serif; }
  #bar { padding: 6px 10px; display: flex; gap: 16px; align-items: center; }
  #bar b { color: #fff; }
  #wrap { padding: 0 10px 10px; }
  canvas { width: 100%; height: auto; background: #000; cursor: crosshair; touch-action: none;
           image-rendering: auto; border: 1px solid #333; }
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
let version = 0, bandVersion = [], width = 0, height = 0, frames = 0, t0 = performance.now();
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
        if (b.v > (bandVersion[i] || 0)) {
          bandVersion[i] = b.v;
          loads.push(new Promise(ok => { const img = new Image();
            img.onload = () => { ctx.drawImage(img, 0, b.y); ok(); }; img.onerror = ok;
            img.src = "/band?i=" + i + "&v=" + b.v + "&s=" + s.session; }));
        }
      });
      await Promise.all(loads);
      if (s.version > version) frames++;
      version = s.version;
      const secs = (performance.now() - t0) / 1000;
      statusEl.className = s.error ? "err" : "";
      statusEl.textContent = s.error ? s.error : (frames / Math.max(1, secs)).toFixed(1) + " updates/s";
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
                    "session": SESSION, "version": s.version, "width": s.info.width, "height": s.info.height,
                    "name": s.info.name, "touch": view.touch_enabled, "error": view.last_error,
                    "bands": [{"y": y, "h": h, "v": v} for (y, h), v in zip(s.bands, s.band_version)],
                }
                self._send(200, json.dumps(state).encode(), "application/json")
            elif url.path == "/band" and s is not None:
                try:
                    png = s.band_png(int(q["i"][0]))
                except (KeyError, ValueError, IndexError):
                    self._send(404, b"", "text/plain")
                    return
                self._send(200, png, "image/png")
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
