"""Make a speed limit map for the NAC from OpenStreetMap data.

    python tools/make_speed_map.py hungary            -> dist/nac-speedmap-hungary-<date>.dat
    python tools/make_speed_map.py --list             the countries and regions there are
    python tools/make_speed_map.py --list germany     the parts of one
    python tools/make_speed_map.py hungary --file hungary.osm.pbf    use a file you have
    python tools/make_speed_map.py --at 47.4979,19.0402,90 FILE.dat  look a position up

The data comes from download.geofabrik.de and is kept in build/osm, so a second
run downloads it only if there is a newer one. Needs `pip install osmium`.

The map holds every road open to cars, with its name and its limit in each
direction. A road without a limit in OpenStreetMap is in it too, as "not known":
left out, the car would be matched to the next street. The file's format is in
speed_map.py.

Map data (c) OpenStreetMap contributors, available under the Open Database
License (openstreetmap.org/copyright). That also covers the files made here.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import re
import struct
import sys
import time
import urllib.error
import urllib.request
import zlib
from array import array
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import speed_map as fmt  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
CACHE = ROOT / "build" / "osm"
INDEX = "https://download.geofabrik.de/index-v1-nogeom.json"

SIMPLIFY = 2.0        # units: how far a left-out point may be off the line
MAX_SPAN = 20000      # units: a segment must fit the format's 16-bit offsets

# What a limit given as a zone ("HU:urban") means, km/h. Only zones whose limit
# is the same for a car everywhere in the country; any other stays "not known".
ZONES = {
    "AT": {"urban": 50, "rural": 100, "motorway": 130},
    "BE": {"urban": 50, "motorway": 120},
    "BG": {"urban": 50, "rural": 90, "motorway": 140},
    "CH": {"urban": 50, "rural": 80, "trunk": 100, "motorway": 120},
    "CZ": {"urban": 50, "rural": 90, "motorway": 130},
    "DE": {"urban": 50, "rural": 100, "motorway": fmt.NO_LIMIT},
    "DK": {"urban": 50, "rural": 80, "motorway": 130},
    "FR": {"urban": 50, "motorway": 130},
    "HR": {"urban": 50, "rural": 90, "trunk": 110, "motorway": 130},
    "HU": {"living_street": 20, "urban": 50, "rural": 90, "trunk": 110, "motorway": 130},
    "IT": {"urban": 50, "rural": 90, "trunk": 110, "motorway": 130},
    "PL": {"living_street": 20, "urban": 50, "rural": 90, "motorway": 140},
    "PT": {"urban": 50, "rural": 90, "motorway": 120},
    "RO": {"urban": 50, "rural": 90, "motorway": 130},
    "SI": {"urban": 50, "rural": 90, "trunk": 110, "motorway": 130},
    "SK": {"urban": 50, "rural": 90, "motorway": 130},
}

SKIP_SERVICE = {"driveway", "parking_aisle", "drive-through", "emergency_access"}
CLOSED = {"no", "private", "agricultural", "forestry", "emergency"}


class MapError(Exception):
    pass


# ---- the limit of a road ------------------------------------------------------

def parse_limit(value: str | None) -> int:
    """km/h from a maxspeed value; fmt.UNKNOWN for what a car can't rely on."""
    value = (value or "").strip()
    if value == "none":
        return fmt.NO_LIMIT
    m = re.fullmatch(r"(\d{1,3})(?:\.\d+)?\s*(km/h|kmh|kph|mph)?", value)
    if m:
        kmh = int(m[1]) * (1.609344 if m[2] == "mph" else 1)
        return round(kmh) if 0 < kmh < 200 else fmt.UNKNOWN
    m = re.fullmatch(r"([A-Z]{2}):(?:zone:?)?(\d{2}|[a-z_]+)", value)
    if m:
        if m[2].isdigit():
            return int(m[2])
        return ZONES.get(m[1], {}).get(m[2], fmt.UNKNOWN)
    return fmt.UNKNOWN


def limits(tags: dict[str, str]) -> tuple[int, int]:
    """The limits along and against the road's points."""
    both = parse_limit(tags.get("maxspeed"))
    for key in ("maxspeed:type", "source:maxspeed", "zone:maxspeed", "zone:traffic"):
        both = both or parse_limit(tags.get(key))
    return (parse_limit(tags.get("maxspeed:forward")) or both,
            parse_limit(tags.get("maxspeed:backward")) or both)


