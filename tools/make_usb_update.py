"""Build the files for USB updates of the NAC apps (see USB_UPDATE_PLAN.md).

    python tools/make_usb_update.py appserver 13      -> dist/nac-update-appserver-13.tar.gz
    python tools/make_usb_update.py --release 5     -> dist/nac-release-5.tar.gz
    python tools/make_usb_update.py --remove topswipe -> dist/nac-remove-topswipe.txt
    python tools/make_usb_update.py --remove all      -> dist/nac-remove-all.txt
    python tools/make_usb_update.py --list            the apps and their files

A package holds APP, VERSION and the app's files at their paths under
/Data/mnt-wt/custom, taken from payload (the programs as
tools/build_nac.py committed them). It refuses to build from programs that
don't match nac/manifest.json, from a NAC settings page that isn't the
current build of nac/webapp (tools/nac_page.py), or from scripts with CRLF
line endings.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import re
import sys
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "nac" / "manifest.json"
DIST = ROOT / "dist"

sys.path.insert(0, str(ROOT / "nac"))
import nac_payload  # noqa: E402
from nac_payload import APPS  # noqa: E402
sys.path.insert(0, str(ROOT / "tools"))
import nac_page  # noqa: E402  the NAC settings page and its build check

CUSTOM = nac_payload.PAYLOAD / nac_payload.CUSTOM
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


class BuildError(Exception):
    pass


def check_name(app: str) -> None:
    if app not in APPS:
        raise BuildError(f"unknown app {app!r} (known: {', '.join(APPS)})")


def check_version(version: str) -> None:
    if not re.fullmatch(r"[0-9]+", version):
        raise BuildError(f"the version must be a whole number, not {version!r}")


def file_data(rel: str) -> bytes:
    """A file of an app, checked: programs must match the build manifest,
    scripts and settings must have LF line endings."""
    path = CUSTOM / rel
    if not path.is_file():
        raise BuildError(f"{rel}: missing ({path})")
    data = path.read_bytes()
    if nac_payload.is_program(rel):
        programs = json.loads(MANIFEST.read_text(encoding="utf-8"))["programs"]
        name = rel[4:]
        if name not in programs:
            raise BuildError(f"{rel}: not in nac/manifest.json")
        if hashlib.sha256(data).hexdigest() != programs[name]["sha256"]:
            raise BuildError(f"{rel}: doesn't match nac/manifest.json (run tools/build_nac.py)")
    elif rel == nac_page.REL:  # the NAC settings page: built by nac/webapp, one line of ES5
        problems = nac_page.problems()
        if problems:
            raise BuildError(f"{rel}: " + "; ".join(problems))
    else:
        if b"\r" in data:
            raise BuildError(f"{rel}: has CRLF line endings (the NAC's shell needs LF)")
        if rel.endswith(".sh") and not data.startswith(b"#!/bin/sh\n"):
            raise BuildError(f"{rel}: doesn't start with #!/bin/sh")
    return data


def archive_bytes(entries: list[tuple[str, bytes, int]], mtime: int) -> bytes:
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name, data, mode in entries:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = mode
            info.mtime = mtime
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            tar.addfile(info, io.BytesIO(data))

    out = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=mtime, compresslevel=9) as gz:
        gz.write(tar_buf.getvalue())
    return out.getvalue()


def prepare_payload() -> None:
    try:
        nac_payload.assemble()
    except (OSError, ValueError) as exc:
        raise BuildError(f"Cannot prepare the NAC files: {exc}") from exc


def package_bytes(app: str, version: str, mtime: int) -> bytes:
    entries = [("APP", f"{app}\n".encode(), 0o644), ("VERSION", f"{version}\n".encode(), 0o644)]
    for rel in APPS[app]:
        mode = 0o644 if rel.startswith(("etc/", "share/")) else 0o755
        entries.append((rel, file_data(rel), mode))
    return archive_bytes(entries, mtime)


def build_package(app: str, version: str, out_dir: Path = DIST, mtime: float | None = None) -> Path:
    check_name(app)
    check_version(version)
    prepare_payload()
    data = package_bytes(app, version, int(time.time() if mtime is None else mtime))
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"nac-update-{app}-{version}.tar.gz"
    out.write_bytes(data)
    return out


def build_release(version: str, out_dir: Path = DIST, mtime: float | None = None) -> Path:
    check_version(version)
    prepare_payload()
    stamp = int(time.time() if mtime is None else mtime)
    entries = [("RELEASE", f"{version}\n".encode(), 0o644)]
    entries.extend((f"nac-update-{app}-{version}.tar.gz", package_bytes(app, version, stamp), 0o644)
                   for app in sorted(APPS))
    data = archive_bytes(entries, stamp)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"nac-release-{version}.tar.gz"
    out.write_bytes(data)
    return out


def build_remove(app: str, out_dir: Path = DIST) -> Path:
    if app != "all":
        if not NAME_RE.match(app):
            raise BuildError(f"not an app name: {app!r}")
        if app == "usbupdate":
            raise BuildError("the USB updater can't remove itself")
    what = "every app except the USB updater" if app == "all" else f"the app {app!r}"
    text = (f"Copy this file to a USB stick (FAT32) and plug the stick into the NAC\n"
            f"with the car on: it removes {what}. Settings files are kept.\n"
            f"The result is written to nac-update-result.txt on the stick.\n")
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"nac-remove-{app}.txt"
    out.write_text(text.replace("\n", "\r\n"), encoding="ascii", newline="")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("app", nargs="?", help="the app to package")
    ap.add_argument("version", nargs="?", help="its version, a whole number")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--remove", metavar="APP", help="make the remove file for APP (or 'all')")
    mode.add_argument("--list", action="store_true", help="list the apps and their files")
    mode.add_argument("--release", metavar="VERSION", help="build a release archive containing every app")
    ap.add_argument("--out", type=Path, default=DIST, help="output folder (default dist/)")
    args = ap.parse_args(argv)
    try:
        if args.list:
            for app, files in APPS.items():
                print(f"{app}: {', '.join(files)}")
            return 0
        if args.remove:
            print(build_remove(args.remove, args.out))
            return 0
        if args.release is not None:
            if args.app or args.version:
                ap.error("--release takes a release version without an individual app")
            out = build_release(args.release, args.out)
        else:
            if not args.app or not args.version:
                ap.error("give an app and a version, --release VERSION, --remove APP, or --list")
            out = build_package(args.app, args.version, args.out)
        print(f"{out} ({out.stat().st_size} bytes)")
        return 0
    except BuildError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
