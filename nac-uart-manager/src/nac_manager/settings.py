"""Persistent user settings (last port, window state, etc.)."""

from __future__ import annotations

import json
from pathlib import Path

_SETTINGS_FILE = Path.home() / ".nac-manager" / "settings.json"


def _load() -> dict:
    if _SETTINGS_FILE.exists():
        try:
            return json.loads(_SETTINGS_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def _save(data: dict) -> None:
    _SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    _SETTINGS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def get_last_port() -> str:
    return _load().get("last_port", "")


def set_last_port(port: str) -> None:
    data = _load()
    data["last_port"] = port
    _save(data)
