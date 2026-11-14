"""Checksum computation on both sides of a transfer."""

from __future__ import annotations

import hashlib
from pathlib import Path

from nac_manager.shell.command_runner import CommandRunner


def local_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def local_file_size(path: Path) -> int:
    return path.stat().st_size


def remote_sha256(runner: CommandRunner, remote_path: str, timeout: float = 30.0) -> str | None:
    """Compute SHA-256 on the NAC. Returns hex digest or None if unavailable."""
    for cmd in (f"sha256sum {remote_path}", f"busybox sha256sum {remote_path}"):
        r = runner.run(cmd, timeout=timeout)
        if r.success and r.stdout.strip():
            parts = r.stdout.strip().split()
            if parts and len(parts[0]) == 64:
                return parts[0]
    return None


def remote_file_size(runner: CommandRunner, remote_path: str) -> int | None:
    r = runner.run(f"wc -c < {remote_path}", timeout=5.0)
    if r.success:
        try:
            return int(r.stdout.strip())
        except ValueError:
            pass
    return None


def remote_md5(runner: CommandRunner, remote_path: str, timeout: float = 30.0) -> str | None:
    for cmd in (f"md5sum {remote_path}", f"busybox md5sum {remote_path}"):
        r = runner.run(cmd, timeout=timeout)
        if r.success and r.stdout.strip():
            parts = r.stdout.strip().split()
            if parts and len(parts[0]) == 32:
                return parts[0]
    return None
