"""A file with everything that goes over a WebSocket relay connection, to find
out afterwards what went wrong (the relay's Wi-Fi often has no internet, so
nobody can look at it live).

One line per event: time of day, seconds since the connection was started, TX
(sent by this PC) / RX (received) / -- (a note), what it was, and the bytes as
a Python literal.
"""

from __future__ import annotations

import datetime
import threading
import time
from pathlib import Path

MAX_DATA = 2000  # bytes shown of one message
MAX_FILE = 20_000_000


class RelayLog:
    """Writing it never fails: a full disk must not break the connection."""

    def __init__(self, folder: str | Path, prefix: str = "relay") -> None:
        self.path = Path(folder) / f"{prefix}-{datetime.datetime.now():%Y%m%d-%H%M%S-%f}.log"
        self._start = time.monotonic()
        self._size = 0
        self._lock = threading.Lock()
        self._file = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._file = self.path.open("w", encoding="utf-8", buffering=1)
        except OSError:
            pass

    def __call__(self, direction: str, what: str, data: bytes | None = None) -> None:
        text = what
        if data is not None:
            more = f" ... ({len(data) - MAX_DATA} more)" if len(data) > MAX_DATA else ""
            text += f", {len(data)} bytes: {data[:MAX_DATA]!r}{more}"
        with self._lock:
            if self._file is None:
                return
            line = (f"{datetime.datetime.now():%H:%M:%S.%f}"[:-3]
                    + f" {time.monotonic() - self._start:9.3f} {direction} {text}\n")
            self._size += len(line)
            try:
                if self._size > MAX_FILE:
                    self._file.write("-- log full, nothing more is written\n")
                    self._file.close()
                    self._file = None
                else:
                    self._file.write(line)
            except (OSError, ValueError):
                self._file = None

    def note(self, text: str) -> None:
        self("--", text)

    def close(self) -> None:
        with self._lock:
            if self._file is not None:
                try:
                    self._file.close()
                except OSError:
                    pass
                self._file = None
