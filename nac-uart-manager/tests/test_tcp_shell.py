"""A bare shell the NAC serves on a TCP port: a fake `nc -llp31337 -e/bin/sh`
with a real local sh behind each connection."""

from __future__ import annotations

import socket
import subprocess
import sys
import threading
import time

import pytest

from nac_manager.app import NACManager
from nac_manager.config import AppConfig, load_config
from nac_manager.relay_log import RelayLog
from nac_manager.shell.command_runner import CommandRunner
from nac_manager.transports.tcp_shell import TcpShellTransport, parse_shell_address

from .test_ws_shell import SH, wait_until


class FakeNcShell:
    """Like `nc -llp<port> -e/bin/sh`: a new bare sh for every connection,
    with the socket as its input and output."""

    def __init__(self) -> None:
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.address = f"127.0.0.1:{self.sock.getsockname()[1]}"
        self.conns: list[socket.socket] = []
        self.shells: list[subprocess.Popen] = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            sh = subprocess.Popen([SH], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  bufsize=0)
            self.conns.append(conn)
            self.shells.append(sh)
            threading.Thread(target=self._to_shell, args=(conn, sh), daemon=True).start()
            threading.Thread(target=self._from_shell, args=(conn, sh), daemon=True).start()

    @staticmethod
    def _to_shell(conn: socket.socket, sh: subprocess.Popen) -> None:
        try:
            while (data := conn.recv(4096)):
                sh.stdin.write(data)
        except OSError:
            pass
        try:
            sh.stdin.close()
        except OSError:
            pass

    @staticmethod
    def _from_shell(conn: socket.socket, sh: subprocess.Popen) -> None:
        while (data := sh.stdout.read(512)):
            try:
                conn.sendall(data)
            except OSError:
                break
        try:
            conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        conn.close()

    def drop(self) -> None:
        """Cut the last connection, as a lost Wi-Fi or a NAC reboot would."""
        self.conns[-1].shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        self.sock.close()
        for sh in self.shells:
            sh.kill()
            sh.wait()


@pytest.fixture
def nc():
    if not SH:
        pytest.skip("no POSIX sh")
    server = FakeNcShell()
    yield server
    server.close()


@pytest.fixture
def manager(tmp_path):
    cfg = AppConfig()
    cfg.journal.path = str(tmp_path / "j.db")
    cfg.network.use_ssh = False
    cfg.relay.log_dir = str(tmp_path / "logs")
    m = NACManager(cfg)
    m.open_journal()
    yield m
    m.disconnect()
    m.close_journal()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_shell_addresses():
    assert parse_shell_address("192.168.4.2:31337") == ("192.168.4.2", 31337)
    assert parse_shell_address(" 192.168.4.2 ") == ("192.168.4.2", 31337)
    assert parse_shell_address("tcp://nac.local:23") == ("nac.local", 23)
    assert parse_shell_address("[::1]:5000") == ("::1", 5000)
    for bad in ("", ":31337", "192.168.4.2:x", "192.168.4.2:0", "192.168.4.2:70000", "ws://192.168.4.2/x",
                "a b:1"):
        with pytest.raises(ValueError):
            parse_shell_address(bad)


def test_commands_over_tcp(nc):
    t = TcpShellTransport(nc.address)
    t.open()
    runner = CommandRunner(t)
    assert runner.sync_prompt()
    r = runner.run("echo hello; (exit 3)")
    assert (r.stdout, r.exit_code) == ("hello", 3)
    long = "x" * 3000  # more than the relay takes
    assert runner.run(f"echo {long}").stdout == long
    lines: list[str] = []
    r = runner.run_streaming("i=0; while [ $i -lt 3000 ]; do echo line$i; i=$((i+1)); done", lines.extend)
    assert r.exit_code == 0 and lines == [f"line{i}" for i in range(3000)]
    with pytest.raises(ValueError, match="too long"):
        runner.run("echo " + "x" * 4000)
    assert t.url == nc.address
    t.close()
    assert not t.is_open()


def test_lost_connection_is_reported_once_and_close_is_not(nc):
    lost: list[str] = []
    t = TcpShellTransport(nc.address, on_lost=lost.append)
    t.open()
    assert wait_until(lambda: nc.conns)
    t.close()
    time.sleep(0.2)
    assert lost == []

    t.open()
    assert wait_until(lambda: len(nc.conns) == 2)
    nc.drop()
    assert wait_until(lambda: lost)
    assert len(lost) == 1 and not t.is_open()
    for use in (lambda: t.write(b"x"), lambda: t.read(timeout=5), lambda: t.read_until(b"x", timeout=5)):
        with pytest.raises(ConnectionError, match="TCP shell connection lost"):
            use()


