"""tools/make_usb_update.py: the USB update packages and remove files
(USB_UPDATE_PLAN.md). The updater itself is tested by tools/test_usbupdate.py."""

from __future__ import annotations

import gzip
import importlib.util
import json
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("make_usb_update", ROOT / "tools" / "make_usb_update.py")
mk = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(mk)

ALLOWED_TOP = {"APP", "VERSION", "install.sh", "remove.sh"}
ALLOWED_DIRS = ("bin/", "start.d/", "etc/", "share/")


@pytest.fixture(scope="module", autouse=True)
def assembled_files():
    mk.prepare_payload()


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


def test_release_has_one_version_and_contains_every_app(tmp_path):
    from nac_manager.usbupdate import select_packages

    release = mk.build_release("5", tmp_path, mtime=1_700_000_000)
    assert release.name == "nac-release-5.tar.gz"
    assert members(release)["RELEASE"][1] == b"5\n"
    packages = select_packages(str(release))
    assert {package.app for package in packages} == set(mk.APPS)
    for package in packages:
        assert package.version == "5"
        assert package.read() == mk.build_package(package.app, "5", tmp_path, mtime=1_700_000_000).read_bytes()
    assert mk.build_release("5", tmp_path / "other", mtime=1_700_000_000).read_bytes() == release.read_bytes()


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
    not_apps = {"start.d/50-ssh.sh", "bin/nac-liveview", "bin/nac-vucspy", "bin/nac-clustertest"}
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


# --- the NAC settings page (tools/nac_page.py) -------------------------------------------

page = mk.nac_page


def test_the_page_in_payload_is_the_current_build():
    """nac/webapp/dist and the assembled page match the sources. After a change in
    nac/webapp, run npm run build there."""
    assert page.problems() == []
    assert page.INSTALLED == mk.CUSTOM / page.REL
    assert page.REL in mk.APPS["appserver"]


@pytest.fixture
def webapp(tmp_path, monkeypatch):
    """A copy of nac/webapp's sources and built page, with nac_page pointed at it."""
    web = tmp_path / "webapp"
    for rel in page.source_files() + ["dist/nac-page.js", "dist/nac-page.json"]:
        (web / rel).parent.mkdir(parents=True, exist_ok=True)
        (web / rel).write_bytes((page.WEBAPP / rel).read_bytes())
    installed = tmp_path / "custom" / page.REL
    installed.parent.mkdir(parents=True)
    installed.write_bytes(page.DIST_PAGE.read_bytes())
    monkeypatch.setattr(page, "WEBAPP", web)
    monkeypatch.setattr(page, "DIST_PAGE", web / "dist" / "nac-page.js")
    monkeypatch.setattr(page, "DIST_INFO", web / "dist" / "nac-page.json")
    monkeypatch.setattr(page, "INSTALLED", installed)
    monkeypatch.setattr(mk, "CUSTOM", tmp_path / "custom")
    for rel in mk.APPS["appserver"]:
        if rel != page.REL:
            (mk.CUSTOM / rel).parent.mkdir(parents=True, exist_ok=True)
            (mk.CUSTOM / rel).write_bytes((page.ROOT / "payload" / "Data" / "mnt-wt"
                                           / "custom" / rel).read_bytes())
    assert page.problems() == []
    return web


def test_source_hash_reads_crlf_as_lf(webapp):
    before = page.source_hash(webapp)
    f = webapp / "src" / "model.js"
    f.write_bytes(f.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert page.source_hash(webapp) == before
    f.write_bytes(f.read_bytes() + b"// changed\r\n")
    assert page.source_hash(webapp) != before


def test_a_page_older_than_its_sources_is_refused(webapp):
    (webapp / "src" / "model.js").write_bytes((webapp / "src" / "model.js").read_bytes() + b"// changed\n")
    assert any("older than its sources" in p for p in page.problems())
    with pytest.raises(mk.BuildError, match="older than its sources"):
        mk.build_package("appserver", "1", webapp.parent / "out")


def test_a_new_source_file_counts(webapp):
    (webapp / "src" / "extra.js").write_text("export var x = 1;\n")
    assert any("older than its sources" in p for p in page.problems())


def test_a_payload_copy_that_isnt_the_build_is_refused(webapp):
    page.INSTALLED.write_bytes(page.INSTALLED.read_bytes() + b"x")
    with pytest.raises(mk.BuildError, match="isn't the page in nac/webapp/dist"):
        mk.build_package("appserver", "1", webapp.parent / "out")


def test_a_sidecar_that_doesnt_describe_the_page_is_refused(webapp):
    page.DIST_PAGE.write_bytes(page.DIST_PAGE.read_bytes() + b";")
    page.INSTALLED.write_bytes(page.DIST_PAGE.read_bytes())
    assert any("doesn't describe" in p for p in page.problems())


def test_no_built_page(webapp):
    page.DIST_PAGE.unlink()
    assert page.problems() == ["nac/webapp/dist has no built page: run npm run build in nac/webapp"]


def test_the_package_holds_the_page_as_built(webapp):
    m = members(mk.build_package("appserver", "4", webapp.parent / "out"))
    info, data = m[page.REL]
    assert data == page.DIST_PAGE.read_bytes() and info.mode == 0o644
    assert len(data) <= page.LIMIT and not data.endswith(b"\n")  # one line, as webpack writes it
