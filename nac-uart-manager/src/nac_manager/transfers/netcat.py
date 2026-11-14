"""Windows-to-NAC file transfer using UART-managed netcat receiver."""

from __future__ import annotations

import hashlib
import logging
import socket
import time
from pathlib import Path
from typing import Callable

from nac_manager.models import TransferProgress
from nac_manager.shell.command_runner import CommandRunner
from nac_manager.shell.quoting import shell_quote, validate_ip, validate_port
from nac_manager.transfers.checksums import (
    local_file_size,
    local_sha256,
    remote_file_size,
    remote_sha256,
)

log = logging.getLogger(__name__)

CHUNK_SIZE = 32768


class TransferError(Exception):
    pass


class NetcatTransfer:
    """Orchestrate a file transfer: UART sets up nc listener, Python sends over TCP."""

    def __init__(self, runner: CommandRunner) -> None:
        self._runner = runner

    def send_file(
        self,
        local_path: Path,
        remote_dir: str,
        remote_name: str | None = None,
        nac_ip: str = "",
        port: int = 9001,
        progress_cb: Callable[[TransferProgress], None] | None = None,
    ) -> TransferProgress:
        if not local_path.exists():
            raise TransferError(f"Local file not found: {local_path}")

        name = remote_name or local_path.name
        remote_part = f"{remote_dir}/{name}.part"
        remote_final = f"{remote_dir}/{name}"
        file_size = local_file_size(local_path)

        validate_ip(nac_ip)
        validate_port(port)

        progress = TransferProgress(
            file_name=name,
            total_bytes=file_size,
        )

        # Compute local hash
        progress.local_hash = local_sha256(local_path)

        # Ensure remote directory exists
        r = self._runner.run(f"mkdir -p {shell_quote(remote_dir)}", timeout=5.0)
        if not r.success:
            raise TransferError(f"Cannot create remote directory: {r.stdout}")

        # Check free space
        r = self._runner.run(f"df {shell_quote(remote_dir)} | tail -1", timeout=5.0)
        if r.success:
            parts = r.stdout.split()
            if len(parts) >= 4:
                try:
                    avail = int(parts[3]) * 1024
                    if avail < file_size * 1.1:
                        raise TransferError(
                            f"Insufficient space: {avail} bytes available, need {file_size}"
                        )
                except ValueError:
                    pass

        # Backup existing file if overwriting
        r = self._runner.run(f"test -f {shell_quote(remote_final)} && echo exists", timeout=3.0)
        backed_up = False
        if "exists" in r.stdout:
            backup_path = f"{remote_final}.bak"
            self._runner.run(f"cp {shell_quote(remote_final)} {shell_quote(backup_path)}", timeout=10.0)
            backed_up = True

        # Start nc listener writing to part file
        self._runner.run(f"rm -f {shell_quote(remote_part)}", timeout=3.0)
        r = self._runner.run_background(
            f"busybox nc -l -p {port} > {shell_quote(remote_part)}",
            timeout=5.0,
        )
        nc_pid = None
        for line in r.stdout.strip().split("\n"):
            if line.strip().isdigit():
                nc_pid = int(line.strip())
                break

        if not nc_pid:
            raise TransferError(f"Failed to start nc listener: {r.stdout}")

        # Verify listener is up
        time.sleep(0.3)
        r = self._runner.run(f"netstat -lnt 2>/dev/null | grep ':{port} '", timeout=3.0)
        if not r.success or str(port) not in r.stdout:
            log.warning("Could not verify nc listener on port %d, proceeding anyway", port)

        # TCP send from Windows
        try:
            sock = socket.create_connection((nac_ip, port), timeout=10)
        except (ConnectionRefusedError, TimeoutError, OSError) as e:
            self._runner.run(f"kill {nc_pid} 2>/dev/null", timeout=3.0)
            raise TransferError(f"TCP connection to {nac_ip}:{port} failed: {e}")

        try:
            with open(local_path, "rb") as f:
                while True:
                    chunk = f.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    sock.sendall(chunk)
                    progress.sent_bytes += len(chunk)
                    if progress_cb:
                        progress_cb(progress)
            sock.shutdown(socket.SHUT_WR)
        except Exception as e:
            raise TransferError(f"Transfer failed at {progress.sent_bytes}/{file_size}: {e}")
        finally:
            sock.close()

        # Wait for nc to finish
        time.sleep(1.0)
        # nc -l exits after the connection closes, but give it a moment
        self._runner.run(f"kill {nc_pid} 2>/dev/null", timeout=3.0)

        progress.finished_at = time.time()

        # Verify size
        remote_size = remote_file_size(self._runner, remote_part)
        if remote_size is None:
            raise TransferError("Cannot read remote part file size")
        if remote_size != file_size:
            raise TransferError(
                f"Size mismatch: local={file_size}, remote={remote_size}"
            )

        # Verify hash
        remote_hash = remote_sha256(self._runner, remote_part)
        if remote_hash:
            progress.remote_hash = remote_hash
            if remote_hash != progress.local_hash:
                raise TransferError(
                    f"SHA-256 mismatch: local={progress.local_hash}, remote={remote_hash}"
                )
            progress.verified = True
        else:
            log.warning("SHA-256 not available on device, size-only verification")

        # Rename part file to final
        r = self._runner.run(
            f"mv {shell_quote(remote_part)} {shell_quote(remote_final)}",
            timeout=5.0,
        )
        if not r.success:
            raise TransferError(f"Failed to rename part file: {r.stdout}")

        return progress


    def receive_file(
        self,
        remote_path: str,
        local_path: Path,
        nac_ip: str,
        port: int = 9001,
        progress_cb: Callable[[TransferProgress], None] | None = None,
    ) -> TransferProgress:
        """Download a file from the NAC over TCP.

        The NAC serves the file with `busybox nc -l -p PORT < file`; BusyBox nc
        shuts down its sending side at EOF, so we read until the socket closes.
        The firewall must already allow the port (see TemporaryPortRule).
        """
        validate_ip(nac_ip)
        validate_port(port)
        quoted = shell_quote(remote_path)

        size = remote_file_size(self._runner, quoted)
        if size is None:
            raise TransferError(f"Cannot read remote file: {remote_path}")
        progress = TransferProgress(file_name=Path(remote_path).name, total_bytes=size)
        progress.remote_hash = remote_sha256(self._runner, quoted) or ""

        r = self._runner.run_background(f"busybox nc -l -p {port} < {quoted}", timeout=5.0)
        nc_pid = next((int(l) for l in r.stdout.split() if l.isdigit()), None)
        if not nc_pid:
            raise TransferError(f"Failed to start nc sender: {r.stdout}")

        part = local_path.with_name(local_path.name + ".part")
        try:
            sock = self._connect_with_retry(nac_ip, port)
            progress.started_at = time.time()  # rate covers the data transfer only
            try:
                sock.settimeout(15)
                with open(part, "wb") as f:
                    while True:
                        chunk = sock.recv(65536)
                        if not chunk:
                            break
                        f.write(chunk)
                        progress.sent_bytes += len(chunk)
                        if progress_cb:
                            progress_cb(progress)
            except OSError as e:
                raise TransferError(f"Transfer failed at {progress.sent_bytes}/{size}: {e}")
            finally:
                sock.close()
        except BaseException:
            part.unlink(missing_ok=True)
            raise
        finally:
            self._runner.run(f"kill {nc_pid} 2>/dev/null", timeout=3.0)

        progress.finished_at = time.time()
        if progress.sent_bytes != size:
            part.unlink(missing_ok=True)
            raise TransferError(f"Size mismatch: remote={size}, received={progress.sent_bytes}")
        progress.local_hash = local_sha256(part)
        if progress.remote_hash:
            if progress.remote_hash != progress.local_hash:
                part.unlink(missing_ok=True)
                raise TransferError(
                    f"SHA-256 mismatch: remote={progress.remote_hash}, local={progress.local_hash}"
                )
            progress.verified = True
        else:
            log.warning("SHA-256 not available on device, size-only verification")
        part.replace(local_path)
        return progress

    @staticmethod
    def _connect_with_retry(ip: str, port: int, wait: float = 5.0) -> socket.socket:
        """The listener is started over UART just before; give it a moment."""
        deadline = time.monotonic() + wait
        while True:
            try:
                return socket.create_connection((ip, port), timeout=5)
            except OSError as e:
                if time.monotonic() >= deadline:
                    raise TransferError(f"TCP connection to {ip}:{port} failed: {e}")
                time.sleep(0.3)


