"""The speed limit map file for the NAC: its format, a reader and the road matcher.

make_speed_map.py writes these files. This module is the reference for the
NAC's own reader: the format is made to be used straight from an mmap, without
loading it.

The file, little-endian:

    header   HEADER, 96 bytes
    cells    (ncols * nrows + 1) x u32: where each cell's runs start in `runs`;
             the next entry is where they end. Row by row from the south-west.
    runs     per run: u32 road, u8 number of points, u8 0, then that many
             (i16 x, i16 y) from the cell's south-west corner, in UNITs
    roads    ROAD, 8 bytes each: u32 name (offset in `names`), u8 limit along
             the points, u8 limit against them, u8 class, u8 flags
    names    UTF-8, each ending in a 0 byte; offset 0 is the empty name

A road is in every cell that it comes within MARGIN of, so a lookup needs only
the cell the car is in. Limits are km/h; 0 = not known, 255 = no limit.
The CRC-32 is of everything after the header.
"""

from __future__ import annotations

import math
import struct
import zlib
from dataclasses import dataclass

MAGIC = b"NACSPEED"
FORMAT = 1
UNIT = 1e-5           # degrees, about 1.1 m
CELL = 1000           # units: 0.01 degrees
MARGIN = 50           # units
MAX_RUN = 255         # points

UNKNOWN = 0
NO_LIMIT = 255

# magic, format, flags, region name, data date (yyyymmdd), west and south in
# UNITs, columns, rows, roads, size of runs, size of names, CRC-32
HEADER = struct.Struct("<8sHH32sIiiIIIIII16x")
ROAD = struct.Struct("<IBBBB")

CLASSES = ("motorway", "trunk", "primary", "secondary", "tertiary", "unclassified",
           "residential", "living_street", "service", "road",
           "motorway_link", "trunk_link", "primary_link", "secondary_link", "tertiary_link")

ONEWAY = 1            # only along the points
TUNNEL = 2
BRIDGE = 4
CONDITIONAL = 8       # another limit applies at some times


class BadMap(Exception):
    pass


@dataclass
class Match:
    road: int
    name: str
    limit: int        # in the direction driven
    distance: float   # metres
    cls: str
    flags: int


class SpeedMap:
    def __init__(self, data):
        if len(data) < HEADER.size:
            raise BadMap("too short")
        (magic, fmt, _flags, region, self.date, self.west, self.south, self.ncols, self.nrows,
         self.nroads, self.runs_size, self.names_size, crc) = HEADER.unpack_from(data)
        if magic != MAGIC:
            raise BadMap("not a speed limit map")
        if fmt != FORMAT:
            raise BadMap(f"format {fmt}, expected {FORMAT}")
        self.region = region.rstrip(b"\0").decode()
        self.cells = HEADER.size
        self.runs = self.cells + 4 * (self.ncols * self.nrows + 1)
        self.roads = self.runs + self.runs_size
        self.names = self.roads + ROAD.size * self.nroads
        if len(data) != self.names + self.names_size:
            raise BadMap("wrong size")
        if zlib.crc32(memoryview(data)[HEADER.size:]) != crc:
            raise BadMap("damaged (checksum)")
        self.data = data

    def road(self, i: int):
        name, fwd, back, cls, flags = ROAD.unpack_from(self.data, self.roads + ROAD.size * i)
        at = self.names + name
        return self.data[at:self.data.index(0, at)].decode(), fwd, back, CLASSES[cls], flags

    def near(self, lat: float, lon: float):
        """(road, x1, y1, x2, y2) in metres from the position, per segment of its cell."""
        x, y = lon / UNIT - self.west, lat / UNIT - self.south
        col, row = int(x // CELL), int(y // CELL)
        if not (0 <= col < self.ncols and 0 <= row < self.nrows):
            return
        at, end = struct.unpack_from("<II", self.data, self.cells + 4 * (row * self.ncols + col))
        ky = 111320 * UNIT
        kx = ky * math.cos(math.radians(lat))
        x, y = x - col * CELL, y - row * CELL
        at, end = at + self.runs, end + self.runs
        while at < end:
            road, n = struct.unpack_from("<IB", self.data, at)
            pts = struct.unpack_from(f"<{2 * n}h", self.data, at + 6)
            at += 6 + 4 * n
            for i in range(0, 2 * n - 2, 2):
                yield (road, (pts[i] - x) * kx, (pts[i + 1] - y) * ky,
                       (pts[i + 2] - x) * kx, (pts[i + 3] - y) * ky)

    def match(self, lat: float, lon: float, heading: float | None = None,
              previous: int | None = None, reach: float = 35) -> Match | None:
        """The road the car is most likely on. `heading` in degrees, None when
        standing; `previous`: the name matched last, which is preferred, so
        that a crossing street doesn't win for a moment."""
        best = None
        for road, x1, y1, x2, y2 in self.near(lat, lon):
            dx, dy = x2 - x1, y2 - y1
            length2 = dx * dx + dy * dy
            if length2 == 0:
                continue
            t = min(1, max(0, -(x1 * dx + y1 * dy) / length2))
            dist = math.hypot(x1 + t * dx, y1 + t * dy)
            if dist > reach:
                continue
            name, fwd, back, cls, flags = self.road(road)
            against = False
            cost = dist
            if heading is not None:
                off = abs((math.degrees(math.atan2(dx, dy)) - heading + 180) % 360 - 180)
                if off > 90:
                    against, off = True, 180 - off
                if off > 50 or (against and flags & ONEWAY):
                    continue
                cost += off * 0.4
            if cls == "service":
                cost += 10
            if previous is not None and name and name == previous:
                cost -= 8
            if best is None or cost < best[0]:
                best = (cost, Match(road, name, back if against else fwd, dist, cls, flags))
        return best[1] if best else None
