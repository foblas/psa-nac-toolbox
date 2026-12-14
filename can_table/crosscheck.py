"""Cross-check the table-driven JavaScript decoder against the bridge's C++ Parse().

    python can_table/crosscheck.py [--frames N] [--update-members]

Builds crosscheck.cpp on the build machine ([build] in config.toml) with the
bridge's code in can_table/bridge/src (copy it again with
tools/update_bridge_src.py after the bridge changes) and runs it: random frames
through the bridge's Parse(). The same frames go through decoder.js (node
crosscheck.mjs), and no carstate.json field may differ. The struct member
layout the C++ side reports must match the table's "members";
--update-members writes it into aee2010.json instead of failing.
"""

from __future__ import annotations

import argparse
import io
import json
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
BRIDGE_SRC = HERE / "bridge" / "src"
TABLE = HERE / "aee2010.json"

sys.path.insert(0, str(ROOT / "manager" / "src"))
sys.path.insert(0, str(ROOT / "tools"))


def source_tar() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        def add(name: str, data: bytes) -> None:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))

        for p in sorted(BRIDGE_SRC.rglob("*")):
            if p.is_file():
                add("src/" + p.relative_to(BRIDGE_SRC).as_posix(), p.read_bytes().replace(b"\r\n", b"\n"))
        add("crosscheck.cpp", (HERE / "crosscheck.cpp").read_bytes().replace(b"\r\n", b"\n"))
        add("crosscheck_gen.h", generated_header().encode())
    return buf.getvalue()


def generated_header(bridge_src: Path = BRIDGE_SRC) -> str:
    """The table's IDs, their handlers and the struct members it names, for crosscheck.cpp
    (bridge_src: the bridge's src folder, the copy here or the bridge repo's own)."""
    table = json.loads(TABLE.read_text(encoding="utf-8"))
    handlers = bridge_src / "Protocol" / "AEE2010" / "Handlers"
    ids = sorted(int(k, 16) for k in table["messages"])
    lines = []
    for i in ids:
        path = next(handlers.rglob(f"MessageHandler_{i:03X}_2010.hpp"))
        lines.append(f'#include "{path.relative_to(bridge_src).as_posix()}"')
    lines.append("#define CROSSCHECK_HANDLERS " + ", ".join(f"MessageHandler_{i:03X}_2010" for i in ids))
    lines.append("#define CROSSCHECK_IDS " + ", ".join(f"0x{i:03X}" for i in ids))
    members = [k.split(".", 1) for k in table["members"]]
    lines.append("#define CROSSCHECK_MEMBERS " + " ".join(f"MEMBER({f}, {m});" for f, m in members))
    return "\n".join(lines) + "\n"


def run_cpp(vm, frames: int) -> dict:
    d = "can_table_check"
    vm.run(f"rm -rf ~/{d} && mkdir -p ~/{d} && tar -xf - -C ~/{d}", input=source_tar())
    vm.run(f"cd ~/{d} && g++ -O1 -std=gnu++17 -w -DPLATFORM_NATIVE -Isrc crosscheck.cpp "
           f"src/Protocol/AEE2010/Handlers/AAS/MessageHandler_0E1_2010.cpp -o crosscheck 2>&1")
    return json.loads(vm.run(f"~/{d}/crosscheck {frames}"))


def check_members(found: dict, update: bool) -> bool:
    table = json.loads(TABLE.read_text(encoding="utf-8"))
    if table["members"] == found:
        return True
    if not update:
        for k, v in found.items():
            if table["members"].get(k) != v:
                print(f"members: {k} is {v} in the bridge, {table['members'].get(k)} in the table")
        return False
    # rewrite only the members block, keeping the rest of the file as it is
    text = TABLE.read_text(encoding="utf-8")
    width = max(len(k) for k in found) + 3
    lines = [f'    {json.dumps(k) + ":":<{width}} {{ "field": {json.dumps(v["field"])}, "bit": {v["bit"]}, "width": {v["width"]} }}'
             for k, v in found.items()]
    block = '"members": {\n' + ",\n".join(lines) + "\n  }"
    text, n = re.subn(r'"members": \{.*?\n  \}', lambda _: block, text, count=1, flags=re.S)
    if n != 1:
        raise SystemExit("aee2010.json: no members block")
    TABLE.write_text(text, encoding="utf-8", newline="\n")
    print("members: written to aee2010.json")
    return True


def main() -> int:
    from build_nac import BuildMachine
    from nac_manager.config import load_config
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--frames", type=int, default=20000)
    ap.add_argument("--update-members", action="store_true")
    args = ap.parse_args()
    cfg = load_config(ROOT / "manager" / "config.toml").build
    vm = BuildMachine(cfg.host, cfg.user, cfg.key, cfg.remote_dir)

    result = run_cpp(vm, args.frames)
    ok = check_members(result["members"], args.update_members)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(result, f)
    ok = subprocess.run(["node", str(HERE / "crosscheck.mjs"), f.name]).returncode == 0 and ok
    Path(f.name).unlink()
    print("cross-check:", "OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