def road_of(tags: dict[str, str]) -> tuple[str, int, int, int, int, bool] | None:
    """(name, limit along, limit against, class, flags, reversed), or None for
    a way that a car doesn't drive on."""
    cls = tags.get("highway")
    if cls not in fmt.CLASSES or tags.get("area") == "yes":
        return None
    if cls == "service" and tags.get("service") in SKIP_SERVICE:
        return None
    access = next((tags[k] for k in ("motorcar", "motor_vehicle", "vehicle", "access") if k in tags), "")
    if access in CLOSED:
        return None
    fwd, back = limits(tags)
    flags = 0
    oneway = tags.get("oneway", "")
    if oneway in ("yes", "true", "1", "-1") or (oneway != "no" and (
            cls == "motorway" or tags.get("junction") in ("roundabout", "circular"))):
        flags |= fmt.ONEWAY
    if tags.get("tunnel", "no") != "no":
        flags |= fmt.TUNNEL
    if tags.get("bridge", "no") != "no":
        flags |= fmt.BRIDGE
    if "maxspeed:conditional" in tags:
        flags |= fmt.CONDITIONAL
    if oneway == "-1":
        fwd, back = back, fwd
    return (tags.get("name") or tags.get("ref") or "", fwd, back, fmt.CLASSES.index(cls), flags,
            oneway == "-1")


# ---- the file -----------------------------------------------------------------

def simplify(pts: list[tuple[int, int]], kx: float) -> list[tuple[int, int]]:
    """Leaves out points that are within SIMPLIFY of the line (Douglas-Peucker)."""
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    todo = [(0, len(pts) - 1)]
    while todo:
        a, b = todo.pop()
        ax, ay = pts[a]
        dx, dy = (pts[b][0] - ax) * kx, pts[b][1] - ay
        length2 = dx * dx + dy * dy
        worst, at = SIMPLIFY, 0
        for i in range(a + 1, b):
            x, y = (pts[i][0] - ax) * kx, pts[i][1] - ay
            t = min(1, max(0, (x * dx + y * dy) / length2)) if length2 else 0
            d = math.hypot(x - t * dx, y - t * dy)
            if d > worst:
                worst, at = d, i
        if at:
            keep[at] = True
            todo += [(a, at), (at, b)]
    return [p for p, k in zip(pts, keep) if k]


