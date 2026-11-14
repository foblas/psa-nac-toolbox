"""Tests for the UART command runner."""

from __future__ import annotations

import re
import time
import threading

from nac_manager.shell.command_runner import CommandRunner, strip_ansi
from nac_manager.transports.serial_uart import MockTransport

# Nonces as they appear in the framed command line (markers are built from
# printf format arguments so they never appear literally in the echo).
START_RE = r"__NACSTART_%s__\\n' ([a-f0-9]+)"
END_RE = r"__NACEND_%s___%d\\n' ([a-f0-9]+)"
SYNC_RE = r"printf 'SYNC_%s\\n' ([a-f0-9]+)"


class FakeConsole:
    """Simulates a NAC serial console that echoes input, like a real tty.

    state: "shell", "login", "password" or "dead" (echoes but never answers).
    """

    PROMPT = "root@imx6x-std:~# "

    def __init__(self, transport: MockTransport, state: str = "shell") -> None:
        self.transport = transport
        self.state = state
        self.lines: list[str] = []
        self._buf = ""
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def __enter__(self) -> "FakeConsole":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        self._thread.join()

    def _out(self, text: str) -> None:
        self.transport.inject(text.replace("\n", "\r\n").encode())

    def _loop(self) -> None:
        while not self._stop.is_set():
            time.sleep(0.01)
            while self.transport.written:
                self._buf += self.transport.written.pop(0).decode(errors="replace")
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                self.lines.append(line)
                if self.state != "password":
                    self._out(line + "\n")  # tty echo
                self._handle(line)

    def _handle(self, line: str) -> None:
        if self.state == "dead":
            return
        if self.state == "login":
            if line == "root":
                self.state = "shell"
                self._out(self.PROMPT)
            else:
                self.state = "password"
                self._out("Password: ")
            return
        if self.state == "password":
            self.state = "login"
            self._out("\nLogin incorrect\nimx6x-std login: ")
            return
        # shell
        m = re.search(SYNC_RE, line)
        if m:
            self._out(f"SYNC_{m.group(1)}\n")
        s, e = re.search(START_RE, line), re.search(END_RE, line)
        if s and e:
            self._out(f"__NACSTART_{s.group(1)}__\nLinux imx6x-std 3.10.53 armv7l\n\n__NACEND_{e.group(1)}___0\n")
        self._out(self.PROMPT)


class TestEchoingConsole:
    def _setup(self):
        transport = MockTransport()
        transport.open()
        return CommandRunner(transport), transport

    def test_sync_at_shell(self):
        runner, transport = self._setup()
        with FakeConsole(transport, "shell") as console:
            assert runner.sync_prompt(timeout=2.0) is True
        assert "root" not in console.lines

    def test_sync_at_login_prompt_logs_in(self):
        runner, transport = self._setup()
        with FakeConsole(transport, "login") as console:
            assert runner.sync_prompt(timeout=2.0) is True
            assert console.state == "shell"
        assert "root" in console.lines
        # The sync probe must not have been typed in as a username
        assert not any("SYNC" in l for l in console.lines[: console.lines.index("root")])

    def test_sync_at_password_prompt_recovers(self):
        runner, transport = self._setup()
        with FakeConsole(transport, "password") as console:
            assert runner.sync_prompt(timeout=2.0) is True
            assert console.state == "shell"

    def test_echo_alone_is_not_a_sync(self):
        runner, transport = self._setup()
        with FakeConsole(transport, "dead"):
            assert runner.sync_prompt(timeout=0.5) is False

    def test_run_ignores_echoed_command_line(self):
        runner, transport = self._setup()
        with FakeConsole(transport, "shell"):
            result = runner.run("uname -a", timeout=3.0)
        assert result.exit_code == 0
        assert result.stdout == "Linux imx6x-std 3.10.53 armv7l"


def test_strip_ansi():
    raw = b"\x1b[32mHello\x1b[0m World"
    assert strip_ansi(raw) == b"Hello World"


def test_strip_ansi_empty():
    assert strip_ansi(b"plain text") == b"plain text"


