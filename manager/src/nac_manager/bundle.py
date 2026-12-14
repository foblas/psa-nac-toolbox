"""Locate the manager's packaged files or the shared development payload."""
import json
from functools import cache
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
_catalog = PACKAGE / "apps.json"
if _catalog.is_file():
    CATALOG = json.loads(_catalog.read_text(encoding="utf-8"))
else:
    from nac_payload import CATALOG


@cache
def payload_root() -> Path:
    if _catalog.is_file():
        return PACKAGE / "payload"
    from nac_payload import assemble
    return assemble()
