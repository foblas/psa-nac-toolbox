"""tools/make_usb_update.py: the USB update packages and remove files
(USB_UPDATE_PLAN.md). The updater itself is tested by tools/test_usbupdate.py."""

from __future__ import annotations

import gzip
import importlib.util
import json
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("make_usb_update", ROOT / "tools" / "make_usb_update.py")
mk = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(mk)

ALLOWED_TOP = {"APP", "VERSION", "install.sh", "remove.sh"}
ALLOWED_DIRS = ("bin/", "start.d/", "etc/", "share/")


def members(path: Path) -> dict[str, tuple[tarfile.TarInfo, bytes]]:
    with tarfile.open(path, "r:gz") as tar:
        return {m.name: (m, tar.extractfile(m).read()) for m in tar.getmembers()}


@pytest.mark.parametrize("app", list(mk.APPS))
def test_package_holds_the_app_and_its_files(tmp_path, app):
    out = mk.build_package(app, "7", tmp_path)
    assert out.name == f"nac-update-{app}-7.tar.gz"
    m = members(out)
    assert set(m) == {"APP", "VERSION", *mk.APPS[app]}
    assert m["APP"][1] == f"{app}\n".encode()
    assert m["VERSION"][1] == b"7\n"
    for name, (info, data) in m.items():
        assert info.isfile(), name
        assert info.uid == 0 and info.gid == 0
        assert name in ALLOWED_TOP or name.startswith(ALLOWED_DIRS), name
        if name in mk.APPS[app]:
            assert data == (mk.CUSTOM / name).read_bytes(), name
        expected = 0o755 if name.startswith(("bin/", "start.d/")) else 0o644
        assert info.mode == expected, (name, oct(info.mode))
        if not name.startswith("bin/"):
            assert b"\r" not in data, name


def test_package_is_plain_gzip_and_reproducible(tmp_path):
    a = mk.build_package("topswipe", "3", tmp_path / "a", mtime=1_700_000_000)
    b = mk.build_package("topswipe", "3", tmp_path / "b", mtime=1_700_000_000)
    assert a.read_bytes() == b.read_bytes()
    assert gzip.decompress(a.read_bytes())  # gzip -t on the NAC checks the same


def test_updater_package_holds_the_updater(tmp_path):
    m = members(mk.build_package("usbupdate", "2", tmp_path))
    assert m["start.d/40-usbupdate.sh"][1].startswith(b"#!/bin/sh\n")


@pytest.mark.parametrize("version", ["", "1.2", "v3", "-1", "3 "])
def test_version_must_be_a_number(tmp_path, version):
    with pytest.raises(mk.BuildError):
        mk.build_package("appserver", version, tmp_path)


def test_unknown_app(tmp_path):
    with pytest.raises(mk.BuildError, match="unknown app"):
        mk.build_package("nope", "1", tmp_path)


def test_program_not_matching_the_manifest_is_refused(tmp_path, monkeypatch):
    custom = tmp_path / "custom"
    for rel in mk.APPS["appserver"]:
        (custom / rel).parent.mkdir(parents=True, exist_ok=True)
        (custom / rel).write_bytes((mk.CUSTOM / rel).read_bytes())
    (custom / "bin" / "nac-urlpsa").write_bytes(b"\x7fELF changed")
    monkeypatch.setattr(mk, "CUSTOM", custom)
    with pytest.raises(mk.BuildError, match="manifest"):
        mk.build_package("appserver", "1", tmp_path / "out")


def test_script_with_crlf_is_refused(tmp_path, monkeypatch):
    custom = tmp_path / "custom"
    (custom / "start.d").mkdir(parents=True)
    (custom / "start.d" / "40-usbupdate.sh").write_bytes(b"#!/bin/sh\r\necho hi\r\n")
    monkeypatch.setattr(mk, "CUSTOM", custom)
    with pytest.raises(mk.BuildError, match="CRLF"):
        mk.build_package("usbupdate", "1", tmp_path / "out")


def test_remove_files(tmp_path):
    assert mk.build_remove("topswipe", tmp_path).name == "nac-remove-topswipe.txt"
    assert mk.build_remove("all", tmp_path).name == "nac-remove-all.txt"
    with pytest.raises(mk.BuildError):
        mk.build_remove("usbupdate", tmp_path)
    with pytest.raises(mk.BuildError):
        mk.build_remove("Bad Name", tmp_path)


def test_every_start_script_and_program_has_an_app():
    """A new start.d script or installed program must be given an app here (or
    listed as deliberately left out)."""
    owned = {rel for files in mk.APPS.values() for rel in files}
    assert len(owned) == sum(len(f) for f in mk.APPS.values()), "a file in two apps"
    not_apps = {"start.d/50-ssh.sh", "bin/nac-liveview", "bin/nac-vucspy"}
    scripts = {f"start.d/{p.name}" for p in (mk.CUSTOM / "start.d").glob("*.sh")}
    programs = {f"bin/{n}" for n in json.loads(mk.MANIFEST.read_text(encoding="utf-8"))["programs"]}
    assert (scripts | programs) - not_apps <= owned
    assert not (owned & not_apps)


def test_cli(tmp_path, capsys):
    assert mk.main(["appserver", "5", "--out", str(tmp_path)]) == 0
    assert (tmp_path / "nac-update-appserver-5.tar.gz").is_file()
    assert mk.main(["--remove", "appserver", "--out", str(tmp_path)]) == 0
    assert mk.main(["nope", "1", "--out", str(tmp_path)]) == 1
    assert "unknown app" in capsys.readouterr().err
