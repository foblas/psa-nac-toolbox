"""SSH to the NAC with the system OpenSSH client (needs Dropbear running,
see Tasks -> Enable SSH access)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_HOST = "192.168.100.29"
DEFAULT_PORT = 2222


class SshError(RuntimeError):
    pass


class NacSsh:
    """Runs commands on the NAC with the system OpenSSH client."""

    def __init__(self, host: str, port: int = DEFAULT_PORT, user: str = "root", timeout: float = 30.0) -> None:
        self.target = f"{user}@{host}"
        self.port = port
        self.timeout = timeout

    @staticmethod
    def find_ssh() -> str:
        # Prefer Windows' own OpenSSH: it isn't always on PATH (e.g. a shell
        # started before it was installed), and an MSYS ssh from Git Bash
        # found first on PATH treats "nul" as a regular file.
        root = os.environ.get("SystemRoot", r"C:\Windows")
        for candidate in (Path(root, "System32", "OpenSSH", "ssh.exe"),
                          Path(root, "Sysnative", "OpenSSH", "ssh.exe")):
            if sys.platform == "win32" and candidate.is_file():
                return str(candidate)
        found = shutil.which("ssh")
        if found:
            return found
        git_ssh = Path(os.environ.get("ProgramFiles", r"C:\Program Files"), "Git", "usr", "bin", "ssh.exe")
        if git_ssh.is_file():
            return str(git_ssh)
        raise SshError("OpenSSH client (ssh) not found")

    @staticmethod
    def null_file(ssh: str) -> str:
        """The null device as this ssh build spells it."""
        parent = Path(ssh).parent
        msys = sys.platform == "win32" and (parent.parent.name.lower(), parent.name.lower()) == ("usr", "bin")
        return "/dev/null" if msys else os.devnull

    def argv(self, command: str) -> list[str]:
        # The host key lives in /tmp/ssh and changes on every NAC reboot,
        # so don't record or check it.
        ssh = self.find_ssh()
        return [ssh, "-p", str(self.port), "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4",
                "-o", "StrictHostKeyChecking=no", "-o", f"UserKnownHostsFile={self.null_file(ssh)}",
                "-o", "LogLevel=ERROR", self.target, command]

    def run(self, command: str, input: bytes | None = None) -> bytes:
        argv = self.argv(command)
        try:
            proc = subprocess.run(argv, input=input if input is not None else b"",
                                  capture_output=True, timeout=self.timeout)
        except subprocess.TimeoutExpired as e:
            raise SshError(f"ssh timed out after {self.timeout:.0f}s") from e
        if proc.returncode != 0:
            err = proc.stderr.decode(errors="replace").strip()
            raise SshError(f"ssh {self.target} -p {self.port} failed ({proc.returncode}): {err}")
        return proc.stdout

    def run_text(self, command: str, input: bytes | None = None) -> str:
        return self.run(command, input).decode(errors="replace")

    def popen(self, command: str) -> subprocess.Popen[bytes]:
        """Start a command for streaming its stdout (stderr is captured too)."""
        return subprocess.Popen(self.argv(command), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
