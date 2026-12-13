"""Abstract transport interface."""

from __future__ import annotations

import abc


class Transport(abc.ABC):
    name = "UART"  # what the user sees commands go over
    # Longest command line the far end accepts (None: no limit). A longer
    # line would be cut off and leave the shell waiting for its rest.
    max_line: int | None = None

    # A console: echo, prompt, perhaps a login, and Ctrl+C. False: a bare
    # shell reading its commands from a pipe or socket.
    has_terminal = True

    @abc.abstractmethod
    def open(self) -> None: ...

    @abc.abstractmethod
    def close(self) -> None: ...

    @abc.abstractmethod
    def write(self, data: bytes) -> None: ...

    @abc.abstractmethod
    def read(self, size: int = 4096, timeout: float | None = None) -> bytes: ...

    @abc.abstractmethod
    def read_until(self, marker: bytes, timeout: float = 10.0) -> bytes: ...

    @abc.abstractmethod
    def is_open(self) -> bool: ...

    @abc.abstractmethod
    def flush_input(self) -> None: ...

    def interrupt(self) -> None:
        """Stop the command in the foreground (Ctrl+C on a console)."""
        self.write(b"\x03")