class Writer:
    def __init__(self):
        self.roads = bytearray()
        self.nroads = 0
        self.names = {"": 0}
        self.name_data = bytearray(b"\0")
        self.cells: dict[tuple[int, int], bytearray] = defaultdict(bytearray)
        self.metres = defaultdict(float)        # by (class, whether the limit is known)

    def add(self, pts: list[tuple[float, float]], road) -> None:
        """pts: (lon, lat) in degrees."""
        name, fwd, back, cls, flags, backwards = road
        units = [(round(x / fmt.UNIT), round(y / fmt.UNIT)) for x, y in pts]
        units = [p for i, p in enumerate(units) if i == 0 or p != units[i - 1]]
        if len(units) < 2:
            return
        if backwards:
            units.reverse()
        kx = math.cos(math.radians(pts[0][1]))
        units = self._split(simplify(units, kx))
        for (x1, y1), (x2, y2) in zip(units, units[1:]):
            self.metres[cls, fwd != 0] += math.hypot((x2 - x1) * kx, y2 - y1) * 111320 * fmt.UNIT

        if name not in self.names:
            self.names[name] = len(self.name_data)
            self.name_data += name.encode().replace(b"\0", b"") + b"\0"
        index = self.nroads
        self.nroads += 1
        self.roads += fmt.ROAD.pack(self.names[name], fwd, back, cls, flags)

        runs: dict[tuple[int, int], list[list[int]]] = {}
        for i, (a, b) in enumerate(zip(units, units[1:])):
            for cell in self._cells(a, b, kx):
                parts = runs.setdefault(cell, [])
                if parts and parts[-1][1] == i and i + 2 - parts[-1][0] <= fmt.MAX_RUN:
                    parts[-1][1] = i + 1
                else:
                    parts.append([i, i + 1])
        for (col, row), parts in runs.items():
            ox, oy = col * fmt.CELL, row * fmt.CELL
            for first, last in parts:
                out = self.cells[col, row]
                out += struct.pack("<IBB", index, last - first + 1, 0)
                for x, y in units[first:last + 1]:
                    out += struct.pack("<hh", x - ox, y - oy)

    @staticmethod
    def _split(pts):
        out = [pts[0]]
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            n = max(abs(x2 - x1), abs(y2 - y1)) // MAX_SPAN + 1
            out += [(x1 + (x2 - x1) * i // n, y1 + (y2 - y1) * i // n) for i in range(1, n + 1)]
        return out

    @staticmethod
    def _cells(a, b, kx):
        """The cells that the segment a-b comes within MARGIN of."""
        mx = fmt.MARGIN / max(kx, 0.1)
        (x1, y1), (x2, y2) = a, b
        rows = range(math.floor((min(y1, y2) - fmt.MARGIN) / fmt.CELL),
                     math.floor((max(y1, y2) + fmt.MARGIN) / fmt.CELL) + 1)
        for row in rows:
            # the part of the segment near this row
            if y1 == y2:
                lo, hi = min(x1, x2), max(x1, x2)
            else:
                t = sorted(((row * fmt.CELL - fmt.MARGIN - y1) / (y2 - y1),
                            ((row + 1) * fmt.CELL + fmt.MARGIN - y1) / (y2 - y1)))
                t = [min(1, max(0, v)) for v in t]
                lo, hi = sorted(x1 + (x2 - x1) * v for v in t)
            for col in range(math.floor((lo - mx) / fmt.CELL), math.floor((hi + mx) / fmt.CELL) + 1):
                yield col, row

    def data(self, region: str, date: int) -> bytes:
        if not self.cells:
            raise MapError("no roads in this file")
        cols = [c for c, _ in self.cells]
        rows = [r for _, r in self.cells]
        west, south = min(cols), min(rows)
        ncols, nrows = max(cols) - west + 1, max(rows) - south + 1
        if ncols * nrows > 8_000_000:
            raise MapError("this region is too large for one map: use parts of it (see --list)")
        index = array("I")
        runs = bytearray()
        for row in range(south, south + nrows):
            for col in range(west, west + ncols):
                index.append(len(runs))
                runs += self.cells.get((col, row), b"")
        index.append(len(runs))
        if sys.byteorder == "big":
            index.byteswap()
        body = b"".join((index.tobytes(), runs, self.roads, self.name_data))
        return fmt.HEADER.pack(fmt.MAGIC, fmt.FORMAT, 0, region.encode()[:31], date,
                               west * fmt.CELL, south * fmt.CELL, ncols, nrows, self.nroads,
                               len(runs), len(self.name_data), zlib.crc32(body)) + body


def build(pbf: Path) -> Writer:
    import osmium
    out = Writer()
    ways = (osmium.FileProcessor(str(pbf), osmium.osm.NODE | osmium.osm.WAY)
            .with_locations()
            .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY))
            .with_filter(osmium.filter.KeyFilter("highway")))
    for way in ways:
        road = road_of({t.k: t.v for t in way.tags})
        if road:
            out.add([(n.lon, n.lat) for n in way.nodes if n.location.valid()], road)
            if out.nroads % 100000 == 0:
                print(f"  {out.nroads} roads", flush=True)
    return out


def data_date(pbf: Path) -> int:
    """The day the data is from, as yyyymmdd."""
    import osmium
    stamp = osmium.io.Reader(str(pbf)).header().get("osmosis_replication_timestamp")
    m = re.match(r"(\d{4})-(\d\d)-(\d\d)", stamp or "")
    return int("".join(m.groups())) if m else int(time.strftime("%Y%m%d", time.gmtime(pbf.stat().st_mtime)))


# ---- Geofabrik ----------------------------------------------------------------

def fetch(url: str):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "make_speed_map"}),
                                  timeout=60)


def regions() -> dict[str, dict]:
    with fetch(INDEX) as r:
        found = [f["properties"] for f in json.load(r)["features"]]
    return {p["id"]: p for p in found if "pbf" in p.get("urls", {})}


def find_region(name: str, known: dict[str, dict]) -> dict:
    key = name.strip().lower()
    if key in known:
        return known[key]
    same = [p for p in known.values()
            if p["name"].lower() == key or key.upper() in p.get("iso3166-1:alpha2", [])]
    if len(same) == 1:
        return same[0]
    near = sorted(i for i, p in known.items() if key in i or key in p["name"].lower())
    raise MapError(f"unknown region {name!r}" + (f"; did you mean: {', '.join(near[:10])}?" if near
                                                 else " (see --list)"))


