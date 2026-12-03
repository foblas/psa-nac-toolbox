"""The NAC settings page as built by webapp-nac (npm run build): is the copy in
nac_files the page built from the current sources?

    webapp-nac/dist/nac-page.js     the build output
    webapp-nac/dist/nac-page.json   its size, ID and the hash of the sources it came from
    src/nac_manager/nac_files/Data/mnt-wt/custom/share/appserver/nac-page.js
                                    the copy the manager installs and the packages hold

source_hash() is check-page.cjs's: SHA-256 over each source's path and contents (CRLF
read as LF), in the same order.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]  # nac-uart-manager/
WEBAPP = ROOT / "webapp-nac"
DIST_PAGE = WEBAPP / "dist" / "nac-page.js"
DIST_INFO = WEBAPP / "dist" / "nac-page.json"
REL = "share/appserver/nac-page.js"  # under /Data/mnt-wt/custom
INSTALLED = ROOT / "src" / "nac_manager" / "nac_files" / "Data" / "mnt-wt" / "custom" / REL
LIMIT = 128 * 1024


def source_files(webapp: Path = WEBAPP) -> list[str]:
    out = ["package.json", "package-lock.json", "webpack.config.js", "check-page.cjs"]

    def walk(rel: str) -> None:
        for name in sorted(p.name for p in (webapp / rel).iterdir()):
            sub = f"{rel}/{name}"
            if (webapp / sub).is_dir():
                walk(sub)
            else:
                out.append(sub)
    walk("src")
    return out


def source_hash(webapp: Path = WEBAPP) -> str:
    h = hashlib.sha256()
    for rel in source_files(webapp):
        h.update(rel.encode() + b"\0")
        h.update((webapp / rel).read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return h.hexdigest()


def page_id(data: bytes) -> str:
    """The page's ID, as nac-appserver's nacpage.json gives it."""
    return hashlib.sha256(data).hexdigest()[:32]


def problems() -> list[str]:
    """What is wrong with the page in nac_files; [] when it is the current build."""
    rebuild = "run npm run build in webapp-nac"
    if not DIST_PAGE.is_file() or not DIST_INFO.is_file():
        return [f"webapp-nac/dist has no built page: {rebuild}"]
    page = DIST_PAGE.read_bytes()
    info = json.loads(DIST_INFO.read_text(encoding="utf-8"))
    out = []
    if info.get("size") != len(page) or info.get("id") != page_id(page):
        out.append(f"webapp-nac/dist/nac-page.json doesn't describe nac-page.js: {rebuild}")
    if info.get("source_sha256") != source_hash(WEBAPP):
        out.append(f"the page in webapp-nac/dist is older than its sources: {rebuild}")
    if len(page) > LIMIT:
        out.append(f"the page is {len(page)} bytes, over {LIMIT}")
    if not INSTALLED.is_file() or INSTALLED.read_bytes() != page:
        out.append(f"nac_files/.../{REL} isn't the page in webapp-nac/dist: {rebuild}")
    return out
