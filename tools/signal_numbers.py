#!/usr/bin/env python3
"""The display signals' numbers on a firmware, for the App service's table.

SensorFramework numbers the signals it sends to the car. Some firmwares have
more of them, which moves the ones our apps use. This reads the numbers from a
firmware's files and prints the line for the table in
nac/apps/appserver/src/sigmap.c:

    python tools/signal_numbers.py FOLDER [FOLDER ...]

FOLDER is an unpacked firmware (with usr/bin/SensorFramework and
etc/os-release in it). Says for each one whether the table already has it.
Exits with 1 when a line is missing or wrong, or a firmware can't be read.
Only reads files. See docs/research/FIRMWARE_FILES.md, "Display signal numbers".
"""

from __future__ import annotations

import argparse
import re
import struct
import sys
from pathlib import Path

TABLE = Path(__file__).resolve().parents[1] / "nac" / "apps" / "appserver" / "src" / "sigmap.c"

# The frames our apps send signals of, as they are on 42.01.72.32.
# Below 900: each signal's (width, first bit); the first number.
INFO = (0x169, 90, [(1, 0), (1, 1), (6, 2), (14, 10), (1, 24), (1, 25), (14, 26), (13, 40), (5, 53), (6, 58)])
LIMIT = (0x1E9, 153, [(8, 0), (8, 8)])
# From 900 up: (frame, number of signals, first number) of each group.
HIGH = [(0x229, 24, 919), (0x229, 3, 943), (0x229, 29, 946),
        (0x328, 10, 1055), (0x328, 4, 1065), (0x328, 10, 1069), (0x328, 1, 1079), (0x328, 5, 1080)]


class SignalError(Exception):
    pass


def _segments(d: bytes) -> list[tuple[int, int, int]]:
    """(file offset, address, size) of what is loaded from the file"""
    if d[:6] != b"\x7fELF\x01\x01":
        raise SignalError("not a 32-bit program of the NAC")
    at, = struct.unpack_from("<I", d, 28)
    size, count = struct.unpack_from("<HH", d, 42)
    heads = [struct.unpack_from("<5I", d, at + i * size) for i in range(count)]
    return [(h[1], h[2], h[4]) for h in heads if h[0] == 1]


def low_number(d: bytes, frame: int, first: int, layout: list[tuple[int, int]]) -> int:
    """How far the signals of a frame below 900 moved. The frame's record
    (frame, flags, 0, address) points to its signals' (width, bit, number, 4)."""
    found = set()
    for at, address, size in _segments(d):
        for i in range(at, min(at + size, len(d)) - 11, 4):
            f, flags, zero, p = struct.unpack_from("<HHII", d, i)
            if f != frame or zero or flags > 15:
                continue
            for at2, address2, size2 in _segments(d):
                o = p - address2 + at2
                if not address2 <= p < address2 + size2 or o + 6 * len(layout) > len(d):
                    continue
                rows = [struct.unpack_from("<BBHH", d, o + 6 * k) for k in range(len(layout))]
                if all(r[:2] == want and r[2] == rows[0][2] + k and r[3] == 4
                       for k, (r, want) in enumerate(zip(rows, layout))):
                    found.add(rows[0][2] - first)
    if len(found) != 1:
        raise SignalError(f"the signals of 0x{frame:03X} aren't there as expected ({len(found)} places)")
    return found.pop()


def high_number(d: bytes) -> int:
    """How far the signals from 900 up moved: the same for all of them.
    Records (frame, number of signals, bits, first number, address)."""
    groups: dict[tuple[int, int], set[int]] = {(f, n): set() for f, n, _ in HIGH}
    for i in range(0, len(d) - 11, 4):
        f, n, _, number, _ = struct.unpack_from("<HHHHI", d, i)
        if (f, n) in groups and 900 <= number < 2000:
            groups[f, n].add(number)
    moved = [off for off in range(-200, 201)
             if all(first + off in groups[f, n] for f, n, first in HIGH)]
    if len(moved) != 1:
        raise SignalError(f"the signals of 0x229 and 0x328 aren't there as expected ({len(moved)} fits)")
    return moved[0]


def numbers(d: bytes) -> tuple[int, int, int]:
    """(info, limit, high), as in sigmap.c, from the SensorFramework file"""
    return low_number(d, *INFO), low_number(d, *LIMIT), high_number(d)


def table(text: str) -> dict[str, tuple[int, int, int]]:
    """The lines of sigmap.c"""
    rows = re.findall(r'^\s*\{"([\d.]+)",\s*(-?\d+),\s*(-?\d+),\s*(-?\d+)\},', text, re.M)
    return {v: (int(a), int(b), int(c)) for v, a, b, c in rows}


def line(version: str, n: tuple[int, int, int]) -> str:
    first = f'    {{"{version}",'
    return f"{first:<21}{n[0]},   {n[1]},    {n[2]}}},"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", nargs="+", type=Path, help="an unpacked firmware")
    args = ap.parse_args(argv)
    have = table(TABLE.read_text(encoding="utf-8"))
    bad = 0
    for folder in args.folder:
        try:
            version = re.search(rb"NAC_SOC_SYS_([\d.]+\d)", (folder / "etc/os-release").read_bytes())
            if not version:
                raise SignalError("etc/os-release doesn't say the version")
            v = version[1].decode()
            n = numbers((folder / "usr/bin/SensorFramework").read_bytes())
        except (OSError, SignalError, struct.error) as e:
            print(f"{folder}: can't read it: {e}")
            bad = 1
            continue
        if have.get(v) == n:
            print(f"{v}: in the table")
        else:
            print(f"{v}: {'WRONG in' if v in have else 'not in'} the table, the line for {TABLE.name}:\n{line(v, n)}")
            bad = 1
    return bad


if __name__ == "__main__":
    sys.exit(main())