def test_manager_connects_drops_and_reconnects(nc, manager):
    states: list[bool] = []
    manager.set_state_callback(lambda: states.append(manager.connected))
    assert manager.connect_tcp_shell(nc.address)
    assert manager.connected and not manager.ssh_only
    assert manager.connection_label() == nc.address
    assert manager.channel_description() == manager.channel_name == "TCP shell"
    assert manager.runner.run("cd /; X=5").exit_code == 0
    assert manager.runner.run("pwd; echo $X").stdout == "/\n5"
    assert manager.runner.run("cat", timeout=5).exit_code == 0  # empty input, not our next command

    nc.drop()
    assert wait_until(lambda: states)
    assert states == [False]
    assert manager.connect_tcp_shell(nc.address)
    assert manager.runner.run("echo again; echo ${X:-fresh}").stdout == "again\nfresh"  # its own shell


def test_a_command_that_times_out_does_not_spoil_the_next(nc, manager):
    assert manager.connect_tcp_shell(nc.address)
    run = manager.runner.run
    assert run("sleep 2; echo slow", timeout=0.5).timed_out
    r = run("echo next", timeout=10)
    assert (r.stdout, r.exit_code) == ("next", 0)


def test_nothing_listening(manager, tmp_path):
    logs: list[str] = []
    manager.set_log_callback(lambda msg, level: logs.append(msg))
    assert not manager.connect_tcp_shell(f"127.0.0.1:{free_port()}")
    assert not manager.connected
    assert "Connection failed" in logs[-1]
    (path,) = (tmp_path / "logs").glob("tcp-*.log")
    assert "connect failed" in path.read_text(encoding="utf-8")


def test_traffic_log(nc, manager, tmp_path):
    assert manager.connect_tcp_shell(nc.address)
    nc.drop()
    (path,) = (tmp_path / "logs").glob("tcp-*.log")
    assert wait_until(lambda: "connection lost" in path.read_text(encoding="utf-8"))
    log = path.read_text(encoding="utf-8")
    for part in ("connecting to", "connected from", "TX data", "RX data", r"exec 2>&1\n",
                 "manager: Shell synchronized"):
        assert part in log, part


def test_log_prefix(tmp_path):
    log = RelayLog(tmp_path, prefix="tcp")
    log.note("x")
    log.close()
    assert log.path.name.startswith("tcp-")


def test_tcp_shell_in_config(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text('[tcp_shell]\naddress = "10.0.0.2:23"\n')
    assert load_config(path).tcp_shell.address == "10.0.0.2:23"
    assert load_config(None).tcp_shell.address == "192.168.4.2:31337"


def test_cli_takes_a_shell(monkeypatch, tmp_path, capsys):
    from nac_manager import __main__ as cli
    addresses: list[str] = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(NACManager, "connect_tcp_shell", lambda self, a: addresses.append(a) or False)
    monkeypatch.setattr(sys, "argv", ["nac-manager", "action", "run", "x", "--shell", "10.0.0.2:23"])
    with pytest.raises(SystemExit):
        cli.main()
    assert addresses == ["10.0.0.2:23"]
    assert "Connection failed" in capsys.readouterr().err


async def test_dashboard_connects_over_tcp(nc, tmp_path, monkeypatch):
    import nac_manager.tui.dashboard as dash
    from nac_manager.tui.app import NACManagerApp
    from textual.widgets import Button, Input, Static

    saved: list[str] = []
    monkeypatch.setattr(dash, "get_last_tcp_shell", lambda: "")
    monkeypatch.setattr(dash, "set_last_tcp_shell", saved.append)
    monkeypatch.setattr(NACManager, "discover_device", lambda self: None)
    cfg = AppConfig()
    cfg.relay.log_dir = ""
    cfg.journal.path = str(tmp_path / "j.db")
    app = NACManagerApp(cfg)
    async with app.run_test(size=(120, 40)) as pilot:
        address = app.query_one("#tcp-shell-input", Input)
        status = app.query_one("#connection-status", Static)
        button = app.query_one("#btn-connect-tcp-shell", Button)
        assert address.value == "192.168.4.2:31337"

        async def until(condition) -> bool:
            for _ in range(200):
                if condition():
                    return True
                await pilot.pause(0.05)
            return False

        address.value = nc.address
        await pilot.click("#btn-connect-tcp-shell")
        assert await until(lambda: not app.query_one("#btn-disconnect", Button).disabled)
        assert nc.address in str(status.render())
        assert saved == [nc.address]
        assert "commands via TCP shell" in app.sub_title
        assert button.disabled and app.query_one("#btn-connect-relay", Button).disabled

        nc.drop()  # noticed without running a command
        assert await until(lambda: "Disconnected" in str(status.render()))
        assert not button.disabled
