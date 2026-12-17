"""Locate the NAC's files: beside nac-manager.exe, in the installed package, or in a checkout."""
import json
import sys
from functools import cache
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
if getattr(sys, "frozen", False):  # nac-manager.exe (tools/build_exe.py)
    _payload = Path(sys.executable).resolve().parent / "payload"
    _catalog = _payload / "apps.json"
    if not _catalog.is_file():
        raise FileNotFoundError(f"The folder {_payload} with the NAC's files isn't there or isn't complete. "
                                "Keep it next to nac-manager.exe: unpack the whole zip.")
else:
    _payload = PACKAGE / "payload"
    _catalog = PACKAGE / "apps.json"
if _catalog.is_file():
    CATALOG = json.loads(_catalog.read_text(encoding="utf-8"))
else:
    from nac_payload import CATALOG


def home(up: int = 0) -> Path:
    """Where files for the user go by default: the manager/ folder of a checkout (or *up*
    folders above it). The .exe and a wheel use the folder they were started from: a wheel's
    own files are inside Python's folders, where nobody finds a backup again."""
    return Path.cwd() if _catalog.is_file() else PACKAGE.parents[1 + up]


@cache
def payload_root() -> Path:
    if _catalog.is_file():
        return _payload
    from nac_payload import assemble
    return assemble()
