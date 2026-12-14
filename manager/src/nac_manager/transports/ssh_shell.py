"""A shell on the NAC over SSH, used like the serial console.

One long-lived `ssh ... sh` process: commands are written to its stdin and
framed with the same markers as on the UART (see CommandRunner), so a command
costs a few milliseconds instead of a new SSH handshake. stderr is merged into
stdout, as it is on the console. There is no terminal, so Ctrl+C can't stop a
command: interrupt() ends the session instead, and the next one starts fresh.
"""

from __future__ import annotations

import subprocess
import threading
import time

from nac_manager.nac_ssh import NacSsh
from nac_manager.transports.base import Transport


class SshShellTransport(Transport):
    def __init__(self, ssh: NacSsh) -> None:
        self._ssh = ssh
        self._proc: subprocess.Popen[bytes] | None = None
        self._buf = bytearray()
        self._cond = threading.Condition()
        self._eof = False
        self._ended: subprocess.Popen[bytes] | None = None  # the last closed session

    @property
    def target(self) -> str:
        return f"{self._ssh.target}:{self._ssh.port}"

    def open(self) -> None:
        self.close()
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = subprocess.Popen(
            self._ssh.argv("exec sh 2>&1"), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, bufsize=0, creationflags=flags)
        self._buf.clear()
        self._eof = False
        threading.Thread(target=self._reader, args=(self._proc,), daemon=True).start()

    def _reader(self, proc: subprocess.Popen[bytes]) -> None:
        assert proc.stdout is not None
        while True:
            chunk = proc.stdout.read1(65536) if hasattr(proc.stdout, "read1") else proc.stdout.read(4096)
            with self._cond:
                if proc is not self._proc:
                    return
                if not chunk:
                    self._eof = True
                    self._cond.notify_all()
                    return
                self._buf.extend(chunk)
                self._cond.notify_all()

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc:
            self._ended = proc
        with self._cond:
            self._eof = True
            self._cond.notify_all()
        if proc and proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def error_text(self) -> str:
        """What ssh printed on stderr (once the session has ended)."""
        proc = self._proc or self._ended
        if proc is None or proc.poll() is None or proc.stderr is None:
            return ""
        try:
            return proc.stderr.read().decode(errors="replace").strip()
        except (OSError, ValueError):
            return ""

    def is_open(self) -> bool:
        return self._proc is not None and self._proc.poll() is None and not self._eof

    def write(self, data: bytes) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise ConnectionError("SSH session is not open")
        try:
            proc.stdin.write(data)
            proc.stdin.flush()
        except (OSError, ValueError) as e:
            raise ConnectionError(f"SSH session closed: {e}") from e

    def read(self, size: int = 4096, timeout: float | None = None) -> bytes:
        with self._cond:
            if not self._buf and not self._eof:
                self._cond.wait(timeout)
            data = bytes(self._buf[:size])
            del self._buf[:size]
            return data

    def read_until(self, marker: bytes, timeout: float = 10.0) -> bytes:
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                idx = self._buf.find(marker)
                if idx >= 0:
                    end = idx + len(marker)
                    data = bytes(self._buf[:end])
                    del self._buf[:end]
                    return data
                remaining = deadline - time.monotonic()
                if remaining <= 0 or self._eof:
                    data = bytes(self._buf)
                    self._buf.clear()
                    return data
                self._cond.wait(remaining)

    def flush_input(self) -> None:
        with self._cond:
            self._buf.clear()

    def interrupt(self) -> None:
        # No terminal, so no Ctrl+C: drop the session (the command is killed
        # with it when it next writes, or keeps running if it ignores that).
        self.close()
