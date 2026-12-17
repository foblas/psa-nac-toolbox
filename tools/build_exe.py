"""Build the manager as a Windows program that needs no Python.

    python tools/build_exe.py

Writes dist/nac-manager-<version>/ and the same as a .zip to hand out:

    nac-manager.exe       the program, with Python in it
    payload/              the files for the NAC, as they are installed there
    config.example.toml   copy it to config.toml to change the settings
    LICENSE

The .exe has none of the NAC's files in it; it reads them from payload/ beside it
(manager/src/nac_manager/bundle.py). The programs in there are the ones
tools/build_nac.py built, checked against nac/manifest.json.

PyInstaller takes everything it finds, so it runs in an environment of its own
(manager/build/exe-env, made on the first run; needs the internet then) with only
the manager's packages in it. Delete that folder to get newer versions of them.
"""

from __future__ import annotations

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


def build_program(out: Path) -> None:
    command = [build_python(), "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--console",
               "--name", NAME, "--distpath", str(out), "--workpath", str(WORK), "--specpath", str(WORK),
               "--log-level", "WARN", "--noupx",
               "--paths", str(MANAGER / "src"),  # this source, not an installed copy
               "--collect-submodules", "nac_manager",
               "--collect-all", "textual", "--collect-submodules", "rich",  # both load parts by name
               "--exclude-module", "nac_payload", "--exclude-module", "tkinter",
               str(MANAGER / "exe_main.py")]
    # only Windows' own folders: PyInstaller takes DLLs from any program on the PATH
    windows = os.environ["SystemRoot"]
    env = os.environ | {"PATH": rf"{windows}\System32;{windows}"}
    if subprocess.run(command, cwd=ROOT, env=env).returncode != 0:
        raise SystemExit("PyInstaller failed")


def main() -> int:
    out = DIST / f"{NAME}-{version()}"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    build_program(out)
    count = write_payload(out / "payload")
    shutil.copy2(MANAGER / "config.example.toml", out)
    shutil.copy2(ROOT / "LICENSE", out)
    package = out.with_name(out.name + ".zip")
    with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(out.rglob("*")):
            if p.is_file():
                z.write(p, p.relative_to(DIST))
    exe = out / f"{NAME}.exe"
    print(f"{exe} ({exe.stat().st_size / 1e6:.1f} MB), {count} files for the NAC in payload/")
    print(f"{package} ({package.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
