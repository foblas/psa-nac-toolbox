"""Build the manager as a Windows program that needs no Python.

    python tools/build_exe.py [RELEASE]

Writes dist/nac-manager-<RELEASE>/ and the same as a .zip to hand out; without a
release number the version is the one in nac_manager/__init__.py. A whole release
is made by tools/make_release.py, which uses this.

    nac-manager.exe       the program, with Python in it
    payload/              the files for the NAC, as they are installed there
    config.example.toml   copy it to config.toml to change the settings
    LICENSE
    THIRD_PARTY.txt       the licenses of Dropbear, and of Python and the packages in the .exe

The .exe has none of the NAC's files in it; it reads them from payload/ beside it
(manager/src/nac_manager/bundle.py). The programs in there are the ones
tools/build_nac.py built, checked against nac/manifest.json.

PyInstaller takes everything it finds, so it runs in an environment of its own
(manager/build/exe-env, made on the first run; needs the internet then) with only
the manager's packages in it. Delete that folder to get newer versions of them.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANAGER = ROOT / "manager"
DIST = ROOT / "dist"
WORK = MANAGER / "build" / "exe"
ENV = MANAGER / "build" / "exe-env"
NAME = "nac-manager"
DROPBEAR_LICENSE = ROOT / "nac" / "system" / "ssh" / "LICENSE.dropbear"

sys.path.insert(0, str(ROOT / "nac"))
import nac_payload  # noqa: E402


def version() -> str:
    text = (MANAGER / "src" / "nac_manager" / "__init__.py").read_text(encoding="utf-8")
    return re.search(r'__version__ = "([\d.]+)"', text)[1]  # type: ignore[index]


def write_payload(dest: Path) -> int:
    """The files for the NAC and the list of apps; returns how many files"""
    programs = {p["installed_as"].lstrip("/"): p["sha256"]
                for p in json.loads((ROOT / "nac" / "manifest.json").read_text(encoding="utf-8"))["programs"].values()}
    files = nac_payload.sources()
    for rel, source in files.items():
        data = source.read_bytes()
        if rel in programs and hashlib.sha256(data).hexdigest() != programs[rel]:
            raise SystemExit(f"{source}: not the program in nac/manifest.json, run tools/build_nac.py")
        if rel.endswith((".sh", ".conf", ".service")) and b"\r" in data:
            raise SystemExit(f"{source}: has Windows line endings")
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (dest / "apps.json").write_text(json.dumps(nac_payload.CATALOG, indent=2) + "\n", encoding="utf-8")
    return len(files)


def build_python() -> str:
    python = ENV / "Scripts" / "python.exe"
    if not (ENV / "ready").is_file():
        print(f"making {ENV}")
        needs = tomllib.loads((MANAGER / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
        for command in ([sys.executable, "-m", "venv", "--clear", str(ENV)],
                        [str(python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                         "pyinstaller", *needs]):
            if subprocess.run(command).returncode != 0:
                raise SystemExit("can't make the build environment")
        (ENV / "ready").touch()
    return str(python)


def licenses() -> str:
    """The license texts of the SSH server in payload/ and of what is in the .exe,
    the latter from the build environment"""
    not_in_it = ("pip", "setuptools", "pefile", "altgraph", "pywin32_ctypes", "pyinstaller_hooks_contrib")
    texts = [("Dropbear, the SSH server (payload/tmp/ssh/dropbearmulti)", DROPBEAR_LICENSE),
             ("Python", Path(sys.base_prefix) / "LICENSE.txt")]
    for info in sorted((ENV / "Lib" / "site-packages").glob("*.dist-info"), key=lambda p: p.name.lower()):
        name = info.name.split("-")[0]
        if name.lower() not in not_in_it:
            found = [p for p in sorted(info.rglob("*"))
                     if p.is_file() and re.match(r"licen[sc]e|copying", p.name, re.I)]
            texts += [(name, p) for p in found or [info / "METADATA"]]
    return "\n".join(f"{'=' * 70}\n{name}\n{'=' * 70}\n{p.read_text(encoding='utf-8', errors='replace')}"
                     for name, p in texts)


def build_program(out: Path, release: str) -> None:
    python = build_python()
    generated = WORK / "generated"
    generated.mkdir(parents=True, exist_ok=True)
    (generated / "_nac_release.py").write_text(f"RELEASE = {release!r}\n", encoding="utf-8")
    command = [python, "-m", "PyInstaller", "--noconfirm", "--onefile", "--console",
               "--name", NAME, "--distpath", str(out), "--workpath", str(WORK), "--specpath", str(WORK),
               "--log-level", "WARN", "--noupx",
               "--paths", str(MANAGER / "src"),  # this source, not an installed copy
               "--paths", str(generated), "--hidden-import", "_nac_release",
               "--collect-submodules", "nac_manager",
               "--collect-all", "textual", "--collect-submodules", "rich",  # both load parts by name
               "--exclude-module", "nac_payload", "--exclude-module", "tkinter",
               str(MANAGER / "exe_main.py")]
    # only Windows' own folders: PyInstaller takes DLLs from any program on the PATH
    windows = os.environ["SystemRoot"]
    env = os.environ | {"PATH": rf"{windows}\System32;{windows}"}
    if subprocess.run(command, cwd=ROOT, env=env).returncode != 0:
        raise SystemExit("PyInstaller failed")


def build(release: str = "", dist: Path = DIST) -> Path:
    """Returns the .zip"""
    out = dist / f"{NAME}-{release or version()}"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    build_program(out, release)
    count = write_payload(out / "payload")
    shutil.copy2(MANAGER / "config.example.toml", out)
    shutil.copy2(ROOT / "LICENSE", out)
    (out / "THIRD_PARTY.txt").write_text(licenses(), encoding="utf-8")
    package = out.with_name(out.name + ".zip")
    with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(out.rglob("*")):
            if p.is_file():
                z.write(p, p.relative_to(dist))
    exe = out / f"{NAME}.exe"
    print(f"{exe} ({exe.stat().st_size / 1e6:.1f} MB), {count} files for the NAC in payload/")
    print(f"{package} ({package.stat().st_size / 1e6:.1f} MB)")
    return package


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("release", nargs="?", default="", help="the release number")
    build(ap.parse_args(argv).release)
    return 0


if __name__ == "__main__":
    sys.exit(main())
