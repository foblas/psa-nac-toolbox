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


def get_last_relay() -> str:
    """Address of the last WebSocket relay connected to from the Dashboard."""
    return _load().get("last_relay", "")


def set_last_relay(url: str) -> None:
    data = _load()
    data["last_relay"] = url
    _save(data)


def get_last_tcp_shell() -> str:
    """Address (host:port) of the last TCP shell connected to from the Dashboard."""
    return _load().get("last_tcp_shell", "")


def set_last_tcp_shell(address: str) -> None:
    data = _load()
    data["last_tcp_shell"] = address
    _save(data)


def get_use_ssh(default: bool) -> bool:
    """The Dashboard's "Commands over SSH" checkbox (*default*: never changed)."""
    value = _load().get("use_ssh")
    return value if isinstance(value, bool) else default


def set_use_ssh(on: bool) -> None:
    data = _load()
    data["use_ssh"] = on
    _save(data)


def get_last_ssh() -> tuple[str, int | None]:
    """(host, port) of the last SSH connection from the Dashboard."""
    data = _load()
    port = data.get("last_ssh_port")
    return data.get("last_ssh_host", ""), int(port) if isinstance(port, int) else None


def set_last_ssh(host: str, port: int) -> None:
    data = _load()
    data["last_ssh_host"] = host
    data["last_ssh_port"] = int(port)
    _save(data)
