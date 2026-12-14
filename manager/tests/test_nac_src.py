"""nac/: the committed programs match the manifest, and the manifest matches
the sources (a source change without a rebuild fails here: run
tools/build_nac.py, see nac/BUILD.md)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("build_nac", ROOT / "tools" / "build_nac.py")
build_nac = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(build_nac)

MANIFEST = json.loads((ROOT / "nac" / "manifest.json").read_text(encoding="utf-8"))


def test_sources_were_rebuilt():
    assert MANIFEST["source_sha256"] == build_nac.source_hash(), \
        "nac/ changed since the last build: run python tools/build_nac.py"


def test_committed_programs_match_the_manifest():
    assert set(MANIFEST["programs"]) == set(build_nac.INSTALL)
    for name, info in MANIFEST["programs"].items():
        data = (build_nac.BIN_DIR / name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == info["sha256"], name
        assert len(data) == info["size"]
        assert info["installed_as"] == build_nac.INSTALL[name]


# Dynamically linked on purpose: against the NAC's own libraries (see the Makefile).
DYNAMIC = {"nac-urlpsa"}


def test_nac_urlpsa_needs_only_the_nacs_persistence_library():
    data = (build_nac.BIN_DIR / "nac-urlpsa").read_bytes()
    assert b"/lib/ld-linux-armhf.so.3\x00" in data  # the NAC's loader
    assert b"libpersistence_client_library.so.7\x00" in data
    # no libc of its own: the build machine's is far newer than the NAC's 2.18
    assert b"libc.so.6" not in data and b"GLIBC_" not in data


def test_programs_are_static_arm_executables():
    for name in set(MANIFEST["programs"]) - DYNAMIC:
        data = (build_nac.BIN_DIR / name).read_bytes()
        assert data[:4] == b"\x7fELF" and data[4] == 1 and data[5] == 1  # 32-bit, little-endian
        assert int.from_bytes(data[18:20], "little") == 40  # EM_ARM
        # static: no program header asks for a dynamic loader (PT_INTERP = 3)
        phoff = int.from_bytes(data[28:32], "little")
        phentsize = int.from_bytes(data[42:44], "little")
        phnum = int.from_bytes(data[44:46], "little")
        types = [int.from_bytes(data[phoff + i * phentsize:phoff + i * phentsize + 4], "little")
                 for i in range(phnum)]
        assert types and 3 not in types, name


def test_source_hash_ignores_docs_and_line_endings(tmp_path, monkeypatch):
    src = tmp_path / "nac_src"
    (src / "apps" / "a").mkdir(parents=True)
    (src / "apps" / "a" / "x.c").write_bytes(b"int x;\n")
    (src / "Makefile").write_bytes(b"all:\n")
    monkeypatch.setattr(build_nac, "SRC", src)
    h = build_nac.source_hash()
    (src / "BUILD.md").write_text("docs")
    (src / "out").mkdir()
    (src / "out" / "prog").write_bytes(b"\x7fELF")
    assert build_nac.source_hash() == h
    (src / "apps" / "a" / "x.c").write_bytes(b"int x;\r\n")
    assert build_nac.source_hash() == h
    (src / "apps" / "a" / "x.c").write_bytes(b"int y;\n")
    assert build_nac.source_hash() != h
