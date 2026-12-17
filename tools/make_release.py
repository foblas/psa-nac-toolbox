#!/usr/bin/env python3
"""Make all the files of a release for GitHub, and a draft of its text.

    python tools/make_release.py 22

Writes dist/release-22/:

    nac-manager-22.zip      the manager for Windows, with the NAC's files beside it
    nac-release-22.tar.gz   the apps, for a USB stick or the manager
    SHA256SUMS.txt
    NOTES.md                the text: who has to update, and what changed

Both parts are always in it, under one number. The text says which one changed
since the release before, the highest tag v<number> below this one.

Stops when something isn't committed, when the NAC programs don't match their
source (tools/build_nac.py), or when the number isn't higher than the last one.
It publishes nothing. Pushing the tag v22 lets GitHub make the same files as a
draft release (.github/workflows/release.yml). See docs/development/RELEASES.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
REPO = "https://github.com/morcibacsi/psa-nac-toolbox"

sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "nac")]
import build_exe  # noqa: E402
import build_nac  # noqa: E402
import make_usb_update  # noqa: E402
import nac_payload  # noqa: E402

# what the manager is made from, besides its own copy of the apps
MANAGER_FILES = ("manager/src/", "manager/exe_main.py", "manager/pyproject.toml", "manager/config.example.toml",
                 "nac/system/", "nac/prebuilt/nac-liveview", "nac/prebuilt/nac-vucspy", "nac/prebuilt/nac-clustertest")


class ReleaseError(Exception):
    pass


def git(*args: str) -> str:
    done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if done.returncode != 0:
        raise ReleaseError(f"git {args[0]}: {done.stderr.strip()}")
    return done.stdout.strip()


def releases(tags: str) -> list[int]:
    """The numbers of the tags v<number>"""
    return sorted(int(t[1:]) for t in tags.split() if re.fullmatch(r"v[1-9]\d*", t))


def app_files() -> set[str]:
    """The files in the repo that the apps' package is made from"""
    prefix = nac_payload.CUSTOM + "/"
    installed = {prefix + rel for files in nac_payload.APPS.values() for rel in files}
    return {p.relative_to(ROOT).as_posix() for rel, p in nac_payload.sources().items() if rel in installed}


def what_changed(files: list[str], apps: set[str]) -> tuple[bool, bool]:
    """(the apps, the manager), from the files that changed. The manager's own copy of the
    apps doesn't count: with a newer nac-release file it installs the newer apps."""
    return any(f in apps or re.fullmatch(r"nac/apps/[^/]+/app\.toml", f) for f in files), \
        any(f.startswith(MANAGER_FILES) for f in files)


def notes(number: int, previous: int | None, apps: bool, manager: bool, commits: list[str]) -> str:
    package, program = f"`nac-release-{number}.tar.gz`", f"`nac-manager-{number}.zip`"
    if previous is None:
        who = "This is the first release here."
    elif apps and manager:
        who = "**Update both** the manager and the apps on your NAC."
    elif apps:
        who = f"**Manager: no changes.** If you already have it, you only need {package}."
    elif manager:
        who = f"**Apps: no changes.** You don't need to update your NAC, only the manager: {program}."
    else:
        who = "**Nothing changed** in the manager or the apps."
    lines = [who, "", "## Which file", "", "| File | For |", "|---|---|",
             f"| {program} | Setting up a NAC, or managing it from a Windows PC. Unpack the whole zip and start "
             "`nac-manager.exe`. The apps are in it too. Windows may warn about an unknown publisher, because "
             "the program isn't signed. |",
             f"| {package} | Updating the apps on a NAC that already has the USB updater: copy it to a FAT32 USB "
             "stick as it is, or choose it in the manager under **Tasks → Apps & updates → Update NAC apps** |",
             "| `SHA256SUMS.txt` | Checking the downloads |", "",
             "## Before you install", "",
             "- You do this at your own risk. Make a firmware backup first.",
             f"- Not every app works on every firmware: [see the table]({REPO}/blob/v{number}/README.md"
             "#which-firmware-they-work-on).",
             "- The SSH server it can set up has no password. Use it only on a network you trust."]
    if previous is not None:
        lines += ["", f"## Changes since release {previous}", "",
                  *(f"- {c}" for c in commits if not c.startswith("Rebuild NAC programs")), "",
                  f"[All changes]({REPO}/compare/v{previous}...v{number})"]
    return "\n".join(lines) + "\n"


def check(number: int, allow_dirty: bool) -> int | None:
    """The release before, None for the first; stops when this one can't be made"""
    if not allow_dirty and git("status", "--porcelain", "--untracked-files=no"):
        raise ReleaseError("there are changes that aren't committed")
    manifest = json.loads(build_nac.MANIFEST.read_text(encoding="utf-8"))
    if manifest["source_sha256"] != build_nac.source_hash():
        raise ReleaseError("the NAC programs aren't built from this source: run tools/build_nac.py and commit them")
    known = releases(git("tag", "--list", "v*"))
    if number in known and git("rev-list", "-1", f"v{number}") != git("rev-parse", "HEAD"):
        raise ReleaseError(f"v{number} already exists, for another commit")
    if any(n > number for n in known):
        raise ReleaseError(f"release {max(known)} already exists: the NAC refuses older ones")
    return max((n for n in known if n < number), default=None)


def make(number: int, allow_dirty: bool = False) -> Path:
    previous = check(number, allow_dirty)
    out = DIST / f"release-{number}"
    if out.exists():
        shutil.rmtree(out)
    work = out / "work"
    work.mkdir(parents=True)
    files = [make_usb_update.build_release(str(number), work), build_exe.build(str(number), work)]
    files = [Path(shutil.move(f, out)) for f in files]
    shutil.rmtree(work)
    (out / "SHA256SUMS.txt").write_text(
        "".join(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n" for f in files), encoding="utf-8",
        newline="\n")
    apps = manager = True
    commits: list[str] = []
    if previous is not None:
        apps, manager = what_changed(git("diff", "--name-only", f"v{previous}", "HEAD").splitlines(), app_files())
        commits = git("log", "--no-merges", "--reverse", "--format=%s", f"v{previous}..HEAD").splitlines()
    text = notes(number, previous, apps, manager, commits)
    (out / "NOTES.md").write_text(text, encoding="utf-8", newline="\n")
    print(f"\nRelease {number} is in {out}\n{text.splitlines()[0]}")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("number", type=int, help="the release number")
    ap.add_argument("--allow-dirty", action="store_true", help="for trying: also with changes that aren't committed")
    args = ap.parse_args(argv)
    if args.number < 1:
        ap.error("the release number starts at 1")
    try:
        make(args.number, args.allow_dirty)
    except (ReleaseError, make_usb_update.BuildError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
