#!/usr/bin/env python3
"""What our apps' tables need for a firmware: prints the lines to add.

Four tables in the source hold what differs between the NAC's firmwares:

    sigmap.c   the display signals' numbers (tools/signal_numbers.py)
    navmute.c  quieting TomTom, and its speed limit
    nmelib.c   lanes from Android Auto
    aawifi.c   Wireless Android Auto: the Bluetooth library (spp_libs)

This finds the places in a firmware's files, says for each table whether it has
them already, and prints the missing line:

    python tools/firmware_tables.py FOLDER [FOLDER ...]

FOLDER is an unpacked firmware (with usr/ and etc/ in it). Exits with 1 when a
line is missing or wrong, or something can't be found. Only reads files.
Full screen isn't covered. See docs/research/FIRMWARE_FILES.md, "A new firmware".
"""

from __future__ import annotations

import argparse
import hashlib
import re
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import signal_numbers  # noqa: E402

APPS = Path(__file__).resolve().parents[1] / "nac" / "apps"
NAVMUTE = APPS / "appserver" / "src" / "navmute.c"
NMELIB = APPS / "aanav" / "src" / "nmelib.c"
SPP = APPS / "aawifi" / "src" / "aawifi.c"


class NotFound(Exception):
    pass


def one(found: list[int], what: str) -> int:
    if len(found) != 1:
        raise NotFound(f"{what}: {len(found)} places fit instead of one")
    return found[0]


class Library:
    """A 32-bit ARM library, by the addresses in it"""

    def __init__(self, d: bytes):
        self.d = d
        if d[:6] != b"\x7fELF\x01\x01":
            raise NotFound("not a 32-bit library of the NAC")
        at, = struct.unpack_from("<I", d, 28)
        size, count = struct.unpack_from("<HH", d, 42)
        heads = [struct.unpack_from("<8I", d, at + i * size) for i in range(count)]
        self.loaded = [(h[1], h[2], h[4], h[6]) for h in heads if h[0] == 1]  # file, address, size, flags
        self.dynamic = next((h[1] for h in heads if h[0] == 2), None)

    def word(self, address: int) -> int | None:
        for at, start, size, _ in self.loaded:
            if start <= address and address + 4 <= start + size:
                return struct.unpack_from("<I", self.d, address - start + at)[0]
        return None

    def find(self, words: list[int | None], code: bool = True) -> list[int]:
        """Where these words are, one after the other; None fits any"""
        key = next(i for i, w in enumerate(words) if w is not None)
        needle, found = struct.pack("<I", words[key]), []
        for at, start, size, flags in self.loaded:
            if bool(flags & 1) != code:
                continue
            i = self.d.find(needle, at, at + size)
            while i >= 0:
                address = i - at + start - 4 * key
                if not address % 4 and all(w is None or self.word(address + 4 * k) == w for k, w in enumerate(words)):
                    found.append(address)
                i = self.d.find(needle, i + 1, at + size)
        return found

    def symbols(self) -> dict[str, int]:
        if self.dynamic is None:
            raise NotFound("no symbols")
        tags: dict[int, int] = {}
        for i in range(self.dynamic, len(self.d) - 7, 8):
            tag, value = struct.unpack_from("<II", self.d, i)
            if not tag:
                break
            tags.setdefault(tag, value)

        def place(address: int) -> int:
            return next(address - s + at for at, s, size, _ in self.loaded if s <= address < s + size)

        names, table, size = place(tags[5]), place(tags[6]), tags[10]
        out = {}
        for i in range(table, names, 16):  # the names follow the symbols
            name, value = struct.unpack_from("<II", self.d, i)
            if value and name < size:
                out[self.d[names + name:self.d.index(b"\0", names + name)].decode("latin1")] = value
        return out


def branch_target(at: int, word: int) -> int:
    distance = word & 0xFFFFFF
    return at + 8 + 4 * (distance - (distance >> 23 << 24))


def expect(lib: Library, start: int, words: dict[int, int], what: str) -> None:
    if any(lib.word(start + offset) != word for offset, word in words.items()):
        raise NotFound(f"{what} has other code: the patch has to be worked out again")


# --- navmute.c ---------------------------------------------------------------

SENDS = ("InfoNavMsg", "NavNomRueMsg", "NavZoomMsg", "NavLaneMsg")
# the words navmute.c checks
SEND_WORDS = {0x00: 0xE92D41F0, 0x04: 0xE24DDE82, 0x24: 0xE58D1824, 0x2C: 0xE2506000, 0x30: 0x0A00001E}
SPEED_WORDS = {0x04: 0xE92D43F0, 0x08: 0xE1A04000, 0x14: 0xE594200C, 0x18: 0xE1A07001,
               0x1C: 0xE24DD00C, 0x20: 0xE7936000, 0xE0: 0xE7C87103}


