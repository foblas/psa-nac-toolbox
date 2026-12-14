"""Copy the bridge code the CAN table's cross-check needs into can_table/bridge/.

    python tools/update_bridge_src.py [--bridge-repo PATH]

can_table/crosscheck.cpp runs the VAN/CAN bridge's own AEE2010 Parse()
(PSAVanCanBridgeNext, a separate repo) on random frames, to check the table
and its JavaScript decoder against it. This asks the compiler on the build
machine (g++ -MM, with the cross-check's defines) which bridge files
crosscheck.cpp, the handlers of the table's IDs and the handler .cpp files it
links really include, copies exactly those files from the bridge repo's
working tree into can_table/bridge/src/ (LF line endings), and writes
can_table/bridge/SOURCE.txt: the bridge commit, whether the working tree had
changes in those files, and the file list. Rerun this after the bridge's
handlers change, then python can_table/crosscheck.py.

--bridge-repo defaults to [build] bridge_repo in config.toml.
"""

from __future__ import annotations

import argparse
import io
import os
import shutil
import subprocess
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TABLE_DIR = ROOT / "can_table"
DEST = TABLE_DIR / "bridge"
# .cpp files of the bridge that crosscheck.cpp links (header-only otherwise)
EXTRA_SOURCES = ["src/Protocol/AEE2010/Handlers/AAS/MessageHandler_0E1_2010.cpp"]


def closure(bridge: Path, vm) -> list[Path]:
    """Bridge files crosscheck.cpp and EXTRA_SOURCES really include, as the compiler sees
    them with the cross-check's defines (g++ -MM on the build machine), relative to the repo."""
    sys.path.insert(0, str(TABLE_DIR))
    from crosscheck import generated_header
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        def add(path: Path, name: str) -> None:
            data = path.read_bytes().replace(b"\r\n", b"\n")
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for p in sorted(bridge.rglob("*")):
            rel = p.relative_to(bridge)
            if p.is_file() and rel.parts[0] in ("src", "components") and p.suffix in (".h", ".hpp", ".cpp", ".c"):
                add(p, "bridge/" + rel.as_posix())
        add(TABLE_DIR / "crosscheck.cpp", "crosscheck.cpp")
        header = generated_header(bridge / "src").encode()
        info = tarfile.TarInfo("crosscheck_gen.h")
        info.size = len(header)
        tar.addfile(info, io.BytesIO(header))
    d = "nac-build/bridge-deps"
    out = vm.run(f"rm -rf ~/{d} && mkdir -p ~/{d} && tar -xf - -C ~/{d} && cd ~/{d} && "
                 f"g++ -std=gnu++17 -MM -DPLATFORM_NATIVE -Ibridge/src -I. crosscheck.cpp "
                 + " ".join(f"bridge/{s}" for s in EXTRA_SOURCES), input=buf.getvalue()).decode()
    files = set()
    for token in out.replace("\\\n", " ").split():
        if token.startswith("bridge/"):
            files.add(Path(os.path.normpath(token[len("bridge/"):])).as_posix())
    return sorted(Path(f) for f in files)

def git(bridge: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(bridge), *args], capture_output=True, text=True,
                          check=True).stdout.strip()


def main() -> int:
    from nac_manager.config import load_config
    sys.path.insert(0, str(ROOT / "tools"))
    from build_nac import BuildMachine
    cfg = load_config(ROOT / "manager" / "config.toml").build
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--bridge-repo", default=getattr(cfg, "bridge_repo", ""))
    args = ap.parse_args()
    if not args.bridge_repo:
        ap.error("set [build] bridge_repo in config.toml or pass --bridge-repo")
    bridge = Path(args.bridge_repo)
    vm = BuildMachine(cfg.host, cfg.user, cfg.key, cfg.remote_dir)
    files = closure(bridge, vm)
    commit = git(bridge, "rev-parse", "--short", "HEAD")
    changed = git(bridge, "status", "--porcelain", "--", *[f.as_posix() for f in files])

    if (DEST / "src").exists():
        shutil.rmtree(DEST / "src")
    for rel in files:
        out = DEST / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes((bridge / rel).read_bytes().replace(b"\r\n", b"\n"))
    lines = [
        "Copied from the PSA VAN/CAN bridge repo (PSAVanCanBridgeNext) by",
        "tools/update_bridge_src.py, for can_table/crosscheck.cpp. Don't edit",
        "these files here: change them in the bridge repo and copy them again.",
        "",
        f"bridge commit: {commit}" + (" (with uncommitted changes in these files)" if changed else ""),
        f"copied: {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}",
        "",
        "files:",
        *[f"  {f.as_posix()}" for f in files],
    ]
    if changed:
        lines += ["", "uncommitted in the bridge repo at the time:", *[f"  {line}" for line in changed.splitlines()]]
    (DEST / "SOURCE.txt").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(files)} files from bridge {commit}{' (dirty)' if changed else ''} -> {DEST.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "manager" / "src"))
    sys.exit(main())
