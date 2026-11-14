"""Safe shell quoting and argument validation."""

from __future__ import annotations

import re

_SAFE_RE = re.compile(r"^[a-zA-Z0-9_./:@=-]+$")


def shell_quote(s: str) -> str:
    if not s:
        return "''"
    if _SAFE_RE.match(s):
        return s
    return "'" + s.replace("'", "'\"'\"'") + "'"


def validate_port(port: int) -> int:
    if not (1 <= port <= 65535):
        raise ValueError(f"Invalid port: {port}")
    return port


def validate_ip(ip: str) -> str:
    parts = ip.split(".")
    if len(parts) != 4:
        raise ValueError(f"Invalid IPv4: {ip}")
    for p in parts:
        if not p.isdigit() or not (0 <= int(p) <= 255):
            raise ValueError(f"Invalid IPv4: {ip}")
    return ip


def validate_path(path: str) -> str:
    if not path or "\x00" in path:
        raise ValueError(f"Invalid path: {path!r}")
    dangerous = [";", "`", "$", "(", ")", "{", "}", "|", "&", ">", "<", "!", "\n", "\r"]
    for ch in dangerous:
        if ch in path:
            raise ValueError(f"Path contains dangerous character {ch!r}: {path!r}")
    return path


def normalize_lf(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")
