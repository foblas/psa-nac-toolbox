"""The NAC's shell over a WebSocket relay: a fake relay with a real local sh
behind it."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import shutil
import socket
import subprocess
import sys
import threading
import time

import pytest

from nac_manager.app import NACManager
from nac_manager.config import AppConfig, load_config
from nac_manager.relay_log import RelayLog
from nac_manager.relay_test import run_relay_test
from nac_manager.shell.command_runner import CommandRunner
from nac_manager.transports.ws_shell import WsShellTransport, parse_relay_url

from .test_bridge import _frame

SH = shutil.which("sh")


class FakeRelay:
    """Like the ESP32's: one bare `sh` on a socket (no echo, no prompt), kept
    from one WebSocket client to the next. Without a shell (the NAC isn't
    connected) it accepts clients all the same and drops what they send."""

    def __init__(self, refuse: bool = False, nac: bool = True) -> None:
        self.refuse = refuse
        self.path = ""
        self.opcodes: set[int] = set()
        self.conn: socket.socket | None = None
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.url = f"ws://127.0.0.1:{self.sock.getsockname()[1]}/ws/shell"
        self._lock = threading.Lock()
        self.sh: subprocess.Popen | None = None
        if nac:
            self.connect_nac()
        threading.Thread(target=self._accept, daemon=True).start()

    def connect_nac(self) -> None:
        self.sh = subprocess.Popen([SH], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   bufsize=0)
        threading.Thread(target=self._output, args=(self.sh,), daemon=True).start()

    def _output(self, sh: subprocess.Popen) -> None:
        while (data := sh.stdout.read(512)):
            try:
                self.send(data)
            except (OSError, AttributeError):
                pass  # no client: lost, as on the ESP32

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def send(self, data: bytes, opcode: int = 2) -> None:
        with self._lock:
            self.conn.sendall(_frame(opcode, data))

    def _serve(self, conn: socket.socket) -> None:
        stream = conn.makefile("rb")
        headers = {}
        self.path = stream.readline().split()[1].decode()
        while (line := stream.readline().strip()):
            name, value = line.split(b": ", 1)
            headers[name.lower()] = value
        if self.refuse:
            conn.sendall(b"HTTP/1.1 404 Not Found\r\n\r\n")
            stream.close()
            conn.close()
            return
        accept = base64.b64encode(hashlib.sha1(
            headers[b"sec-websocket-key"] + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
        conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                     b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
        self.conn = conn
        try:
            while True:
                head = stream.read(2)
                if len(head) < 2:
                    break
                n = head[1] & 0x7F
                if n == 126:
                    n = int.from_bytes(stream.read(2), "big")
                mask = stream.read(4)
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(stream.read(n)))
                opcode = head[0] & 0x0F
                if opcode == 8:
                    break
                if opcode == 9:
                    with self._lock:
                        conn.sendall(_frame(10, data))
                    continue
                self.opcodes.add(opcode)
                if self.sh:
                    self.sh.stdin.write(data)
        except OSError:
            pass
        finally:
            stream.close()
            conn.close()

    def drop(self) -> None:
        """Cut the connection without a WebSocket close."""
        self.conn.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        self.sock.close()
        if self.sh:
            self.sh.kill()
            self.sh.wait()


@pytest.fixture
def relay():
    if not SH:
        pytest.skip("no POSIX sh")
    r = FakeRelay()
    yield r
    r.close()


def wait_until(condition, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.02)
    return bool(condition())


def test_relay_addresses():
    assert parse_relay_url("ws://192.168.4.1/ws/shell") == ("192.168.4.1", 80, "/ws/shell")
    assert parse_relay_url(" 192.168.4.1 ") == ("192.168.4.1", 80, "/ws/shell")
    assert parse_relay_url("relay.local:8080/tty?id=1") == ("relay.local", 8080, "/tty?id=1")
    for bad in ("", "ws://", "wss://192.168.4.1/ws/shell", "http://192.168.4.1", "ws://h/a b", "ws://h:99999/"):
        with pytest.raises(ValueError):
            parse_relay_url(bad)


def test_commands_over_the_relay(relay):
    t = WsShellTransport(relay.url)
    t.open()
    runner = CommandRunner(t)
    assert runner.sync_prompt()
    r = runner.run("echo hello; (exit 3)")
    assert (r.stdout, r.exit_code) == ("hello", 3)
    # a command near the line limit (16-bit frame length), and a long output
    long = "x" * 700
    assert runner.run(f"echo {long}").stdout == long
    lines: list[str] = []
    r = runner.run_streaming("i=0; while [ $i -lt 3000 ]; do echo line$i; i=$((i+1)); done", lines.extend)
    assert r.exit_code == 0 and lines == [f"line{i}" for i in range(3000)]
    with pytest.raises(ValueError, match="too long"):
        runner.run("echo " + "x" * 1400)
    assert relay.path == "/ws/shell"
    assert relay.opcodes == {2}  # binary messages only
    t.close()
    assert not t.is_open()


def test_bytes_pass_unchanged(relay):
    t = WsShellTransport(relay.url)
    t.open()
    assert wait_until(lambda: relay.conn)
    every = bytes(range(256))
    relay.send(every[:200])
    relay.send(every[200:])
    assert t.read_until(b"\xff", timeout=5) == every
    relay.send(b"abcdef")
    assert t.read(2, timeout=5) == b"ab"
    assert t.read_until(b"e", timeout=5) == b"cde"
    assert t.read(10, timeout=5) == b"f"
    assert t.read(10, timeout=0.05) == b""
    t.close()


def test_lost_connection_is_reported_once_and_close_is_not(relay):
    lost: list[str] = []
    t = WsShellTransport(relay.url, on_lost=lost.append)
    t.open()
    assert wait_until(lambda: relay.conn)
    t.close()
    time.sleep(0.2)
    assert lost == []

    relay.conn = None
    t.open()
    assert wait_until(lambda: relay.conn)
    relay.drop()
    assert wait_until(lambda: lost)
    assert len(lost) == 1 and not t.is_open()
    for use in (lambda: t.write(b"x"), lambda: t.read(timeout=5), lambda: t.read_until(b"x", timeout=5)):
        with pytest.raises(ConnectionError, match="lost"):
            use()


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


def test_manager_connects_drops_and_reconnects(relay, manager):
    states: list[bool] = []
    manager.set_state_callback(lambda: states.append(manager.connected))
    assert manager.connect_relay(relay.url)
    assert manager.connected and not manager.ssh_only
    assert manager.connection_label() == relay.url
    assert manager.channel_description() == manager.channel_name == "relay"
    assert manager.runner.run("echo $((6*7))").stdout == "42"

    relay.drop()
    assert wait_until(lambda: states)
    assert states == [False]
    assert manager.connect_relay(relay.url)
    assert manager.runner.run("echo again").stdout == "again"


def test_relay_without_the_nac_is_not_connected(manager):
    relay = FakeRelay(nac=False)
    logs: list[str] = []
    manager.set_log_callback(lambda msg, level: logs.append(msg))
    assert not manager.connect_relay(relay.url)
    assert not manager.connected
    assert any("no shell on the NAC answers" in msg for msg in logs)
    relay.close()


def test_shell_that_connects_a_little_later(manager):
    relay = FakeRelay(nac=False)
    timer = threading.Timer(1.0, relay.connect_nac)
    timer.start()
    assert manager.connect_relay(relay.url)
    assert manager.runner.run("echo hi").stdout == "hi"
    relay.close()


def test_a_command_that_times_out_does_not_spoil_the_next(relay, manager):
    assert manager.connect_relay(relay.url)
    run = manager.runner.run
    assert run("sleep 2; echo slow", timeout=0.5).timed_out
    r = run("echo next", timeout=10)
    assert (r.stdout, r.exit_code) == ("next", 0)


def test_bare_shell_framing(relay, manager):
    """Commands can't eat the ones after them, and keep the shell's state."""
    assert manager.connect_relay(relay.url)
    run = manager.runner.run
    assert run("cat", timeout=5).exit_code == 0  # its input is empty, not our next command
    assert run("cd /; X=5").exit_code == 0
    assert run("pwd; echo $X  # a comment").stdout == "/\n5"
    assert "not found" in run("nac_no_such_command").stdout  # stderr too
    r = manager.runner.run_background("sleep 1; echo noise")
    assert r.stdout.isdigit()
    time.sleep(1.3)
    assert run("echo clean").stdout == "clean"


def test_refused_relay(manager):
    logs: list[str] = []
    manager.set_log_callback(lambda msg, level: logs.append(msg))
    assert not manager.connect_relay(FakeRelay(refuse=True).url)
    assert not manager.connected
    assert "404" in logs[-1]


def read_log(folder) -> str:
    (path,) = folder.glob("relay-*.log")
    return path.read_text(encoding="utf-8")


def test_traffic_log(relay, manager, tmp_path):
    assert manager.connect_relay(relay.url)
    relay.drop()
    assert wait_until(lambda: "connection lost" in read_log(tmp_path / "logs"))
    log = read_log(tmp_path / "logs")
    for part in ("TX handshake", "RX handshake", "101 Switching Protocols", "TX binary", "RX binary",
                 r"exec 2>&1\n", "manager: Shell synchronized"):
        assert part in log, part


def test_log_of_a_refused_relay_and_without_a_folder(manager, tmp_path):
    assert not manager.connect_relay(FakeRelay(refuse=True).url)
    assert "404 Not Found" in read_log(tmp_path / "logs")
    blocked = tmp_path / "file"
    blocked.touch()
    log = RelayLog(blocked)  # not a folder: no log, no error
    log("TX", "binary", b"x")
    log.close()


def test_log_shows_a_frame_that_never_completes(relay, tmp_path):
    t = WsShellTransport(relay.url, log=RelayLog(tmp_path))
    t.open()
    assert wait_until(lambda: relay.conn)
    relay.conn.sendall(b"\x82\x50only this")
    assert wait_until(lambda: "binary: header announcing 80 bytes" in read_log(tmp_path))
    t.close()


def test_relay_test_command(relay, tmp_path):
    out: list[str] = []
    assert run_relay_test(relay.url, str(tmp_path), out.append, wait=0.5)
    text = "\n".join(out)
    assert "can use this relay" in text
    assert r"as a binary message: b'relay42\n'" in text and r"as a text message: b'relay42\n'" in text
    assert "2000 of 2000 lines, complete" in text and "20 of 20 arrived" in text
    assert "RX handshake" in read_log(tmp_path) and "TX ping" in read_log(tmp_path)
    assert str(tmp_path) in out[-1]


def test_relay_test_without_the_nac(tmp_path):
    relay = FakeRelay(nac=False)
    out: list[str] = []
    assert not run_relay_test(relay.url, str(tmp_path), out.append, wait=0.1, sync_timeout=0.5)
    text = "\n".join(out)
    assert "as a binary message: nothing came back" in text
    assert "no answer from a shell" in text and "can NOT use" in text
    assert "RX pong, 3 bytes: b'nac'" in read_log(tmp_path)  # the relay itself is alive
    relay.close()


def test_relay_in_config(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text('[relay]\nurl = "ws://10.0.0.1/tty"\n')
    assert load_config(path).relay.url == "ws://10.0.0.1/tty"
    assert load_config(None).relay.url == "ws://192.168.4.1/ws/shell"


def test_cli_takes_a_relay(monkeypatch, tmp_path, capsys):
    from nac_manager import __main__ as cli
    urls: list[str] = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(NACManager, "connect_relay", lambda self, url: urls.append(url) or False)
    monkeypatch.setattr(sys, "argv", ["nac-manager", "action", "run", "x", "--relay", "ws://10.0.0.1/tty"])
    with pytest.raises(SystemExit):
        cli.main()
    assert urls == ["ws://10.0.0.1/tty"]
    assert "Connection failed" in capsys.readouterr().err


async def test_ssh_checkbox_switches_while_connected(relay, tmp_path, monkeypatch):
    """The "SSH" is a second local sh."""
    import nac_manager.tui.dashboard as dash
    from nac_manager.nac_ssh import NacSsh
    from nac_manager.tui.app import NACManagerApp
    from textual.widgets import Checkbox, Static

    saved: list[bool] = []
    monkeypatch.setattr(dash, "get_use_ssh", lambda default: False)
    monkeypatch.setattr(dash, "set_use_ssh", saved.append)
    monkeypatch.setattr(NacSsh, "argv", lambda self, command: [SH, "-c", command])
    cfg = AppConfig()
    cfg.relay.log_dir = ""
    cfg.network.nac_ip = "192.168.4.2"
    cfg.journal.path = str(tmp_path / "j.db")
    app = NACManagerApp(cfg)
    async with app.run_test(size=(120, 40)) as pilot:
        async def until(condition) -> bool:
            for _ in range(200):
                if condition():
                    return True
                await pilot.pause(0.05)
            return False

        box = app.query_one("#use-ssh", Checkbox)
        shown = app.query_one("#channel-status", Static)
        manager = app.manager
        assert not box.value
        assert await asyncio.to_thread(manager.connect_relay, relay.url)
        assert not await asyncio.to_thread(manager.setup_ssh)  # as after the discovery
        assert manager.channel_name == "relay"

        assert await pilot.click("#use-ssh")
        assert await until(lambda: manager.channel_name == "SSH" and "SSH" in str(shown.render()))
        assert await pilot.click("#use-ssh")
        assert await until(lambda: manager.channel_name == "relay" and "relay" in str(shown.render()))
        r = await asyncio.to_thread(manager.runner.run, "echo still here")
        assert r.stdout == "still here" and manager.channel_name == "relay"
        assert saved == [True, False]


async def test_dashboard_connects_over_the_relay(relay, tmp_path, monkeypatch):
    import nac_manager.tui.dashboard as dash
    from nac_manager.tui.app import NACManagerApp
    from textual.widgets import Button, Input, Static

    saved: list[str] = []
    monkeypatch.setattr(dash, "get_last_relay", lambda: "")
    monkeypatch.setattr(dash, "set_last_relay", saved.append)
    monkeypatch.setattr(NACManager, "discover_device", lambda self: None)
    cfg = AppConfig()
    cfg.relay.log_dir = str(tmp_path / "logs")
    cfg.journal.path = str(tmp_path / "j.db")
    app = NACManagerApp(cfg)
    async with app.run_test(size=(120, 40)) as pilot:
        url = app.query_one("#relay-url-input", Input)
        status = app.query_one("#connection-status", Static)
        button = app.query_one("#btn-connect-relay", Button)
        assert url.value == "ws://192.168.4.1/ws/shell"

        async def until(condition) -> bool:
            for _ in range(200):
                if condition():
                    return True
                await pilot.pause(0.05)
            return False

        url.value = "wss://192.168.4.1/ws/shell"
        assert await pilot.click("#btn-connect-relay")
        assert await until(lambda: "failed" in str(status.render()) and not button.disabled)

        url.value = relay.url
        await pilot.click("#btn-connect-relay")
        assert await until(lambda: not app.query_one("#btn-disconnect", Button).disabled)
        assert relay.url in str(status.render())
        assert saved == [relay.url]
        assert "commands via relay" in app.sub_title
        assert button.disabled and app.query_one("#btn-connect-ssh", Button).disabled

        relay.drop()  # noticed without running a command
        assert await until(lambda: "Disconnected" in str(status.render()))
        assert not button.disabled