class DropbearTransfer:
    """Transfer dropbear binaries and set up symlinks."""

    def __init__(self, runner: CommandRunner, transfer: NetcatTransfer) -> None:
        self._runner = runner
        self._transfer = transfer

    def deploy_dropbearmulti(
        self,
        local_path: Path,
        nac_ip: str,
        port: int = 9001,
        ssh_dir: str = "/tmp/ssh",
        progress_cb: Callable[[TransferProgress], None] | None = None,
    ) -> TransferProgress:
        """Transfer dropbearmulti and create symlinks."""
        # Transfer the binary
        progress = self._transfer.send_file(
            local_path=local_path,
            remote_dir=ssh_dir,
            remote_name="dropbearmulti",
            nac_ip=nac_ip,
            port=port,
            progress_cb=progress_cb,
        )
        self.link_applets(ssh_dir)
        return progress

    def already_deployed(self, local_path: Path, ssh_dir: str = "/tmp/ssh") -> bool:
        """True if the NAC already has this exact dropbearmulti (same SHA-256)."""
        remote = remote_sha256(self._runner, shell_quote(f"{ssh_dir}/dropbearmulti"))
        return bool(remote) and remote == local_sha256(local_path)

    def link_applets(self, ssh_dir: str = "/tmp/ssh") -> None:
        """Make dropbearmulti executable and create the applet symlinks."""
        self._runner.run(f"chmod 755 {ssh_dir}/dropbearmulti", timeout=3.0)
        r = self._runner.run(f"{ssh_dir}/dropbearmulti 2>&1 || true", timeout=5.0)
        applets_output = r.stdout.lower()
        for applet in ("dropbear", "dropbearkey", "scp", "dbclient"):
            if applet in applets_output or applet in ("dropbear", "dropbearkey"):
                self._runner.run(f"cd {ssh_dir} && ln -sf dropbearmulti {applet}", timeout=3.0)