def method(names: dict[str, int], cls: str, name: str) -> int:
    mangled = f"{len(cls)}{cls}{len(name)}{name}E"
    return one(sorted({a for n, a in names.items() if n.startswith("_ZN") and mangled in n}), f"{cls}::{name}")


def navmute(d: bytes) -> tuple[int, ...]:
    """(start, call) of the four, then setAdvisedSpeed"""
    lib = Library(d)
    names = lib.symbols()
    base = min(start for _, start, _, _ in lib.loaded)  # its addresses have a fixed one built in
    out: list[int] = []
    for cls in SENDS:
        start = method(names, cls, "send")
        expect(lib, start, SEND_WORDS, f"{cls}::send")
        call = lib.word(start + 0x28) or 0
        if call >> 24 != 0xEB:
            raise NotFound(f"{cls}::send has other code: the patch has to be worked out again")
        out += [start - base, call]
    speed = method(names, "InfoNav2Msg", "setAdvisedSpeed")
    expect(lib, speed, SPEED_WORDS, "InfoNav2Msg::setAdvisedSpeed")
    return *out, speed - base


def navmute_line(n: tuple[int, ...]) -> str:
    sites = ", ".join(f"{{0x{n[i]:05x}, 0x{n[i + 1]:08x}}}" for i in range(0, 8, 2))
    return f"    {{{{{sites}}}, 0x{n[8]:05x}}},"


# --- nmelib.c ----------------------------------------------------------------

# the end of both version requests: minor = 5, major = 1 and the rest of the six bytes
VERSION = [0xE3A03000, 0xE3A02005, 0xE5C03000, 0xE1A04000, 0xE5C02005, 0xE3A02001, 0xE5C03002, 0xE5C03004,
           0xE5C02001, 0xE5C02003]
# another channel's handler starts the same: the rest tells them apart
DISPATCH = [0xE5933004, 0xE3081004, 0xE1520001, 0xE92D43F0, 0xE1A06000, 0xE593C008, 0xE24DD044, 0xE5931000, 0xE593300C]
ROUTE = [0xE92D4070, 0xE1A04000, 0xE7D00001, 0xE24DD010]
ROUTE_WORDS = {0x64: 0xE12FFF36, 0x68: 0xE37000FD, 0x84: 0xE12FFF33, 0x88: 0xE37000FD}
UNEXPECTED_WORDS = {0: 0xE92D4030, 4: 0xE24DD014}


def calls(lib: Library, start: int, end: int) -> set[int]:
    return {branch_target(a, w) for a in range(start, end, 4) if (w := lib.word(a) or 0) >> 24 == 0xEB}


def nmelib(d: bytes) -> tuple[int, ...]:
    """version1, version2, dispatch, slot, unexpected, route"""
    lib = Library(d)
    versions = [a + 4 for a in lib.find(VERSION)]
    if len(versions) != 2:
        raise NotFound(f"the version requests: {len(versions)} places fit instead of two")
    dispatch = one(lib.find(DISPATCH), "the navigation endpoint's message handler")
    slot = one(lib.find([dispatch], code=False), "its function table entry")
    route = one([a for a in lib.find(ROUTE) if all(lib.word(a + o) == w for o, w in ROUTE_WORDS.items())],
                "MessageRouter::routeMessage")
    # the function right before it; routeMessage has a copy of it inside, so both make the same calls
    unexpected = one([a for a in range(route - 0x100, route, 4)
                      if all(lib.word(a + o) == w for o, w in UNEXPECTED_WORDS.items())
                      and len(calls(lib, a, route) & calls(lib, route, route + 0x100)) == 2],
                     "MessageRouter::sendUnexpectedMessage")
    return versions[0], versions[1], dispatch, slot, unexpected, route


def nmelib_line(n: tuple[int, ...]) -> str:
    return "    {" + ", ".join(f"0x{v:05x}" for v in n) + "},"


# --- aawifi.c ----------------------------------------------------------------

