"""Commands over SSH with UART fallback. The "SSH" shell is a real local sh
behind SshShellTransport; the UART is a stub that records what it ran."""

from __future__ import annotations

import shutil
import time

import pytest

from nac_manager.models import CommandResult
from nac_manager.shell import hybrid_runner
from nac_manager.shell.hybrid_runner import SSH, UART, HybridRunner, detach_command
from nac_manager.transports.ssh_shell import SshShellTransport

SH = shutil.which("sh")
pytestmark = pytest.mark.skipif(not SH, reason="no POSIX sh")


class LocalSsh:
    """Stands in for NacSsh: 'connects' by starting a local shell."""

    def __init__(self) -> None:
        self.target = "root@local"
        self.port = 2222
        self.up = True
        self.connects = 0

    def argv(self, command: str) -> list[str]:
        self.connects += 1
        if not self.up:
            return [SH, "-c", "echo 'ssh: connect to host local port 2222: Connection refused' >&2; exit 255"]
        return [SH, "-c", command]

    def run(self, command: str, input: bytes | None = None) -> bytes:
        import subprocess
        from nac_manager.nac_ssh import SshError
        p = subprocess.run(self.argv(command), input=input or b"", capture_output=True)
        if p.returncode:
            raise SshError(p.stderr.decode())
        return p.stdout


class FakeUart:
    def __init__(self) -> None:
        self.commands: list[str] = []

    def run(self, command: str, timeout: float = 10.0) -> CommandResult:
        self.commands.append(command)
        return CommandResult(command, 0, "via-uart")

    def run_background(self, command: str, timeout: float = 5.0) -> CommandResult:
        self.commands.append(f"bg:{command}")
        return CommandResult(command, 0, "1234")

    def run_streaming(self, command, on_lines, idle_timeout=5.0, max_time=300.0) -> CommandResult:
        self.commands.append(command)
        on_lines(["via-uart"])
        return CommandResult(command, 0, "via-uart")


@pytest.fixture
def setup(monkeypatch):
    ssh = LocalSsh()
    monkeypatch.setattr(hybrid_runner, "NacSsh", lambda host, port, timeout=10.0: ssh)
    uart = FakeUart()
    changes: list[tuple[str, str]] = []
    runner = HybridRunner(uart, on_change=lambda c, why: changes.append((c, why)))  # type: ignore[arg-type]
    yield runner, ssh, uart, changes
    runner.close()


def test_uart_only_until_ssh_is_configured(setup):
    runner, ssh, uart, _ = setup
    assert runner.run("uname").stdout == "via-uart"
    assert runner.channel == UART and ssh.connects == 0


def test_commands_go_over_one_persistent_ssh_shell(setup):
    runner, ssh, uart, changes = setup
    runner.configure_ssh("192.168.100.29", 2222)
    assert runner.probe() and runner.channel == SSH
    assert changes == [(SSH, "connected to root@local:2222")]
    r = runner.run("echo hello; echo oops >&2; false")
    assert r.stdout == "hello\noops" and r.exit_code == 1  # stderr merged, like the console
    runner.run("cd /; X=42")
    assert runner.run('echo "$(pwd) $X"').stdout == "/ 42"  # same shell: state persists
    lines: list[str] = []
    r = runner.run_streaming("printf 'a\\nb\\n'", lambda batch: lines.extend(batch))
    assert lines == ["a", "b"] and r.exit_code == 0
    assert uart.commands == [] and ssh.connects == 1
    assert runner.describe() == "SSH root@local:2222"


def test_falls_back_to_uart_and_retries_ssh_later(setup, monkeypatch):
    runner, ssh, uart, changes = setup
    ssh.up = False
    runner.configure_ssh("192.168.100.29", 2222)
    assert runner.run("uname").stdout == "via-uart"
    assert runner.channel == UART and "Connection refused" in runner.last_error
    assert "unavailable" in runner.describe()
    runner.run("uname")
    assert ssh.connects == 1  # no new attempt within PROBE_INTERVAL

    ssh.up = True  # Dropbear started
    assert runner.probe() and runner.channel == SSH
    assert runner.run("echo $((6*7))").stdout == "42"
    assert [c for c, _ in changes] == [SSH]


def test_dropped_session_reconnects_or_falls_back(setup):
    runner, ssh, uart, changes = setup
    runner.configure_ssh("nac", 2222)
    runner.probe()
    runner._ssh_runner.transport._proc.kill()  # the network went away / NAC rebooted
    time.sleep(0.3)
    assert runner.run("echo back").stdout == "back" and ssh.connects == 2  # straight back on SSH

    runner._ssh_runner.transport._proc.kill()
    time.sleep(0.3)
    ssh.up = False
    assert runner.run("uname").stdout == "via-uart"
    assert [c for c, _ in changes] == [SSH, UART]


