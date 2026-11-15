"""Serial UART transport using pyserial."""

from __future__ import annotations

import logging
import time

import serial
import serial.tools.list_ports

from nac_manager.config import SerialConfig
from nac_manager.transports.base import Transport

log = logging.getLogger(__name__)


def list_serial_ports() -> list[dict[str, str]]:
    ports = []
    for p in serial.tools.list_ports.comports():
        ports.append({
            "device": p.device,
            "description": p.description,
            "hwid": p.hwid,
        })
    return ports


class SerialTransport(Transport):
    # BusyBox's line editor on the console takes 1024 bytes per line
    max_line = 1000

    def __init__(self, config: SerialConfig) -> None:
        self._config = config
        self._serial: serial.Serial | None = None
        self._pending = bytearray()

    def open(self) -> None:
        if self._serial and self._serial.is_open:
            return
        flow = self._config.flow_control
        self._serial = serial.Serial(
            port=self._config.port,
            baudrate=self._config.baud,
            bytesize=self._config.bytesize,
            parity=self._config.parity,
            stopbits=self._config.stopbits,
            timeout=self._config.timeout,
            rtscts=(flow == "rtscts"),
            xonxoff=(flow == "xonxoff"),
        )
        log.info("Opened serial port %s at %d baud", self._config.port, self._config.baud)

    def close(self) -> None:
        if self._serial and self._serial.is_open:
            self._serial.close()
            log.info("Closed serial port")
        self._serial = None

    def write(self, data: bytes) -> None:
        if not self._serial or not self._serial.is_open:
            raise ConnectionError("Serial port not open")
        self._serial.write(data)
        self._serial.flush()

    # Never change serial.timeout after open: on Windows every change calls
    # SetCommState/SetCommTimeouts, which costs ~12 ms with USB adapters.
    # Instead poll in_waiting and read what is buffered.
    _POLL = 0.01

    def _read_available(self) -> bytes:
        if not self._serial or not self._serial.is_open:
            raise ConnectionError("Serial port not open")
        n = self._serial.in_waiting
        return self._serial.read(n) if n else b""

    def read(self, size: int = 4096, timeout: float | None = None) -> bytes:
        """Collect up to *size* bytes, waiting at most *timeout* seconds."""
        if timeout is None:
            timeout = self._config.timeout
        buf = bytearray(self._pending[:size])
        del self._pending[:size]
        deadline = time.monotonic() + timeout
        while len(buf) < size:
            chunk = self._read_available()
            if chunk:
                buf.extend(chunk)
                continue
            if time.monotonic() >= deadline:
                break
            time.sleep(self._POLL)
        if len(buf) > size:
            self._pending[:0] = buf[size:]
            del buf[size:]
        return bytes(buf)

    def read_until(self, marker: bytes, timeout: float = 10.0) -> bytes:
        """Read until *marker* is seen (inclusive) or *timeout* expires."""
        buf = bytearray(self._pending)
        self._pending.clear()
        deadline = time.monotonic() + timeout
        while True:
            idx = buf.find(marker)
            if idx >= 0:
                end = idx + len(marker)
                self._pending[:0] = buf[end:]
                return bytes(buf[:end])
            chunk = self._read_available()
            if chunk:
                buf.extend(chunk)
                continue
            if time.monotonic() >= deadline:
                return bytes(buf)
            time.sleep(self._POLL)

    def is_open(self) -> bool:
        return self._serial is not None and self._serial.is_open

    def flush_input(self) -> None:
        self._pending.clear()
        if self._serial and self._serial.is_open:
            self._serial.reset_input_buffer()


class MockTransport(Transport):
    """In-memory transport for testing."""

    def __init__(self) -> None:
        self._open = False
        self._input_buffer = bytearray()
        self._output_buffer = bytearray()
        self.written: list[bytes] = []

    def inject(self, data: bytes) -> None:
        self._input_buffer.extend(data)

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False

    def write(self, data: bytes) -> None:
        if not self._open:
            raise ConnectionError("Not open")
        self.written.append(data)
        self._output_buffer.extend(data)

    def read(self, size: int = 4096, timeout: float | None = None) -> bytes:
        if not self._open:
            raise ConnectionError("Not open")
        data = bytes(self._input_buffer[:size])
        self._input_buffer = self._input_buffer[size:]
        return data

    def read_until(self, marker: bytes, timeout: float = 10.0) -> bytes:
        if not self._open:
            raise ConnectionError("Not open")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            idx = self._input_buffer.find(marker)
            if idx >= 0:
                end = idx + len(marker)
                data = bytes(self._input_buffer[:end])
                self._input_buffer = self._input_buffer[end:]
                return data
            time.sleep(0.01)
        data = bytes(self._input_buffer)
        self._input_buffer.clear()
        return data

    def is_open(self) -> bool:
        return self._open

    def flush_input(self) -> None:
        self._input_buffer.clear()