OLD_UUID = bytes.fromhex("3d92d640ad7f11e0b7800002a5d5c51b")
AA_UUID = bytes.fromhex("4de17a0052cb11e6bdf40800200c9a66")
# ldrb r3, [r0]; cmp r3, #0; bne: accept; ldr r3, =..; movw r2, #line; mov r0, #4
GATE = re.compile(rb"\x00\x30\xd0\xe5\x00\x00\x53\xe3..\x00\x1a..\x9f\xe5..[\x00-\x0f]\xe3\x04\x00\xa0\xe3", re.S)


def spp_patched(d: bytes, uuid_at: int, name_at: int, gate_at: int) -> str:
    """The SHA-256 after the same changes as nac-aawifi patch-spp makes"""
    b = bytearray(d)
    b[uuid_at:uuid_at + 16] = AA_UUID
    b[name_at:name_at + 4] = b"MIP\0"
    if gate_at:
        b[gate_at + 3] = 0xEA
    return hashlib.sha256(b).hexdigest()


def spp(d: bytes, rows: list[tuple]) -> tuple:
    """(sha256, uuid, name, gate, patched sha256)"""
    sha = hashlib.sha256(d).hexdigest()
    uuid_at = one([m.start() for m in re.finditer(re.escape(OLD_UUID), d)], "the service UUID")
    name_at = one([m.start() for m in re.finditer(rb"(?<=\0)PSA\0", d)], "the port name")
    gates = [m.start() + 8 for m in GATE.finditer(d)]
    # 42.01 has no gate; whether another library has none can't be told from here
    known = next((r for r in rows if r[0] == sha), None)
    gate_at = 0 if not gates and known and known[3] == 0 else one(gates, "the connect gate (see aawifi.c)")
    return sha, uuid_at, name_at, gate_at, spp_patched(d, uuid_at, name_at, gate_at)


def spp_line(n: tuple) -> str:
    gate = f"0x{n[3]:x}" if n[3] else "0"
    return f'    {{"{n[0]}", 0x{n[1]:x}, 0x{n[2]:x}, {gate},\n     "{n[4]}"}},'


# --- the tables in the source ------------------------------------------------

def _block(text: str, name: str) -> str:
    found = re.search(rf"\b{name}\[\w*\] = \{{\n(.*?)\n\}};", text, re.S)
    if not found:
        raise NotFound(f"{name}[] isn't in the source")
    return re.sub(r"/\*.*?\*/", "", found[1], flags=re.S)


def _hex(text: str) -> tuple[int, ...]:
    return tuple(int(v, 16) for v in re.findall(r"0x[0-9a-f]+", text))


def navmute_rows(text: str) -> list[tuple]:
    return [_hex(row) for row in _block(text, "navmute_libs").splitlines() if row.strip()]


def nmelib_rows(text: str) -> list[tuple]:
    return [_hex(row) for row in _block(text, "table").splitlines() if row.strip()]


def spp_rows(text: str) -> list[tuple]:
    return [(a, int(u, 16), int(n, 16), int(g, 0), b) for a, u, n, g, b in re.findall(
        r'\{"(\w{64})", (0x\w+), (0x\w+), (\w+),\s*"(\w{64})"\}', _block(text, "spp_libs"))]


# (the source, the file on the NAC, reads the table, finds the values, the line)
TABLES = [
    (NAVMUTE, "usr/lib/ovip/AppFwk/Domains/libAfwNavExport.so.1.0.0", navmute_rows, lambda d, _: navmute(d),
     navmute_line),
    (NMELIB, "usr/lib/cinemo/libNmeAndroidAuto.so", nmelib_rows, lambda d, _: nmelib(d), nmelib_line),
    (SPP, "usr/lib/libbt-spp.so.1.0", spp_rows, spp, spp_line),
]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", nargs="+", type=Path, help="an unpacked firmware")
    args = ap.parse_args(argv)
    bad = 0
    for folder in args.folder:
        print(f"== {folder}\n{signal_numbers.TABLE.name}: ", end="")
        bad |= signal_numbers.main([str(folder)])
        for source, file, read, find, line in TABLES:
            rows = read(source.read_text(encoding="utf-8"))
            try:
                n = find((folder / file).read_bytes(), rows)
            except (OSError, NotFound, KeyError, ValueError, StopIteration, struct.error) as e:
                print(f"{source.name}: can't find it in {file}: {e!r}" if isinstance(e, (KeyError, StopIteration))
                      else f"{source.name}: can't find it in {file}: {e}")
                bad = 1
                continue
            if n in rows:
                print(f"{source.name}: in the table")
            else:
                print(f"{source.name}: not in the table, the line for it:\n{line(n)}")
                bad = 1
    return bad


if __name__ == "__main__":
    sys.exit(main())