def download(region: dict) -> Path:
    url = region["urls"]["pbf"]
    path = CACHE / (region["id"].replace("/", "-") + ".osm.pbf")
    with fetch(url + ".md5") as r:
        md5 = r.read().split()[0].decode()
    done = path.with_suffix(".md5")
    if path.is_file() and done.is_file() and done.read_text() == md5:
        print(f"Using {path}, still the newest")
        return path
    CACHE.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    digest = hashlib.md5()
    with fetch(url) as r, part.open("wb") as f:
        size = int(r.headers.get("Content-Length") or 0)
        print(f"Downloading {r.url} ({size / 1e6:.0f} MB)", flush=True)
        got, shown = 0, 0
        while chunk := r.read(1 << 20):
            f.write(chunk)
            digest.update(chunk)
            got += len(chunk)
            if size and got * 10 // size > shown:
                shown = got * 10 // size
                print(f"  {shown * 10}%", flush=True)
    if digest.hexdigest() != md5:
        part.unlink()
        raise MapError("the download is damaged (checksum); please run it again")
    part.replace(path)
    done.write_text(md5)
    return path


# ---- commands -----------------------------------------------------------------

def report(w: Writer) -> None:
    print(f"{'road type':16}{'km':>9}  with a limit")
    total = known = 0.0
    for i, cls in enumerate(fmt.CLASSES):
        yes, no = w.metres[i, True] / 1000, w.metres[i, False] / 1000
        total, known = total + yes + no, known + yes
        if yes + no:
            print(f"{cls:16}{yes + no:9.0f}  {100 * yes / (yes + no):3.0f}%")
    if total:
        print(f"{'all':16}{total:9.0f}  {100 * known / total:3.0f}%")


def look_up(where: str, path: Path) -> None:
    parts = [float(v) for v in where.split(",")]
    if len(parts) not in (2, 3):
        raise MapError("--at needs LAT,LON or LAT,LON,HEADING")
    m = fmt.SpeedMap(path.read_bytes())
    print(f"{m.region}, data from {m.date}")
    hit = m.match(*parts)
    if not hit:
        print("no road here")
        return
    limit = {fmt.UNKNOWN: "limit not known", fmt.NO_LIMIT: "no limit"}.get(hit.limit, f"{hit.limit} km/h")
    print(f"{hit.name or '(no name)'} ({hit.cls}), {hit.distance:.0f} m away: {limit}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("region", nargs="?", help="a country or region, e.g. hungary or germany/bayern")
    ap.add_argument("--file", type=Path, help="an .osm.pbf file to use instead of downloading")
    ap.add_argument("--out", type=Path, default=DIST, help="the folder for the map (default: dist)")
    ap.add_argument("--list", action="store_true", help="show the regions")
    ap.add_argument("--at", metavar="LAT,LON[,HEADING]", help="look a position up in a map file")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        if args.at:
            if not args.region:
                ap.error("--at needs the map file")
            look_up(args.at, Path(args.region))
            return 0
        if args.list:
            known = regions()
            parent = find_region(args.region, known)["id"] if args.region else None
            for i, p in sorted(known.items()):
                if (p.get("parent") == parent) if parent else ("iso3166-1:alpha2" in p):
                    print(f"{i:32}{p['name']}")
            return 0
        if not args.region:
            ap.error("which region? (--list shows them)")
        if importlib.util.find_spec("osmium") is None:      # before a long download
            raise MapError("this needs the osmium package: pip install osmium")
        if args.file:
            name, pbf = args.region.lower(), args.file
            if not pbf.is_file():
                raise MapError(f"no such file: {pbf}")
        else:
            region = find_region(args.region, regions())
            name, pbf = region["id"], download(region)
        name = re.sub(r"[^a-z0-9]+", "-", name).strip("-")
        print(f"Reading {pbf}", flush=True)
        w = build(pbf)
        date = data_date(pbf)
        data = w.data(name, date)
        fmt.SpeedMap(data)
        report(w)
        args.out.mkdir(parents=True, exist_ok=True)
        path = args.out / f"nac-speedmap-{name}-{date}.dat"
        path.write_bytes(data)
        print(f"{path}: {w.nroads} roads, {len(data) / 1e6:.1f} MB")
        return 0
    except (MapError, fmt.BadMap, urllib.error.URLError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
