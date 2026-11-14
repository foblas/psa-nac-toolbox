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
    def __init__(self, config: SerialConfig) -> None:
        self._config = config
        self._serial: serial.Serial | None = None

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

    def read(self, size: int = 4096, timeout: float | None = None) -> bytes:
        if not self._serial or not self._serial.is_open:
            raise ConnectionError("Serial port not open")
        if timeout is not None:
            old_timeout = self._serial.timeout
            self._serial.timeout = timeout
        try:
            data = self._serial.read(size)
        finally:
            if timeout is not None:
                self._serial.timeout = old_timeout
        return data

    def read_until(self, marker: bytes, timeout: float = 10.0) -> bytes:
        if not self._serial or not self._serial.is_open:
            raise ConnectionError("Serial port not open")
        buf = bytearray()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            old_timeout = self._serial.timeout
            self._serial.timeout = min(0.1, remaining)
            try:
                chunk = self._serial.read(1)
            finally:
                self._serial.timeout = old_timeout
            if chunk:
                buf.extend(chunk)
                if marker in buf:
                    return bytes(buf)
            elif not chunk:
                time.sleep(0.01)
        return bytes(buf)

    def is_open(self) -> bool:
        return self._serial is not None and self._serial.is_open

    def flush_input(self) -> None:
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
