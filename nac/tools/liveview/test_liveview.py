"""Tests for nac-liveview, run on the build machine by `make test` against
native builds (out/test_deflate, out/liveview-host): the deflate output must
decompress with zlib to the input, and the frame protocol must rebuild the
picture of a fake framebuffer file exactly.

    python3 test_liveview.py OUT_DIR
"""

import os
import random
import struct
import subprocess
import sys
import tempfile
import zlib

OUT = sys.argv[1] if len(sys.argv) > 1 else "out"
DEFLATE = os.path.join(OUT, "test_deflate")
AGENT = os.path.join(OUT, "liveview-host")
TW, TH = 128, 48
failures = []


def check(cond, what):
    if not cond:
        failures.append(what)
        print("FAIL:", what)


def deflate_cases():
    rnd = random.Random(1)
    yield "empty", b""
    yield "one byte", b"x"
    yield "two bytes", b"ab"
    yield "zeros", bytes(18432)
    yield "one colour", bytes((10, 200, 30)) * 6144
    yield "random", bytes(rnd.getrandbits(8) for _ in range(18432))
    yield "random max", bytes(rnd.getrandbits(8) for _ in range(32768))
    yield "text", (b"The quick brown fox jumps over the lazy dog. " * 700)[:32768]
    yield "258+ runs", b"a" * 300 + b"b" * 259 + b"c" * 3 + b"d" * 2
    grad = bytearray()
    for y in range(48):
        for x in range(128):
            v = (x * 2 + y) & 0xF8
            grad += bytes((v, v // 2, 255 - v))
    yield "gradient", bytes(grad)
    # many distinct symbols with skewed frequencies (long codes, length limiting)
    skew = bytearray()
    for s in range(256):
        skew += bytes([s]) * max(1, int(4000 / (s + 1) ** 1.6))
    rnd.shuffle(skew)
    yield "skewed", bytes(skew[:32768])
    fib = bytearray()
    a, b = 1, 1
    for s in range(30):
        fib += bytes([s]) * min(a, 2000)
        a, b = b, a + b
    yield "fibonacci", bytes(fib[:32768])
    for k in range(40):
        n = rnd.randrange(0, 32769)
        alphabet = rnd.randrange(1, 257)
        run = rnd.randrange(1, 40)
        data = bytearray()
        while len(data) < n:
            data += bytes([rnd.randrange(alphabet)]) * rnd.randrange(1, run + 1)
        yield f"mixed {k}", bytes(data[:n])


def test_deflate():
    for name, data in deflate_cases():
        for chain in ("1", "16"):
            p = subprocess.run([DEFLATE, chain], input=data, capture_output=True)
            check(p.returncode == 0, f"deflate {name} (chain {chain}): exit {p.returncode}")
            if p.returncode:
                continue
            try:
                back = zlib.decompress(p.stdout, -15)
            except zlib.error as e:
                check(False, f"deflate {name} (chain {chain}): {e}")
                continue
            check(back == data, f"deflate {name} (chain {chain}): round trip differs")
            check(len(p.stdout) <= len(data) + 16, f"deflate {name}: output too long")


class Fb:
    """A fake double-buffered framebuffer file plus its pan file."""

    def __init__(self, tmp, w, h, bpp):
        self.w, self.h, self.bpp = w, h, bpp
        self.stride = w * bpp // 8 + 16  # some padding at the end of each row
        self.path = os.path.join(tmp, "fb0")
        self.pan = os.path.join(tmp, "pan")
        with open(self.path, "wb") as f:
            f.write(bytes(self.stride * h * 2))
        self.show(0)

    def show(self, y):
        with open(self.pan, "w") as f:
            f.write(f"0,{y}\n")

    def put(self, buffer, x, y, rgb):
        r, g, b = rgb
        if self.bpp == 32:
            px = bytes((b, g, r, 0xFF))
        else:
            v = (r >> 3) << 11 | (g >> 2) << 5 | (b >> 3)
            px = struct.pack("<H", v)
        with open(self.path, "r+b") as f:
            f.seek((buffer * self.h + y) * self.stride + x * len(px))
            f.write(px)

    def fill(self, buffer, rgb_of):
        rows = []
        for y in range(self.h):
            row = bytearray()
            for x in range(self.w):
                r, g, b = rgb_of(x, y)
                if self.bpp == 32:
                    row += bytes((b, g, r, 0xFF))
                else:
                    row += struct.pack("<H", (r >> 3) << 11 | (g >> 2) << 5 | (b >> 3))
            row += bytes(self.stride - len(row))
            rows.append(bytes(row))
        with open(self.path, "r+b") as f:
            f.seek(buffer * self.h * self.stride)
            f.write(b"".join(rows))

    def expected(self, buffer, bits):
        mask = (0xFF << (8 - bits)) & 0xFF
        with open(self.path, "rb") as f:
            f.seek(buffer * self.h * self.stride)
            raw = f.read(self.h * self.stride)
        out = bytearray()
        for y in range(self.h):
            row = raw[y * self.stride:]
            for x in range(self.w):
                if self.bpp == 32:
                    b, g, r = row[4 * x], row[4 * x + 1], row[4 * x + 2]
                else:
                    v = row[2 * x] | row[2 * x + 1] << 8
                    r5, g6, b5 = v >> 11, (v >> 5) & 63, v & 31
                    r, g, b = r5 << 3 | r5 >> 2, g6 << 2 | g6 >> 4, b5 << 3 | b5 >> 2
                out += bytes((r & mask, g & mask, b & mask))
        return bytes(out)


class Client:
    """The PC side of the protocol, minimal: keeps the RGB picture."""

    def __init__(self, fb):
        self.fb = fb
        for name in ("ev", "ev1"):  # the touchscreen and the gestures device
            open(os.path.join(os.path.dirname(fb.path), name), "wb").close()
        tmp = os.path.dirname(fb.path)
        self.p = subprocess.Popen([AGENT, "-f", fb.path, "-e", os.path.join(tmp, "ev"), "-E", os.path.join(tmp, "ev1"),
                                   "-g", f"{fb.w},{fb.h},{fb.bpp},{fb.stride}", "-p", fb.pan],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.rgb = bytearray(fb.w * fb.h * 3)

    def line(self):
        return self.p.stdout.readline().decode().strip()

    def send(self, text, payload=b""):
        self.p.stdin.write(text.encode() + b"\n" + payload)
        self.p.stdin.flush()

    def reset(self):
        self.send("reset")
        self.rgb = bytearray(len(self.rgb))
        return self.line()

    def frame(self, bits=8, wait=0, interval=10):
        self.send(f"frame 0 {bits} {wait} {interval}")
        tiles = []
        while True:
            head = self.line().split()
            if head[0] == "END":
                return tiles, head
            assert head[0] == "T", head
            c, r, xor, n = map(int, head[1:])
            data = zlib.decompress(self.p.stdout.read(n), -15)
            tw, th = min(TW, self.fb.w - c * TW), min(TH, self.fb.h - r * TH)
            assert len(data) == tw * th * 3, (len(data), tw, th)
            for y in range(th):
                o = ((r * TH + y) * self.fb.w + c * TW) * 3
                part = data[y * tw * 3:(y + 1) * tw * 3]
                if xor:
                    part = bytes(a ^ b for a, b in zip(part, self.rgb[o:o + tw * 3]))
                self.rgb[o:o + tw * 3] = part
            tiles.append((c, r, xor))

    def close(self):
        self.send("quit")
        self.p.wait(5)


def test_protocol(bpp):
    with tempfile.TemporaryDirectory() as tmp:
        fb = Fb(tmp, 300, 100, bpp)  # 3 x 3 tiles, the last ones partial
        fb.fill(0, lambda x, y: ((x * 7) & 255, (y * 5) & 255, (x ^ y) & 255))
        fb.fill(1, lambda x, y: (50, 60, 70))
        cl = Client(fb)
        try:
            cl.send("info 0")
            info = cl.line().split()
            check(info == ["INFO", "300", "100", str(bpp), str(fb.stride), "128", "48"], f"info {info}")
            tiles, end = cl.frame()
            check(len(tiles) == 9 and end[0] == "END", f"first frame: {len(tiles)} tiles")
            check(bytes(cl.rgb) == fb.expected(0, 8), f"{bpp} bpp: first frame differs")
            tiles, end = cl.frame()
            check(tiles == [], f"nothing changed, but {tiles}")
            # a few pixels in one tile: an XOR tile. Sampled rows: may take up to 4 rounds.
            fb.put(0, 140, 60, (255, 255, 255))
            fb.put(0, 141, 61, (1, 2, 3))
            got = []
            for _ in range(4):
                got += cl.frame()[0]
            check(got == [(1, 1, 1)], f"small change: {got}")
            check(bytes(cl.rgb) == fb.expected(0, 8), "after a small change")
            # waiting: no change for 60 ms -> several rounds, no tiles
            tiles, end = cl.frame(wait=60, interval=10)
            check(tiles == [] and int(end[1]) >= 3, f"wait: {tiles} {end}")
            # flip to the other buffer: everything changes, whole tiles
            fb.show(fb.h)
            got = []
            for _ in range(4):
                got += cl.frame()[0]
            check(len(got) == 9 and all(x == 0 for _, _, x in got), f"flip: {got}")
            check(bytes(cl.rgb) == fb.expected(1, 8), "after the flip")
            # reset, then fewer colour bits: everything again, masked
            check(cl.reset() == "OK", "reset")
            cl.frame(bits=5)
            check(bytes(cl.rgb) == fb.expected(1, 5), "5 bits")
            # touch goes to the device file
            ev = struct.pack("<IIHHi", 0, 0, 3, 0x35, 42)
            cl.send(f"touch {len(ev)}", ev)
            check(cl.line() == "OK", "touch answer")
            with open(os.path.join(tmp, "ev"), "rb") as f:
                check(f.read() == ev, "touch bytes")
            cl.send(f"touch {len(ev)} 1", ev)
            check(cl.line() == "OK", "gesture touch answer")
            with open(os.path.join(tmp, "ev1"), "rb") as f:
                check(f.read() == ev, "gesture touch bytes")
            cl.send(f"touch {len(ev)} 2", ev)
            check(cl.line().startswith("ERR"), "bad touch device")
            cl.send("bogus")
            check(cl.line().startswith("ERR"), "unknown request")
        finally:
            cl.close()


def test_colour_change_after_bits():
    """Changing BITS without a reset: the agent clears its copy, the PC must too."""
    with tempfile.TemporaryDirectory() as tmp:
        fb = Fb(tmp, 130, 50, 32)
        fb.fill(0, lambda x, y: (x & 255, y * 3 & 255, 99))
        cl = Client(fb)
        try:
            cl.frame(bits=8)
            cl.rgb = bytearray(len(cl.rgb))  # what liveview.py does when it changes BITS
            cl.frame(bits=4)
            check(bytes(cl.rgb) == fb.expected(0, 4), "bits change")
        finally:
            cl.close()


test_deflate()
test_protocol(32)
test_protocol(16)
test_colour_change_after_bits()
if failures:
    print(f"{len(failures)} liveview test(s) failed")
    sys.exit(1)
print("liveview tests passed")
