"""tools/firmware_tables.py: the lines for the tables of firmware-dependent addresses."""

import hashlib
import importlib.util
import re
import struct
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
FIRMWARES = REPO.parents[2] / "NAC_experiment" / "NAC_firmware"  # only on the owner's PC

spec = importlib.util.spec_from_file_location("firmware_tables", REPO / "tools" / "firmware_tables.py")
ft = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ft)

SIZE = 0x8000


def elf(words: dict[int, int], data_at: int = 0x6000) -> bytearray:
    """A library at address 0: code up to data_at, then data"""
    d = bytearray(SIZE)
    d[:6] = b"\x7fELF\x01\x01"
    struct.pack_into("<I", d, 28, 52)
    struct.pack_into("<HH", d, 42, 32, 2)
    struct.pack_into("<8I", d, 52, 1, 0, 0, 0, data_at, data_at, 5, 0)
    struct.pack_into("<8I", d, 84, 1, data_at, data_at, data_at, SIZE - data_at, SIZE - data_at, 6, 0)
    for at, w in words.items():
        struct.pack_into("<I", d, at, w)
    return d


def nme() -> bytearray:
    words = {0x100 + 4 * k: w for k, w in enumerate(ft.VERSION)}
    words |= {0x200 + 4 * k: w for k, w in enumerate(ft.VERSION)}
    words |= {0x300 + 4 * k: w for k, w in enumerate(ft.DISPATCH)}
    words |= {0x400: ft.DISPATCH[0], 0x404: ft.DISPATCH[1], 0x408: 0xE1520001}  # the other channel's
    words |= {0x580 + o: w for o, w in ft.UNEXPECTED_WORDS.items()}
    words |= {0x600 + 4 * k: w for k, w in enumerate(ft.ROUTE)}
    words |= {0x600 + o: w for o, w in ft.ROUTE_WORDS.items()}
    for at in (0x590, 0x5A0, 0x690, 0x6A0):  # both call the same two functions
        words[at] = 0xEB000000 | ((0x800 + (at & 0xF0) % 0x20 - at - 8) // 4 & 0xFFFFFF)
    words[0x7000] = 0x300
    return elf(words)


def test_finds_the_lanes_places():
    assert ft.nmelib(bytes(nme())) == (0x104, 0x204, 0x300, 0x7000, 0x580, 0x600)
    two = nme()
    struct.pack_into("<I", two, 0x7100, 0x300)
    with pytest.raises(ft.NotFound, match="2 places"):
        ft.nmelib(bytes(two))
    other = nme()
    struct.pack_into("<I", other, 0x688, 0)
    with pytest.raises(ft.NotFound, match="routeMessage"):
        ft.nmelib(bytes(other))
    with pytest.raises(ft.NotFound):
        ft.nmelib(b"nothing")


def test_bluetooth_library():
    gate = bytes.fromhex("0030d0e5 000053e3 0304001a 743a9fe5 bf2300e3 0400a0e3")
    d = bytes(100) + gate + bytes(50) + ft.OLD_UUID + b"\0PSA\0" + bytes(20)
    sha, uuid_at, name_at, gate_at, patched = ft.spp(d, [])
    assert (uuid_at, name_at, gate_at) == (174, 191, 108)
    want = d.replace(ft.OLD_UUID, ft.AA_UUID).replace(b"PSA", b"MIP").replace(b"\x03\x04\x00\x1a", b"\x03\x04\x00\xea")
    assert sha == hashlib.sha256(d).hexdigest() and patched == hashlib.sha256(want).hexdigest()
    # without a gate only a library already known to have none
    none = d.replace(gate, bytes(24))
    with pytest.raises(ft.NotFound, match="gate"):
        ft.spp(none, [])
    assert ft.spp(none, [(hashlib.sha256(none).hexdigest(), 0, 0, 0, "")])[3] == 0


def test_the_lines_are_written_as_in_the_source():
    for source, _, read, _, line in ft.TABLES:
        text = source.read_text(encoding="utf-8")
        rows = read(text)
        assert len(rows) >= 2
        for n in rows:
            assert line(n) in text, source.name


def test_table_sizes_agree():
    header = ft.NAVMUTE.with_suffix(".h").read_text(encoding="utf-8")
    assert int(re.search(r"#define NAVMUTE_LIBS (\d+)", header)[1]) == len(
        ft.navmute_rows(ft.NAVMUTE.read_text(encoding="utf-8")))


@pytest.mark.skipif(not FIRMWARES.is_dir(), reason="the unpacked firmwares aren't on this PC")
def test_the_tables_match_the_firmwares():
    folders = [p for p in FIRMWARES.iterdir() if (p / "usr/bin/SensorFramework").is_file()]
    assert folders and ft.main([str(p) for p in folders]) == 0
