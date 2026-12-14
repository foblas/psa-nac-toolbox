"""Assemble the NAC filesystem from app manifests, system files and prebuilt outputs.

Run with Python 3.11+ from a checkout. No manager, Node or cross-compiler needed.
"""
from __future__ import annotations

import re
import tomllib
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile

NAC = Path(__file__).resolve().parent
PAYLOAD = NAC.parent / "payload"
CUSTOM = "Data/mnt-wt/custom"
PAGE = "share/appserver/nac-page.js"
# On-demand tools, never installed as USB apps.
TOOLS = ("nac-liveview", "nac-vucspy", "nac-clustertest")
SYSTEM = {
    "startup": (f"{CUSTOM}/start.sh", "etc/systemd/system/nac-custom.service"),
    "ssh": (f"{CUSTOM}/start.d/50-ssh.sh", "tmp/ssh/dropbearmulti", "tmp/ssh/session.sh"),
}


def read_apps(folder: Path) -> dict[str, dict]:
    apps = {}
    owners = {}
    for manifest in sorted(folder.glob("*/app.toml")):
        app = manifest.parent.name
        data = tomllib.loads(manifest.read_text(encoding="utf-8"))
        if (not re.fullmatch(r"[a-z0-9][a-z0-9-]*", app) or not data.get("name")
                or not isinstance(data.get("order"), int) or not data.get("files")):
            raise ValueError(f"{manifest}: expected app ID, name, order and files")
        for rel in data["files"]:
            path = PurePosixPath(rel)
            if (not rel.startswith(("bin/", "start.d/", "etc/", "share/"))
                    or path.as_posix() != rel or ".." in path.parts
                    or not re.fullmatch(r"[a-zA-Z0-9_./-]+", rel)):
                raise ValueError(f"{manifest}: invalid install path {rel!r}")
            if rel in owners:
                raise ValueError(f"{rel}: owned by both {owners[rel]} and {app}")
            owners[rel] = app
        apps[app] = data
    if not apps:
        raise ValueError(f"No app manifests under {folder}")
    for app, data in apps.items():
        for dep in data.get("requires", []):
            if dep not in apps or dep == app:
                raise ValueError(f"{app}: invalid dependency {dep}")
    return dict(sorted(apps.items(), key=lambda item: item[1]["order"]))


def is_program(rel: str) -> bool:
    return rel.startswith("bin/") and not rel.endswith(".sh")


CATALOG = read_apps(NAC / "apps")
APPS = {app: data["files"] for app, data in CATALOG.items()}
PROGRAMS = [rel[4:] for files in APPS.values() for rel in files if is_program(rel)] + list(TOOLS)


def sources() -> dict[str, Path]:
    """Map each absolute installation path (without the leading slash) to one input."""
    result = {}

    def add(dest: str, src: Path) -> None:
        if dest in result:
            raise ValueError(f"Duplicate destination {dest}: {result[dest]} and {src}")
        result[dest] = src

    for name in PROGRAMS:
        add(f"{CUSTOM}/bin/{name}", NAC / "prebuilt" / name)
    for app, files in APPS.items():
        for rel in files:
            if is_program(rel):
                continue
            source = NAC / "webapp/dist/nac-page.js" if rel == PAGE else NAC / "apps" / app / rel
            add(f"{CUSTOM}/{rel}", source)
    for group, files in SYSTEM.items():
        for rel in files:
            add(rel, NAC / "system" / group / rel)
    return result


def assemble(dest: Path = PAYLOAD) -> Path:
    """Refresh changed files atomically, including on concurrent editable starts."""
    inputs = sources()
    extra = [p for p in dest.rglob("*") if p.is_file() and p.suffix != ".tmp"
             and p.relative_to(dest).as_posix() not in inputs]
    if extra:
        raise ValueError(f"Unexpected file in generated payload: {extra[0]}. Move it out and retry.")
    for rel, src in inputs.items():
        target = dest / rel
        data = src.read_bytes()
        if target.is_file() and target.read_bytes() == data:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=target.parent, delete=False, suffix=".tmp") as tmp:
            tmp.write(data)
        try:
            Path(tmp.name).replace(target)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    return dest


if __name__ == "__main__":
    print(assemble())
