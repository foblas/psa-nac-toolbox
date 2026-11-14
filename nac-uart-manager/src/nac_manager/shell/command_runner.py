"""Robust command execution over UART with marker-based framing."""

from __future__ import annotations

import logging
import re
import secrets
import threading
import time

from nac_manager.models import CommandResult
from nac_manager.transports.base import Transport

log = logging.getLogger(__name__)

_ANSI_RE = re.compile(rb"\x1b\[[0-9;]*[A-Za-z]|\x1b\].*?\x07|\x1b\(B")


def strip_ansi(data: bytes) -> bytes:
    return _ANSI_RE.sub(b"", data)


class CommandRunner:
    """Execute shell commands over a UART transport with reliable output capture.

    Uses randomized nonce markers to frame command output, avoiding prompt
    matching entirely. All commands are serialized through a lock.
    """

    def __init__(self, transport: Transport) -> None:
        self._transport = transport
        self._lock = threading.Lock()
        self._prompt_ready = False

    @property
    def transport(self) -> Transport:
        return self._transport

    def sync_prompt(self, timeout: float = 5.0) -> bool:
        """Send a harmless probe and wait for shell readiness.

        Handles three scenarios:
        1. Already at a shell prompt (root@...#) — syncs immediately
        2. Login prompt — sends "root" (no password) then syncs
        3. Black screen — sends Enter to wake, then handles 1 or 2
        """
        with self._lock:
            return self._sync_prompt_unlocked(timeout)

    def _try_sync(self, timeout: float = 3.0) -> bool:
        nonce = secrets.token_hex(6)
        probe = f"printf 'SYNC_{nonce}\\n'\n"
        self._transport.flush_input()
        self._transport.write(probe.encode())
        expected = f"SYNC_{nonce}".encode()
        response = self._transport.read_until(expected, timeout=timeout)
        time.sleep(0.1)
        self._transport.read(4096, timeout=0.2)
        self._prompt_ready = expected in response
        return self._prompt_ready

    def _sync_prompt_unlocked(self, timeout: float = 5.0) -> bool:
        # First try: maybe we're already at a shell prompt
        if self._try_sync(timeout=min(timeout, 3.0)):
            return True

        # Send Enter to wake up the console
        self._transport.write(b"\n")
        time.sleep(0.5)
        response = self._transport.read(4096, timeout=1.0)
        text = response.decode("utf-8", errors="replace").lower()

        # Check for login prompt
        if "login:" in text:
            log.info("Login prompt detected, sending root")
            self._transport.write(b"root\n")
            time.sleep(1.0)
            pw_response = self._transport.read(4096, timeout=2.0)
            pw_text = pw_response.decode("utf-8", errors="replace").lower()
            if "password:" in pw_text:
                self._transport.write(b"\n")
                time.sleep(0.5)
                self._transport.read(4096, timeout=1.0)

        # Try syncing again now that we should be at a shell
        return self._try_sync(timeout=timeout)

    def run(self, command: str, timeout: float = 10.0) -> CommandResult:
        """Execute a command and capture output + exit code."""
        with self._lock:
            return self._run_unlocked(command, timeout)

    def _run_unlocked(self, command: str, timeout: float = 10.0) -> CommandResult:
        nonce = secrets.token_hex(8)
        start_marker = f"__NACSTART_{nonce}__"
        end_marker = f"__NACEND_{nonce}__"

        # Frame: print start marker, run command, capture $?, print end marker
        framed = (
            f"printf '{start_marker}\\n'; "
            f"{command}; "
            f"__nac_rc=$?; "
            f"printf '\\n{end_marker}_%d\\n' \"$__nac_rc\"\n"
        )

        self._transport.flush_input()
        start_time = time.monotonic()
        self._transport.write(framed.encode())

        # Read until we see the end marker
        end_pattern = f"{end_marker}_".encode()
        raw = self._transport.read_until(end_pattern, timeout=timeout)

        # Read a bit more to capture the exit code line
        time.sleep(0.1)
        tail = self._transport.read(1024, timeout=0.5)
        raw += tail
        duration = time.monotonic() - start_time

        timed_out = end_pattern not in raw
        raw_str = strip_ansi(raw).decode("utf-8", errors="replace")

        # Parse output between markers
        exit_code = None
        stdout = raw_str

        start_idx = raw_str.find(start_marker)
        if start_idx >= 0:
            after_start = raw_str[start_idx + len(start_marker):]
            # Strip leading newline from marker
            if after_start.startswith("\n"):
                after_start = after_start[1:]
            # Find end marker with exit code
            end_re = re.search(rf"{re.escape(end_marker)}_(\d+)", after_start)
            if end_re:
                stdout = after_start[:end_re.start()].rstrip("\n")
                exit_code = int(end_re.group(1))
            else:
                stdout = after_start.rstrip("\n")
        else:
            # Fallback: couldn't find start marker, return raw
            stdout = raw_str.strip()

        # Remove command echo (first line is typically the command itself)
        lines = stdout.split("\n")
        if lines and command.strip() in lines[0]:
            lines = lines[1:]
        stdout = "\n".join(lines)

        return CommandResult(
            command=command,
            exit_code=exit_code,
            stdout=stdout.strip(),
            duration=duration,
            timed_out=timed_out,
        )

    def run_background(self, command: str, timeout: float = 5.0) -> CommandResult:
        """Start a background command and capture its PID."""
        bg_cmd = f"{command} & echo $!"
        return self.run(bg_cmd, timeout=timeout)

    def send_raw(self, data: str) -> None:
        """Send raw data to the serial console (for interactive use)."""
        self._transport.write(data.encode())

    def read_raw(self, timeout: float = 0.5) -> str:
        """Read raw data from the serial console."""
        raw = self._transport.read(4096, timeout=timeout)
        return strip_ansi(raw).decode("utf-8", errors="replace")

    def send_ctrl_c(self) -> None:
        self._transport.write(b"\x03")

    def send_enter(self) -> None:
        self._transport.write(b"\n")
