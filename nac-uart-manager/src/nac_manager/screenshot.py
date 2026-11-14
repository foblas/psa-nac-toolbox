"""Grab what the NAC's displays show, over SSH, as PNG files.

The NAC renders into Linux framebuffers (/dev/fb0 = 1920x720 main display,
/dev/fb2 = 800x480 second display, fb1/fb3 = 16-bit overlays). Each is
double-buffered: the virtual height is twice the visible one and
/sys/class/graphics/fbN/pan says which half is on screen. We copy only the
visible half, gzip it on the NAC (fast enough, ~10x smaller) and convert it
to PNG locally with the standard library only.

Needs Dropbear running on the NAC (Tasks -> Enable SSH).

    python -m nac_manager.screenshot                 # fb0 -> screenshots/
    python -m nac_manager.screenshot --fb 0 --fb 2
    python -m nac_manager.screenshot --every 5       # until Ctrl+C
"""

from __future__ import annotations

import argparse
import gzip
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import zlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

DEFAULT_HOST = "192.168.100.29"
DEFAULT_PORT = 2222
_SYS_ATTRS = ("name", "virtual_size", "bits_per_pixel", "stride", "mode", "pan")


class ScreenshotError(RuntimeError):
    pass


@dataclass
class FramebufferInfo:
    index: int
    name: str
    width: int  # visible
    height: int
    bpp: int
    stride: int  # bytes per row
    y_offset: int  # first visible row (pan)

    @property
    def visible_bytes(self) -> int:
        return self.stride * self.height


def parse_fb_info(index: int, text: str) -> FramebufferInfo:
    """Parse `attr=value` lines read from /sys/class/graphics/fbN."""
    attrs = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    try:
        vw, vh = (int(v) for v in attrs["virtual_size"].split(","))
        bpp = int(attrs["bits_per_pixel"])
        stride = int(attrs["stride"])
    except (KeyError, ValueError) as e:
        raise ScreenshotError(f"fb{index}: cannot read framebuffer geometry ({text.strip()!r})") from e
    # mode looks like "U:1920x720p-49"; overlays have no mode -> virtual size
    m = re.search(r"(\d+)x(\d+)", attrs.get("mode", ""))
    width, height = (int(m[1]), int(m[2])) if m else (vw, vh)
    pan = re.findall(r"\d+", attrs.get("pan", ""))
    y_offset = int(pan[1]) if len(pan) > 1 else 0
    if y_offset + height > vh:
        y_offset = 0
    return FramebufferInfo(index, attrs.get("name", f"fb{index}"), width, height, bpp, stride, y_offset)


def to_rgb(info: FramebufferInfo, raw: bytes) -> bytes:
    """Convert visible framebuffer rows to packed RGB (8 bits per channel)."""
    if len(raw) < info.visible_bytes:
        raise ScreenshotError(f"fb{info.index}: got {len(raw)} bytes, expected {info.visible_bytes}")
    w, h = info.width, info.height
    if info.bpp == 32:  # little-endian ARGB8888 = bytes B, G, R, A
        row_len = w * 4
        rows = raw if info.stride == row_len else b"".join(
            raw[y * info.stride:y * info.stride + row_len] for y in range(h))
        rgb = bytearray(w * h * 3)
        rgb[0::3] = rows[2::4][:w * h]
        rgb[1::3] = rows[1::4][:w * h]
        rgb[2::3] = rows[0::4][:w * h]
        return bytes(rgb)
    if info.bpp == 16:  # RGB565
        out = bytearray()
        for y in range(h):
            row = raw[y * info.stride:y * info.stride + w * 2]
            for (p,) in struct.iter_unpack("<H", row):
                r, g, b = p >> 11, (p >> 5) & 0x3F, p & 0x1F
                out += bytes(((r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)))
        return bytes(out)
    raise ScreenshotError(f"fb{info.index}: {info.bpp} bits per pixel is not supported")