def test_a_command_that_times_out_is_not_repeated_on_the_uart(setup):
    runner, ssh, uart, _ = setup
    runner.configure_ssh("nac", 2222)
    runner.probe()
    r = runner.run("sleep 5", timeout=0.5)
    assert r.timed_out and uart.commands == []
    # The session was dropped to stop the command; the next one gets a new one
    assert runner.run("echo ok").stdout == "ok" and ssh.connects == 2


def test_command_that_could_not_be_sent_runs_on_the_uart(setup, monkeypatch):
    runner, ssh, uart, _ = setup
    runner.configure_ssh("nac", 2222)
    runner.probe()

    def broken(data):
        raise ConnectionError("SSH session closed: broken pipe")

    monkeypatch.setattr(runner._ssh_runner.transport, "write", broken)
    assert runner.run("uname").stdout == "via-uart" and uart.commands == ["uname"]
    assert "broken pipe" in runner.last_error


def test_background_command_over_ssh_does_not_hold_the_session(setup):
    runner, ssh, uart, _ = setup
    runner.configure_ssh("nac", 2222)
    runner.probe()
    start = time.monotonic()
    r = runner.run_background("sleep 30", timeout=5.0)
    pid = r.stdout.strip()
    assert pid.isdigit() and time.monotonic() - start < 3
    assert runner.run("echo next").stdout == "next"
    runner.run(f"kill {pid}")


def test_detach_command():
    assert detach_command("busybox nc -l -p 9001 > /tmp/f.part") == \
        "</dev/null >/dev/null 2>&1 busybox nc -l -p 9001 > /tmp/f.part & echo $!"
    assert detach_command("cd /tmp && nc -l") == "{ cd /tmp && nc -l; } </dev/null >/dev/null 2>&1 & echo $!"


def test_ssh_shell_transport_reads_and_closes():
    t = SshShellTransport(LocalSsh())  # type: ignore[arg-type]
    t.open()
    t.write(b"echo one; echo two\n")
    assert t.read_until(b"two", timeout=5).endswith(b"one\ntwo")
    t.interrupt()  # no tty: ends the session
    assert not t.is_open()


def test_manager_runs_firewall_and_dropbear_actions_on_the_console():
    from nac_manager.actions.registry import get_action_class
    from nac_manager.app import NACManager
    from nac_manager.config import AppConfig
    from nac_manager.transports.serial_uart import MockTransport

    m = NACManager(AppConfig())
    m.connect(transport=MockTransport())
    try:
        assert isinstance(m.runner, HybridRunner)
        for aid in ("fw_add_port", "fw_remove_port", "svc_dropbear"):
            assert m._runner_for(get_action_class(aid)) is m.runner.uart
        assert m._runner_for(get_action_class("fw_list")) is m.runner
        m.config.network.use_ssh = False
        assert m.setup_ssh() is False and m.runner.ssh_target == ""
    finally:
        m.disconnect()


def test_upload_goes_over_ssh_only_while_it_works(setup, tmp_path):
    runner, ssh, uart, _ = setup
    target = (tmp_path / "f.txt").as_posix()
    assert runner.upload(target, b"x\n") is False  # SSH not set up
    runner.configure_ssh("nac", 2222)
    runner.probe()
    assert runner.upload(target, b"hello\n") and (tmp_path / "f.txt").read_bytes() == b"hello\n"
    ssh.up = False
    runner._ssh_runner.transport.close()
    assert runner.upload(target, b"x\n") is False


def test_manager_connects_over_ssh_alone_and_checks_permanent_ssh(monkeypatch, tmp_path):
    from nac_manager.app import NACManager
    from nac_manager.config import AppConfig

    ssh = LocalSsh()
    monkeypatch.setattr(hybrid_runner, "NacSsh", lambda host, port, timeout=10.0: ssh)
    cfg = AppConfig()
    cfg.journal.path = str(tmp_path / "j.db")
    m = NACManager(cfg)
    states = []
    m.set_state_callback(lambda: states.append(m.permanent_ssh))
    assert m.connect_ssh("192.168.100.29", 2222)
    try:
        assert m.connected and m.ssh_only and m.connection_label() == "SSH root@local:2222"
        assert m.setup_ssh()  # SSH-only: keeps the chosen address
        st = m.refresh_permanent_ssh()  # nothing installed in this local "NAC"
        assert st is not None and not st.installed and states == [st]
        assert m.task_state() == {"permanent_ssh": False}
    finally:
        m.disconnect()
    assert not m.connected and m.permanent_ssh is None

    ssh.up = False
    assert not m.connect_ssh("192.168.100.29", 2222) and not m.connected
