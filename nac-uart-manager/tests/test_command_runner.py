"""Tests for the UART command runner."""

from __future__ import annotations

import re
import time
import threading

from nac_manager.shell.command_runner import CommandRunner, strip_ansi
from nac_manager.transports.serial_uart import MockTransport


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

    def test_sync_prompt(self):
        runner, transport = self._setup_runner()

        def respond():
            time.sleep(0.05)
            # Find what was written and echo back the sync marker
            if transport.written:
                written = transport.written[-1].decode()
                # Extract the nonce from printf 'SYNC_xxx\n'
                m = re.search(r"SYNC_([a-f0-9]+)", written)
                if m:
                    transport.inject(f"SYNC_{m.group(1)}\nroot@host:~# ".encode())

        t = threading.Thread(target=respond)
        t.start()
        result = runner.sync_prompt(timeout=2.0)
        t.join()
        assert result is True

    def test_run_command_success(self):
        runner, transport = self._setup_runner()

        def respond():
            time.sleep(0.05)
            # Read what was written to find the markers
            if transport.written:
                written = transport.written[-1].decode()
                start_m = re.search(r"__NACSTART_([a-f0-9]+)__", written)
                end_m = re.search(r"__NACEND_([a-f0-9]+)__", written)
                if start_m and end_m:
                    nonce_s = start_m.group(1)
                    nonce_e = end_m.group(1)
                    response = (
                        f"printf '__NACSTART_{nonce_s}__\\n'; uname -a; "
                        f"__nac_rc=$?; printf '\\n__NACEND_{nonce_e}__%d\\n' \"$__nac_rc\"\n"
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
                start_m = re.search(r"__NACSTART_([a-f0-9]+)__", written)
                end_m = re.search(r"__NACEND_([a-f0-9]+)__", written)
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
                start_m = re.search(r"__NACSTART_([a-f0-9]+)__", written)
                end_m = re.search(r"__NACEND_([a-f0-9]+)__", written)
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
                start_m = re.search(r"__NACSTART_([a-f0-9]+)__", written)
                end_m = re.search(r"__NACEND_([a-f0-9]+)__", written)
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