def encode_png(width: int, height: int, rgb: bytes) -> bytes:
    """Minimal RGB PNG writer (filter type 0 per row)."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    row = width * 3
    scanlines = b"".join(b"\0" + rgb[y * row:(y + 1) * row] for y in range(height))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(scanlines, 6))
            + chunk(b"IEND", b""))


class NacSsh:
    """Runs commands on the NAC with the system OpenSSH client."""

    def __init__(self, host: str, port: int = DEFAULT_PORT, user: str = "root", timeout: float = 30.0) -> None:
        self.target = f"{user}@{host}"
        self.port = port
        self.timeout = timeout

    @staticmethod
    def find_ssh() -> str:
        # Prefer Windows' own OpenSSH: it isn't always on PATH (e.g. a shell
        # started before it was installed), and an MSYS ssh from Git Bash
        # found first on PATH treats "nul" as a regular file.
        root = os.environ.get("SystemRoot", r"C:\Windows")
        for candidate in (Path(root, "System32", "OpenSSH", "ssh.exe"),
                          Path(root, "Sysnative", "OpenSSH", "ssh.exe")):
            if sys.platform == "win32" and candidate.is_file():
                return str(candidate)
        found = shutil.which("ssh")
        if found:
            return found
        git_ssh = Path(os.environ.get("ProgramFiles", r"C:\Program Files"), "Git", "usr", "bin", "ssh.exe")
        if git_ssh.is_file():
            return str(git_ssh)
        raise ScreenshotError("OpenSSH client (ssh) not found")

    @staticmethod
    def null_file(ssh: str) -> str:
        """The null device as this ssh build spells it."""
        parent = Path(ssh).parent
        msys = sys.platform == "win32" and (parent.parent.name.lower(), parent.name.lower()) == ("usr", "bin")
        return "/dev/null" if msys else os.devnull

    def run(self, command: str) -> bytes:
        # The host key lives in /tmp/ssh and changes on every NAC reboot,
        # so don't record or check it.
        ssh = self.find_ssh()
        argv = [ssh, "-p", str(self.port), "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                "-o", "StrictHostKeyChecking=no", "-o", f"UserKnownHostsFile={self.null_file(ssh)}",
                "-o", "LogLevel=ERROR", self.target, command]
        try:
            proc = subprocess.run(argv, capture_output=True, timeout=self.timeout)
        except subprocess.TimeoutExpired as e:
            raise ScreenshotError(f"ssh timed out after {self.timeout:.0f}s") from e
        if proc.returncode != 0:
            err = proc.stderr.decode(errors="replace").strip()
            raise ScreenshotError(f"ssh {self.target} -p {self.port} failed ({proc.returncode}): {err}")
        return proc.stdout


def read_fb_info(ssh: NacSsh, index: int) -> FramebufferInfo:
    base = f"/sys/class/graphics/fb{index}"
    cmd = "; ".join(f"echo {a}=$(cat {base}/{a} 2>/dev/null)" for a in _SYS_ATTRS)
    return parse_fb_info(index, ssh.run(cmd).decode(errors="replace"))


def capture(ssh: NacSsh, index: int) -> tuple[FramebufferInfo, bytes]:
    """Return the framebuffer geometry and the visible frame as PNG bytes."""
    info = read_fb_info(ssh, index)
    raw = gzip.decompress(ssh.run(
        f"dd if=/dev/fb{index} bs={info.stride} skip={info.y_offset} count={info.height} 2>/dev/null"
        " | gzip -1"))
    return info, encode_png(info.width, info.height, to_rgb(info, raw))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Save NAC display screenshots (over SSH) as PNG.")
    ap.add_argument("--host", default=DEFAULT_HOST)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--user", default="root")
    ap.add_argument("--fb", type=int, action="append", help="framebuffer number (repeatable, default 0)")
    ap.add_argument("-o", "--out", type=Path, default=Path("screenshots"), help="output folder")
    ap.add_argument("--every", type=float, metavar="SECONDS", help="keep capturing until Ctrl+C")
    args = ap.parse_args(argv)

    ssh = NacSsh(args.host, args.port, args.user)
    args.out.mkdir(parents=True, exist_ok=True)
    try:
        while True:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            for index in args.fb or [0]:
                started = time.monotonic()
                info, png = capture(ssh, index)
                path = args.out / f"nac-fb{index}-{stamp}.png"
                path.write_bytes(png)
                print(f"{path}  ({info.name}, {info.width}x{info.height}, "
                      f"{time.monotonic() - started:.1f}s)")
            if not args.every:
                return 0
            time.sleep(args.every)
    except ScreenshotError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
