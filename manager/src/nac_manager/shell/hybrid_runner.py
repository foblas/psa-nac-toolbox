"""Run NAC commands over SSH when Dropbear is up, over the UART otherwise.

HybridRunner has the CommandRunner interface the actions use (run,
run_streaming, run_background). Commands go through one persistent SSH shell
(SshShellTransport) while it works; when SSH isn't set up, isn't running or
drops, they go to the serial console instead. SSH is tried again at most every
PROBE_INTERVAL seconds, or straight away after probe().

A command whose SSH session dies while it runs is not repeated on the UART
(it may already have done its work): it fails, and the next command picks
the channel again. Console-only operations (prompt sync, raw keystrokes)
always use the UART.

"The UART" here is the direct connection: the serial console, or a bare shell on
the NAC through a WebSocket relay (WsShellTransport) or straight over TCP
(TcpShellTransport).
"""

from __future__ import annotations

import copy
import logging
import threading
import time
from typing import Callable

from nac_manager.models import CommandResult
from nac_manager.nac_ssh import NacSsh, SshError
from nac_manager.shell.command_runner import CommandRunner, detach_command
from nac_manager.shell.quoting import shell_quote
from nac_manager.transports.base import Transport
from nac_manager.transports.ssh_shell import SshShellTransport

log = logging.getLogger(__name__)

SSH = "ssh"
UART = "uart"