class TestCommandRunner:
    def _setup_runner(self):
        transport = MockTransport()
        transport.open()
        runner = CommandRunner(transport)
        return runner, transport

    def test_run_command_success(self):
        runner, transport = self._setup_runner()

        def respond():
            time.sleep(0.05)
            # Read what was written to find the markers
            if transport.written:
                written = transport.written[-1].decode()
                start_m = re.search(START_RE, written)
                end_m = re.search(END_RE, written)
                if start_m and end_m:
                    nonce_s = start_m.group(1)
                    nonce_e = end_m.group(1)
                    response = (
                        f"printf '__NACSTART_%s__\\n' {nonce_s}; uname -a; "
                        f"__nac_rc=$?; printf '\\n__NACEND_%s___%d\\n' {nonce_e} \"$__nac_rc\"\n"
                        f"__NACSTART_{nonce_s}__\n"
                        f"Linux imx6x-std 3.10.53 armv7l\n"
                        f"__NACEND_{nonce_e}___0\n"
                        f"root@host:~# "
                    )
                    transport.inject(response.encode())

        t = threading.Thread(target=respond)
        t.start()
        result = runner.run("uname -a", timeout=3.0)
        t.join()

        assert result.exit_code == 0
        assert "Linux" in result.stdout
        assert result.success is True
        assert result.timed_out is False

    def test_run_command_failure(self):
        runner, transport = self._setup_runner()

        def respond():
            time.sleep(0.05)
            if transport.written:
                written = transport.written[-1].decode()
                start_m = re.search(START_RE, written)
                end_m = re.search(END_RE, written)
                if start_m and end_m:
                    nonce_s = start_m.group(1)
                    nonce_e = end_m.group(1)
                    response = (
                        f"__NACSTART_{nonce_s}__\n"
                        f"ls: /nonexistent: No such file or directory\n"
                        f"__NACEND_{nonce_e}___1\n"
                    )
                    transport.inject(response.encode())

        t = threading.Thread(target=respond)
        t.start()
        result = runner.run("ls /nonexistent", timeout=3.0)
        t.join()

        assert result.exit_code == 1
        assert result.success is False

    def test_run_command_timeout(self):
        runner, transport = self._setup_runner()
        # Don't inject any response — should timeout
        result = runner.run("sleep 100", timeout=0.5)
        assert result.timed_out is True

    def test_noisy_output(self):
        """Test handling of ANSI codes and kernel messages mixed in."""
        runner, transport = self._setup_runner()

        def respond():
            time.sleep(0.05)
            if transport.written:
                written = transport.written[-1].decode()
                start_m = re.search(START_RE, written)
                end_m = re.search(END_RE, written)
                if start_m and end_m:
                    nonce_s = start_m.group(1)
                    nonce_e = end_m.group(1)
                    response = (
                        f"__NACSTART_{nonce_s}__\n"
                        f"\x1b[32mcolored output\x1b[0m\n"
                        f"[  123.456] kernel: some message\n"
                        f"real data here\n"
                        f"__NACEND_{nonce_e}___0\n"
                    )
                    transport.inject(response.encode())

        t = threading.Thread(target=respond)
        t.start()
        result = runner.run("test_cmd", timeout=3.0)
        t.join()

        assert result.exit_code == 0
        assert "real data here" in result.stdout

    def test_crlf_handling(self):
        runner, transport = self._setup_runner()

        def respond():
            time.sleep(0.05)
            if transport.written:
                written = transport.written[-1].decode()
                start_m = re.search(START_RE, written)
                end_m = re.search(END_RE, written)
                if start_m and end_m:
                    nonce_s = start_m.group(1)
                    nonce_e = end_m.group(1)
                    response = (
                        f"__NACSTART_{nonce_s}__\r\n"
                        f"line1\r\n"
                        f"line2\r\n"
                        f"__NACEND_{nonce_e}___0\r\n"
                    )
                    transport.inject(response.encode())

        t = threading.Thread(target=respond)
        t.start()
        result = runner.run("test", timeout=3.0)
        t.join()

        assert result.exit_code == 0


class TestMockTransport:
    def test_open_close(self):
        t = MockTransport()
        assert t.is_open() is False
        t.open()
        assert t.is_open() is True
        t.close()
        assert t.is_open() is False

    def test_read_write(self):
        t = MockTransport()
        t.open()
        t.inject(b"hello")
        assert t.read(5) == b"hello"

    def test_read_until(self):
        t = MockTransport()
        t.open()
        t.inject(b"data_MARKER_more")
        result = t.read_until(b"MARKER", timeout=1.0)
        assert b"MARKER" in result

    def test_write_not_open(self):
        t = MockTransport()
        try:
            t.write(b"test")
            assert False, "Should raise"
        except ConnectionError:
            pass
