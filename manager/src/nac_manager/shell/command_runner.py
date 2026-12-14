"""Robust command execution over UART with marker-based framing."""

from __future__ import annotations

import logging
import re
import secrets
import threading
import time
from typing import Callable

from nac_manager.models import CommandResult
from nac_manager.transports.base import Transport

log = logging.getLogger(__name__)

_ANSI_RE = re.compile(rb"\x1b\[[0-9;]*[A-Za-z]|\x1b\].*?\x07|\x1b\(B")


_SIMPLE_COMMAND = re.compile(r"^[^;&|(){}`\n]+$")


def detach_command(command: str) -> str:
    """*command* started in the background with its stdio off the session.

    Otherwise the process would hold the session's output, and its output
    would mix into later commands' (the command's own redirections, written
    after these, still win).
    """
    redirect = "</dev/null >/dev/null 2>&1"
    if _SIMPLE_COMMAND.match(command):
        return f"{redirect} {command} & echo $!"
    return f"{{ {command}; }} {redirect} & echo $!"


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
            if not getattr(self._transport, "has_terminal", True):
                return self._sync_bare_shell(timeout)
            return self._sync_prompt_unlocked(timeout)

    def _sync_bare_shell(self, timeout: float) -> bool:
        """A shell without a terminal prints nothing by itself and takes
        Ctrl+C for a part of the command, so only the probe can tell."""
        # End a line left unfinished, and get error messages too.
        self._transport.write(b"\nexec 2>&1\n")
        deadline = time.monotonic() + timeout
        while (left := deadline - time.monotonic()) > 0:
            # Again every 2 s: the shell may only just be connecting
            if self._try_sync(timeout=min(2.0, left)):
                return True
        return False

    def _try_sync(self, timeout: float = 3.0) -> bool:
        nonce = secrets.token_hex(6)
        # The console echoes input back, so the probe must not contain the
        # expected marker literally: build it from printf format arguments.
        probe = f"printf 'SYNC_%s\\n' {nonce}\n"
        self._transport.flush_input()
        self._transport.write(probe.encode())
        expected = f"SYNC_{nonce}".encode()
        response = self._transport.read_until(expected, timeout=timeout)
        time.sleep(0.1)
        self._transport.read(4096, timeout=0.2)
        self._prompt_ready = expected in response
        return self._prompt_ready

    def _read_for(self, duration: float, stop: tuple[str, ...] = ()) -> str:
        """Collect console output for up to *duration* seconds.

        Returns early once any of the (lower-case) *stop* strings is seen.
        """
        buf = bytearray()
        deadline = time.monotonic() + duration
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            chunk = self._transport.read(4096, timeout=min(0.2, remaining))
            if chunk:
                buf.extend(chunk)
                text = strip_ansi(bytes(buf)).decode("utf-8", errors="replace").lower()
                if any(s in text for s in stop):
                    return text
            else:
                time.sleep(0.01)
        return strip_ansi(bytes(buf)).decode("utf-8", errors="replace").lower()

    def _sync_prompt_unlocked(self, timeout: float = 5.0) -> bool:
        # Wake the console with Enter first, so a sync probe is never typed
        # into a login prompt as a username. A shell answers with its prompt,
        # getty with "login:", and a pending password prompt with
        # "Login incorrect" (after a delay) followed by "login:".
        prompts = ("login:", "password:", "# ", "$ ")
        self._transport.flush_input()
        self._transport.write(b"\n")
        text = self._read_for(4.0, stop=prompts)

        if not any(p in text for p in prompts):
            # No prompt at all: a program is holding the console in the
            # foreground (e.g. `top` or `cat` left over from an earlier
            # command). Interrupt it to get back to the shell.
            log.info("No prompt on the console, sending Ctrl+C")
            self._transport.write(b"\x03")
            time.sleep(0.3)
            self._transport.write(b"\n")
            text = self._read_for(3.0, stop=prompts)

        if "password:" in text and "login:" not in text.rsplit("password:", 1)[-1]:
            # Stuck at a password prompt: let it fail back to login:
            self._transport.write(b"\n")
            text = self._read_for(6.0, stop=("login:",))

        if "login:" in text:
            log.info("Login prompt detected, sending root")
            self._transport.write(b"root\n")
            pw_text = self._read_for(3.0, stop=("password:", "# ", "$ "))
            if "password:" in pw_text:
                self._transport.write(b"\n")
                self._read_for(3.0, stop=("# ", "$ "))

        return self._try_sync(timeout=timeout)

    def run(self, command: str, timeout: float = 10.0) -> CommandResult:
        """Execute a command and capture output + exit code."""
        with self._lock:
            return self._run_unlocked(command, timeout)

    def _frame(self, command: str, nonce: str) -> str:
        # Frame: print start marker, run command, capture $?, print end marker.
        # The console echoes the command line back, so the markers are built
        # from printf format arguments and never appear literally in the echo.
        if not getattr(self._transport, "has_terminal", True):
            # A command that reads its input (e.g. `cat`) would swallow the
            # ones after it, and can't be stopped. On its own line, so that a
            # comment or "&" at the end of *command* is fine.
            command = f"{{ {command}\n}} </dev/null"
        return (
            f"printf '__NACSTART_%s__\\n' {nonce}; "
            f"{command}; "
            f"__nac_rc=$?; "
            f"printf '\\n__NACEND_%s___%d\\n' {nonce} \"$__nac_rc\"\n"
        )

    def run_streaming(
        self,
        command: str,
        on_lines: Callable[[list[str]], bool | None],
        idle_timeout: float = 5.0,
        max_time: float = 300.0,
    ) -> CommandResult:
        """Execute a command, delivering output lines in batches as they arrive.

        *on_lines* is called with each batch of complete lines. If it returns
        False the command is interrupted with Ctrl+C and the result is marked
        timed out. Times out after *idle_timeout* seconds without any data,
        so long outputs are not cut off as long as they keep flowing.
        """
        with self._lock:
            nonce = secrets.token_hex(8)
            start_marker = f"__NACSTART_{nonce}__"
            end_re = re.compile(rf"__NACEND_{nonce}___(\d+)")

            self._transport.flush_input()
            start_time = last_data = time.monotonic()
            self._transport.write(self._checked(self._frame(command, nonce)))

            buf = b""
            started = False
            blank_lines = 0  # held back: the end printf adds a leading newline
            exit_code: int | None = None
            collected: list[str] = []
            aborted = timed_out = False

            while exit_code is None:
                chunk = self._transport.read(4096, timeout=0.1)
                now = time.monotonic()
                if not chunk:
                    if now - last_data > idle_timeout or now - start_time > max_time:
                        timed_out = True
                        break
                    time.sleep(0.01)
                    continue
                last_data = now
                buf += chunk
                *complete, buf = buf.split(b"\n")
                batch: list[str] = []
                for raw_line in complete:
                    line = strip_ansi(raw_line).decode("utf-8", errors="replace").replace("\r", "")
                    if not started:
                        started = start_marker in line
                        continue
                    m = end_re.search(line)
                    if m:
                        exit_code = int(m.group(1))
                        break
                    if not line:
                        blank_lines += 1
                        continue
                    batch.extend([""] * blank_lines)
                    blank_lines = 0
                    batch.append(line)
                if batch:
                    collected.extend(batch)
                    if on_lines(batch) is False:
                        aborted = True
                        break

            if aborted or (timed_out and started):
                # Stop the command and discard whatever it still prints.
                self._interrupt()
                self._drain(quiet=0.3, limit=3.0)

            return CommandResult(
                command=command,
                exit_code=exit_code,
                stdout="\n".join(collected),
                duration=time.monotonic() - start_time,
                timed_out=timed_out or aborted,
            )

    def _checked(self, framed: str) -> bytes:
        data = framed.encode()
        limit = getattr(self._transport, "max_line", None)
        if limit and len(data) > limit:
            raise ValueError(f"Command too long for the console ({len(data)} > {limit} bytes): "
                             f"{framed[:80]}...")
        return data

    def _interrupt(self) -> None:
        interrupt = getattr(self._transport, "interrupt", None)
        if interrupt:
            interrupt()
        else:
            self._transport.write(b"\x03")

    def _drain(self, quiet: float, limit: float) -> None:
        """Read and discard input until the line has been quiet for *quiet* s."""
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            if not self._transport.read(4096, timeout=quiet):
                break
        self._transport.flush_input()

    def _run_unlocked(self, command: str, timeout: float = 10.0) -> CommandResult:
        nonce = secrets.token_hex(8)
        start_marker = f"__NACSTART_{nonce}__"
        end_marker = f"__NACEND_{nonce}__"
        framed = self._frame(command, nonce)
        data = self._checked(framed)

        self._transport.flush_input()
        start_time = time.monotonic()
        self._transport.write(data)

        # Read until we see the end marker
        end_pattern = f"{end_marker}_".encode()
        raw = self._transport.read_until(end_pattern, timeout=timeout)

        # Read the rest of the exit code line
        if end_pattern in raw:
            raw += self._transport.read_until(b"\n", timeout=1.0)
        duration = time.monotonic() - start_time

        timed_out = end_pattern not in raw
        if timed_out:
            # Don't leave the command holding the console: everything after
            # it (including the next connect) would talk to it, not the shell.
            log.info("Command timed out, interrupting: %s", command)
            self._interrupt()
            self._drain(quiet=0.3, limit=3.0)
        raw_str = strip_ansi(raw).decode("utf-8", errors="replace").replace("\r", "")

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


        return CommandResult(
            command=command,
            exit_code=exit_code,
            stdout=stdout.strip(),
            duration=duration,
            timed_out=timed_out,
        )

    def run_background(self, command: str, timeout: float = 5.0) -> CommandResult:
        """Start a background command and capture its PID."""
        if getattr(self._transport, "has_terminal", True):
            bg_cmd = f"{command} & echo $!"
        else:
            bg_cmd = detach_command(command)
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
