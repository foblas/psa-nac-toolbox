"""Tests for transfer utilities and checksum logic."""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

from nac_manager.shell.quoting import shell_quote, validate_ip, validate_port, validate_path, normalize_lf
from nac_manager.transfers.checksums import local_sha256, local_file_size

import pytest


class TestShellQuoting:
    def test_simple_string(self):
        assert shell_quote("hello") == "hello"

    def test_path(self):
        assert shell_quote("/tmp/ssh/dropbear") == "/tmp/ssh/dropbear"

    def test_spaces(self):
        assert shell_quote("hello world") == "'hello world'"

    def test_single_quotes(self):
        result = shell_quote("it's")
        assert "it" in result
        assert result.count("'") >= 2

    def test_empty(self):
        assert shell_quote("") == "''"

    def test_special_chars(self):
        result = shell_quote("file;rm -rf /")
        assert result.startswith("'")


class TestValidation:
    def test_valid_port(self):
        assert validate_port(80) == 80
        assert validate_port(9001) == 9001
        assert validate_port(65535) == 65535

    def test_invalid_port(self):
        with pytest.raises(ValueError):
            validate_port(0)
        with pytest.raises(ValueError):
            validate_port(70000)

    def test_valid_ip(self):
        assert validate_ip("192.168.100.3") == "192.168.100.3"
        assert validate_ip("10.0.0.1") == "10.0.0.1"

    def test_invalid_ip(self):
        with pytest.raises(ValueError):
            validate_ip("not_an_ip")
        with pytest.raises(ValueError):
            validate_ip("256.1.1.1")
        with pytest.raises(ValueError):
            validate_ip("")

    def test_valid_path(self):
        assert validate_path("/tmp/ssh") == "/tmp/ssh"

    def test_dangerous_path(self):
        with pytest.raises(ValueError):
            validate_path("/tmp/ssh;rm -rf /")
        with pytest.raises(ValueError):
            validate_path("/tmp/$(evil)")
        with pytest.raises(ValueError):
            validate_path("")

    def test_normalize_lf(self):
        assert normalize_lf(b"line1\r\nline2\r\n") == b"line1\nline2\n"
        assert normalize_lf(b"already\ngood\n") == b"already\ngood\n"


class TestChecksums:
    def test_local_sha256(self):
        with tempfile.NamedTemporaryFile(delete=False, suffix=".bin") as f:
            f.write(b"test data for hashing")
            path = Path(f.name)
        try:
            h = local_sha256(path)
            expected = hashlib.sha256(b"test data for hashing").hexdigest()
            assert h == expected
        finally:
            path.unlink()

    def test_local_file_size(self):
        with tempfile.NamedTemporaryFile(delete=False, suffix=".bin") as f:
            f.write(b"x" * 1234)
            path = Path(f.name)
        try:
            assert local_file_size(path) == 1234
        finally:
            path.unlink()
