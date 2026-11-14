"""Framebuffer -> PNG conversion used by the screenshot tool."""

from __future__ import annotations

import struct
import zlib

from nac_manager.screenshot import encode_png, parse_fb_info, to_rgb

FB0 = """name=DISP3 BG
virtual_size=1920,1440
bits_per_pixel=32
stride=7680
mode=U:1920x720p-49
pan=0,720
"""


def _decode_png(png: bytes) -> tuple[int, int, bytes]:
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, size = 8, b"", None
    while pos < len(png):
        (n,) = struct.unpack(">I", png[pos:pos + 4])
        kind, data = png[pos + 4:pos + 8], png[pos + 8:pos + 8 + n]
        assert struct.unpack(">I", png[pos + 8 + n:pos + 12 + n])[0] == zlib.crc32(kind + data)
        if kind == b"IHDR":
            size = struct.unpack(">II", data[:8])
        elif kind == b"IDAT":
            idat += data
        pos += 12 + n
    w, h = size
    raw = zlib.decompress(idat)
    rows = [raw[y * (w * 3 + 1):(y + 1) * (w * 3 + 1)] for y in range(h)]
    assert all(r[0] == 0 for r in rows)
    return w, h, b"".join(r[1:] for r in rows)


def test_parse_visible_geometry_and_pan():
    info = parse_fb_info(0, FB0)
    assert (info.width, info.height, info.bpp, info.stride) == (1920, 720, 32, 7680)
    assert info.y_offset == 720 and info.visible_bytes == 7680 * 720


def test_overlay_without_mode_uses_virtual_size():
    info = parse_fb_info(1, "name=DISP3 FG\nvirtual_size=240,640\nbits_per_pixel=16\nstride=480\nmode=\npan=0,0\n")
    assert (info.width, info.height) == (240, 640)


def test_bgra_with_row_padding_to_png():
    text = "virtual_size=2,4\nbits_per_pixel=32\nstride=12\nmode=U:2x2p-60\npan=0,0\n"
    info = parse_fb_info(0, text)
    px = lambda r, g, b: bytes((b, g, r, 255))  # noqa: E731
    pad = b"\xEE" * 4
    raw = px(1, 2, 3) + px(4, 5, 6) + pad + px(7, 8, 9) + px(10, 11, 12) + pad
    rgb = to_rgb(info, raw)
    assert rgb == bytes(range(1, 13))
    assert _decode_png(encode_png(2, 2, rgb)) == (2, 2, rgb)


def test_rgb565():
    info = parse_fb_info(1, "virtual_size=2,1\nbits_per_pixel=16\nstride=4\nmode=\npan=0,0\n")
    raw = struct.pack("<HH", 0xF800, 0x07E0)  # pure red, pure green
    assert to_rgb(info, raw) == bytes((255, 0, 0, 0, 255, 0))
