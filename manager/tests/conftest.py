"""Shared test fixtures."""

from __future__ import annotations

import pytest

from nac_manager.shell.command_runner import CommandRunner
from nac_manager.transports.serial_uart import MockTransport


async def settle(pilot, done, timeout: float = 3.0) -> None:
    """Let a Textual test app run until done() is true, for at most timeout seconds.

    One pilot.pause() isn't always enough for a chain of messages (a Select
    filling an Input, a list highlight rebuilding a pane) when the machine is
    busy, as with pytest -n auto. The test's own assert then reports a failure.
    """
    for _ in range(int(timeout / 0.05)):
        if done():
            return
        await pilot.pause(0.05)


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
