"""Shared test fixtures."""

from __future__ import annotations

import pytest

from nac_manager.shell.command_runner import CommandRunner
from nac_manager.transports.serial_uart import MockTransport


@pytest.fixture
def mock_transport():
    t = MockTransport()
    t.open()
    return t


@pytest.fixture
def runner(mock_transport):
    return CommandRunner(mock_transport)


def make_command_response(
    start_marker: str,
    end_marker: str,
    output: str,
    exit_code: int = 0,
) -> bytes:
    """Build a fake UART response matching the CommandRunner framing."""
    return f"{start_marker}\n{output}\n{end_marker}_{exit_code}\n".encode()