class HybridRunner:
    PROBE_INTERVAL = 30.0  # seconds between attempts while SSH is down
    IDLE_CHECK = 15.0  # check an idle session is still alive before using it
    CONNECT_TIMEOUT = 10.0
    # Uploads get CONNECT_TIMEOUT plus the time this rate needs: the NAC's Wi-Fi
    # (about -70 dBm on the bench) can drop to a few KB/s for a while, and a
    # program is a few hundred KB.
    UPLOAD_MIN_RATE = 8 * 1024  # bytes per second

    def __init__(
        self,
        uart: CommandRunner | None,
        on_change: Callable[[str, str], None] | None = None,
        transport_factory: Callable[[NacSsh], Transport] = SshShellTransport,
    ) -> None:
        self._uart = uart
        self._on_change = on_change
        self._factory = transport_factory
        self._ssh: NacSsh | None = None
        self._ssh_runner: CommandRunner | None = None
        self._lock = threading.RLock()
        self._next_probe = 0.0
        self._last_ok = 0.0
        self._channel = UART if uart else ""
        self.last_error = ""

    # --- configuration -------------------------------------------------------

    @property
    def uart(self) -> CommandRunner | None:
        return self._uart

    @property
    def ssh_target(self) -> str:
        return f"{self._ssh.target}:{self._ssh.port}" if self._ssh else ""

    def configure_ssh(self, host: str, port: int) -> None:
        """Use SSH to *host*:*port* when it answers (empty host: never)."""
        with self._lock:
            new = (host, port)
            old = (self._ssh.target.split("@", 1)[1], self._ssh.port) if self._ssh else None
            if new == old:
                return
            self._close_ssh()
            self._ssh = NacSsh(host, port, timeout=self.CONNECT_TIMEOUT) if host else None
            self._next_probe = 0.0
            if not host:
                self.last_error = ""
                self._set_channel(UART if self._uart else "", "")

    def probe(self) -> bool:
        """Try SSH now (e.g. after Dropbear was started). True if it's in use."""
        with self._lock:
            self._next_probe = 0.0
            return self._active() is not None

    def upload(self, path: str, data: bytes) -> bool:
        """Write *data* to *path* on the NAC over a separate SSH connection
        (`cat` into a temporary file, renamed to *path* once complete), if SSH
        works now. False: not sent, use another way.

        The temporary name is new for every upload: when a slow upload times
        out, the NAC's side of it may stay alive with its file open, and a
        later copy renamed over that same file couldn't be run ("Text file
        busy")."""
        with self._lock:
            ssh = self._ssh if self._active() is not None else None
        if ssh is None:
            return False
        up = copy.copy(ssh)  # the same connection settings, a longer timeout
        up.timeout = self.CONNECT_TIMEOUT + len(data) / self.UPLOAD_MIN_RATE
        try:
            q = shell_quote(path)
            up.run(f't={q}.part$$; cat > "$t" && mv -f "$t" {q} || {{ rm -f "$t"; exit 1; }}', input=data)
            return True
        except (SshError, OSError) as e:
            log.info("SSH upload of %s failed: %s", path, e)
            return False

    def close(self) -> None:
        with self._lock:
            self._close_ssh()
            self._ssh = None

    @property
    def channel(self) -> str:
        """"ssh" or "uart": where the last command went (or the next would)."""
        return self._channel

    @property
    def console_name(self) -> str:
        """"UART", "relay" or "TCP shell": what the console is connected through."""
        return getattr(getattr(self._uart, "transport", None), "name", "UART")

    def describe(self) -> str:
        if self._channel == SSH:
            return f"SSH {self.ssh_target}"
        if not self._ssh:
            return self.console_name
        why = f": {self.last_error}" if self.last_error else ""
        if self._uart is None:
            return f"nothing: SSH {self.ssh_target} unavailable{why}"
        return f"{self.console_name} (SSH {self.ssh_target} unavailable{why})"

    # --- channel selection ---------------------------------------------------

    def _set_channel(self, channel: str, reason: str) -> None:
        if channel != self._channel:
            self._channel = channel
            log.info("Commands now go over %s (%s)", channel, reason)
            if self._on_change:
                self._on_change(channel, reason)

    def _close_ssh(self) -> None:
        if self._ssh_runner:
            self._ssh_runner.transport.close()
            self._ssh_runner = None

    def _drop(self, reason: str) -> None:
        self._close_ssh()
        self.last_error = reason
        # Reconnect on the next command (which reports the switch to the UART
        # if that fails too), so a brief drop doesn't flap the channel.
        self._next_probe = 0.0

    def _connect(self) -> CommandRunner | None:
        assert self._ssh is not None
        transport = self._factory(self._ssh)
        try:
            transport.open()
            runner = CommandRunner(transport)
            r = runner.run("echo __nac_ssh_ok", timeout=self.CONNECT_TIMEOUT)
        except (OSError, SshError, ConnectionError) as e:
            transport.close()
            self.last_error = str(e)
            return None
        if "__nac_ssh_ok" in r.stdout and r.exit_code == 0:
            self.last_error = ""
            return runner
        err = getattr(transport, "error_text", lambda: "")() or r.stdout.strip() or "no answer"
        self.last_error = err.splitlines()[-1][:200] if err else "no answer"
        transport.close()
        return None

    def _active(self) -> CommandRunner | None:
        """The SSH runner if SSH is usable now, else None (use the UART)."""
        with self._lock:
            now = time.monotonic()
            runner = self._ssh_runner
            if runner is not None:
                if not runner.transport.is_open():
                    self._drop("SSH session ended")
                elif now - self._last_ok > self.IDLE_CHECK:
                    r = runner.run("echo __nac_ssh_ok", timeout=3.0)
                    if "__nac_ssh_ok" in r.stdout:
                        self._last_ok = time.monotonic()
                    else:
                        self._drop("SSH session stopped answering")
            if self._ssh_runner is None and self._ssh is not None and now >= self._next_probe:
                self._ssh_runner = self._connect()
                if self._ssh_runner is None:
                    self._next_probe = time.monotonic() + self.PROBE_INTERVAL
                    self._set_channel(UART if self._uart else "", self.last_error)
                else:
                    self._last_ok = time.monotonic()
                    self._set_channel(SSH, f"connected to {self.ssh_target}")
            return self._ssh_runner

    def _pick(self) -> CommandRunner:
        ssh = self._active()
        if ssh is not None:
            return ssh
        if self._uart is not None:
            self._set_channel(UART, self.last_error or "SSH not set up")
            return self._uart
        raise ConnectionError(f"Not connected: no UART, and SSH is unavailable ({self.last_error or 'not set up'})")

    def _after(self, runner: CommandRunner) -> None:
        if runner is self._ssh_runner:
            if runner.transport.is_open():
                self._last_ok = time.monotonic()
            else:
                with self._lock:
                    if runner is self._ssh_runner:
                        self._drop("SSH session ended during a command")

    # --- the CommandRunner interface ----------------------------------------

    def _call(self, use: Callable[[CommandRunner, bool], CommandResult]) -> CommandResult:
        runner = self._pick()
        is_ssh = runner is not self._uart
        try:
            return use(runner, is_ssh)
        except (ConnectionError, OSError) as e:
            if not is_ssh or self._uart is None:
                raise
            # Writing the command to the session failed, so it never ran:
            # safe to run it on the console instead.
            with self._lock:
                if runner is self._ssh_runner:
                    self._drop(f"SSH session lost ({e})")
            return use(self._uart, False)
        finally:
            if is_ssh:
                self._after(runner)

    def run(self, command: str, timeout: float = 10.0) -> CommandResult:
        return self._call(lambda r, _ssh: r.run(command, timeout=timeout))

    def run_streaming(
        self,
        command: str,
        on_lines: Callable[[list[str]], bool | None],
        idle_timeout: float = 5.0,
        max_time: float = 300.0,
    ) -> CommandResult:
        return self._call(lambda r, _ssh: r.run_streaming(command, on_lines, idle_timeout=idle_timeout,
                                                          max_time=max_time))

    def run_background(self, command: str, timeout: float = 5.0) -> CommandResult:
        return self._call(lambda r, ssh: r.run(detach_command(command), timeout=timeout) if ssh
                          else r.run_background(command, timeout=timeout))

    # Console-only: these talk to the serial console itself.

    def _console(self) -> CommandRunner:
        if self._uart is None:
            raise ConnectionError("No UART connection")
        return self._uart

    @property
    def transport(self) -> Transport:
        return self._console().transport

    def sync_prompt(self, timeout: float = 5.0) -> bool:
        return self._console().sync_prompt(timeout)

    def send_raw(self, data: str) -> None:
        self._console().send_raw(data)

    def read_raw(self, timeout: float = 0.5) -> str:
        return self._console().read_raw(timeout)

    def send_ctrl_c(self) -> None:
        self._console().send_ctrl_c()

    def send_enter(self) -> None:
        self._console().send_enter()
