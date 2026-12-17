"""tools/signal_numbers.py: the signal numbers read from a firmware's SensorFramework."""

import importlib.util
import struct
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
FIRMWARES = REPO.parents[2] / "NAC_experiment" / "NAC_firmware"  # only on the owner's PC

spec = importlib.util.spec_from_file_location("signal_numbers", REPO / "tools" / "signal_numbers.py")
sn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sn)


def program(info: int, limit: int, high: int) -> bytes:
    """A file with the two tables as SensorFramework has them, at 0x8000"""
    head = bytearray(b"\x7fELF\x01\x01".ljust(52, b"\0"))
    struct.pack_into("<I", head, 28, 52)
    struct.pack_into("<HH", head, 42, 32, 1)
    d = head + bytes(32)
    lists = {}
    for (frame, first, layout), moved in ((sn.INFO, info), (sn.LIMIT, limit)):
        lists[frame] = 0x8000 + len(d)
        for k, (width, bit) in enumerate(layout):
            d += struct.pack("<BBHH", width, bit, first + moved + k, 4)
        d += bytes(-len(d) % 4)
    for frame, address in lists.items():
        d += struct.pack("<HHII", frame, 4, 0, address)
    for frame, count, first in sn.HIGH:
        d += struct.pack("<HHHHI", frame, count, 0x7C08, first + high, 0)
    d += bytes(16)
    struct.pack_into("<8I", d, 52, 1, 0, 0x8000, 0x8000, len(d), len(d), 5, 0)
    return bytes(d)


def firmware(folder: Path, version: str, data: bytes) -> Path:
    (folder / "etc").mkdir(parents=True)
    (folder / "usr/bin").mkdir(parents=True)
    (folder / "etc/os-release").write_text(f'NAME="NAC\nLinux"\nVERSION_ID="NAC_SOC_SYS_{version}_NAC"\n')
    (folder / "usr/bin/SensorFramework").write_bytes(data)
    return folder


def test_reads_the_numbers():
    assert sn.numbers(program(0, 0, 0)) == (0, 0, 0)
    assert sn.numbers(program(1, 2, 14)) == (1, 2, 14)
    with pytest.raises(sn.SignalError):
        sn.numbers(b"#!/bin/sh\n" + bytes(100))
    other = bytearray(program(1, 1, 15))
    struct.pack_into("<B", other, 84, 3)  # another width: not the frame we know
    with pytest.raises(sn.SignalError, match="0x169"):
        sn.numbers(bytes(other))


def test_says_what_to_add(tmp_path, capsys):
    new = firmware(tmp_path / "new", "99.01.02.03", program(2, 3, 21))
    assert sn.main([str(new)]) == 1
    out = capsys.readouterr().out
    assert "99.01.02.03: not in the table" in out
    assert sn.table(out) == {"99.01.02.03": (2, 3, 21)}  # a line the table's reader takes
    wrong = firmware(tmp_path / "wrong", "42.01.72.32", program(1, 1, 15))
    assert sn.main([str(wrong)]) == 1 and "42.01.72.32: WRONG in the table" in capsys.readouterr().out
    right = firmware(tmp_path / "right", "42.01.72.32", program(0, 0, 0))
    assert sn.main([str(right)]) == 0 and "42.01.72.32: in the table" in capsys.readouterr().out
    assert sn.main([str(tmp_path / "none")]) == 1


def test_the_table_is_read():
    rows = sn.table(sn.TABLE.read_text(encoding="utf-8"))
    assert rows["42.01.72.32"] == (0, 0, 0) and rows["44.07.05.22"] == (1, 1, 15)
    text = sn.TABLE.read_text(encoding="utf-8")
    for version, n in rows.items():
        assert sn.line(version, n) in text  # printed as it is written there


@pytest.mark.skipif(not FIRMWARES.is_dir(), reason="the unpacked firmwares aren't on this PC")
def test_the_table_matches_the_firmwares():
    folders = [p for p in FIRMWARES.iterdir() if (p / "usr/bin/SensorFramework").is_file()]
    assert folders and sn.main([str(p) for p in folders]) == 0
