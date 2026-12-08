"""Build nac_src/ (the programs that run on the NAC) on the Linux build machine.

    python tools/build_nac.py [--host IP] [--user NAME] [--key PATH] [--no-test]

Sends nac_src/ to the build machine over SSH, runs the unit tests and the
cross-build there, copies the programs to install into
src/nac_manager/nac_files/Data/mnt-wt/custom/bin/, and writes
nac_src/manifest.json. See nac_src/BUILD.md.

Settings come from the [build] section of config.toml; arguments override them.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import subprocess
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]  # nac-uart-manager/
SRC = ROOT / "nac_src"
BIN_DIR = ROOT / "src" / "nac_manager" / "nac_files" / "Data" / "mnt-wt" / "custom" / "bin"
MANIFEST = SRC / "manifest.json"

# Built programs that get installed on the NAC (nac-hello is only a toolchain check,
# nac-dbusmon a research tool copied by hand)
INSTALL = {"nac-topswipe": "/Data/mnt-wt/custom/bin/nac-topswipe",
           "nac-vucspy": "/Data/mnt-wt/custom/bin/nac-vucspy",
           "nac-liveview": "/Data/mnt-wt/custom/bin/nac-liveview",
           "nac-appserver": "/Data/mnt-wt/custom/bin/nac-appserver",
           "nac-urlpsa": "/Data/mnt-wt/custom/bin/nac-urlpsa",
           "libnac-aanav.so": "/Data/mnt-wt/custom/bin/libnac-aanav.so",
           "nac-aanavmon": "/Data/mnt-wt/custom/bin/nac-aanavmon",
           "libnac-aawifi.so": "/Data/mnt-wt/custom/bin/libnac-aawifi.so",
           "nac-aawifi": "/Data/mnt-wt/custom/bin/nac-aawifi",
           "nac-clustertest": "/Data/mnt-wt/custom/bin/nac-clustertest",
           "libnac-aafs.so": "/Data/mnt-wt/custom/bin/libnac-aafs.so"}

sys.path.insert(0, str(ROOT / "src"))


def source_files() -> list[Path]:
    """The files the build uses: C sources, headers, the Makefile and the tests
    it runs (not the docs, the outputs or the manifest)."""
    return sorted(p for p in SRC.rglob("*")
                  if p.is_file() and "out" not in p.relative_to(SRC).parts
                  and (p.suffix in (".c", ".h", ".py") or p.name == "Makefile"))


def source_hash() -> str:
    """SHA-256 over the sources' paths and contents (line endings normalized),
    so a source change without a rebuild can be detected."""
    h = hashlib.sha256()
    for p in source_files():
        h.update(p.relative_to(SRC).as_posix().encode() + b"\0")
        h.update(p.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return h.hexdigest()


def git_version() -> str:
    try:
        return subprocess.run(["git", "describe", "--always", "--dirty"], cwd=ROOT, capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def source_tar() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for p in source_files():
            data = p.read_bytes().replace(b"\r\n", b"\n")
            info = tarfile.TarInfo(p.relative_to(SRC).as_posix())
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class BuildMachine:
    def __init__(self, host: str, user: str, key: str, remote_dir: str) -> None:
        from nac_manager.nac_ssh import NacSsh
        self.ssh_exe = NacSsh.find_ssh()
        self.target = f"{user}@{host}"
        self.key = str(Path(key).expanduser())
        self.remote_dir = remote_dir

    def run(self, command: str, input: bytes | None = None, check: bool = True) -> bytes:
        argv = [self.ssh_exe, "-i", self.key, "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                "-o", "ConnectTimeout=10", self.target, command]
        p = subprocess.run(argv, input=input or b"", capture_output=True)
        if check and p.returncode != 0:
            sys.stderr.write(p.stdout.decode(errors="replace") + p.stderr.decode(errors="replace"))
            raise SystemExit(f"build machine: command failed ({p.returncode}): {command[:80]}")
        return p.stdout


def main(argv: list[str] | None = None) -> int:
    from nac_manager.config import load_config
    cfg = load_config(ROOT / "config.toml").build
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default=cfg.host)
    ap.add_argument("--user", default=cfg.user)
    ap.add_argument("--key", default=cfg.key)
    ap.add_argument("--remote-dir", default=cfg.remote_dir)
    ap.add_argument("--no-test", action="store_true", help="skip the unit tests")
    args = ap.parse_args(argv)
    if not args.host or not args.user:
        ap.error("set [build] host and user in config.toml, or pass --host and --user")

    vm = BuildMachine(args.host, args.user, args.key, args.remote_dir)
    version = git_version()
    d = args.remote_dir
    print(f"build machine {vm.target}, sources -> ~/{d}, version {version}")

    vm.run(f"rm -rf ~/{d} && mkdir -p ~/{d} && tar -xf - -C ~/{d}", input=source_tar())
    if not args.no_test:
        print(vm.run(f"cd ~/{d} && make test 2>&1").decode(errors="replace").strip().splitlines()[-1])
    vm.run(f"cd ~/{d} && make VERSION={version} all 2>&1")
    compiler = vm.run("arm-linux-gnueabihf-gcc --version | head -n 1").decode().strip()

    programs = {}
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    for name, installed_as in INSTALL.items():
        data = vm.run(f"cat ~/{d}/out/{name}")
        remote_sha = vm.run(f"sha256sum ~/{d}/out/{name}").decode().split()[0]
        sha = hashlib.sha256(data).hexdigest()
        if sha != remote_sha:
            raise SystemExit(f"{name}: copy didn't arrive intact")
        (BIN_DIR / name).write_bytes(data)
        programs[name] = {"sha256": sha, "size": len(data), "installed_as": installed_as}
        print(f"  {name}: {len(data)} bytes, sha256 {sha[:16]}...")

    manifest = {
        "source_sha256": source_hash(),
        "version": version,
        "compiler": compiler,
        "built": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "programs": programs,
    }
    MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {MANIFEST.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
