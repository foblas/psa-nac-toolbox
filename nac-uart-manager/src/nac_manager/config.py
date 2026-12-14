"""Configuration loading and defaults."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class SerialConfig:
    port: str = ""
    baud: int = 115200
    bytesize: int = 8
    parity: str = "N"
    stopbits: int = 1
    timeout: float = 1.0
    flow_control: str = "none"


@dataclass
class NetworkConfig:
    nac_interface: str = "unifi0"
    nac_ip: str = ""
    host_ip: str = ""
    transfer_port: int = 9001
    ssh_port: int = 2222
    use_ssh: bool = True  # send commands over SSH when Dropbear answers
    ftp_port: int = 2121
    http_port: int = 8080
    shell_port: int = 23


@dataclass
class PathsConfig:
    nac_tmp: str = "/tmp"
    nac_ssh_dir: str = "/tmp/ssh"
    dropbear_binary: str = ""
    host_key_path: str = "/tmp/ssh/hostkey"


@dataclass
class TimeoutsConfig:
    command_default: float = 10
    command_long: float = 30
    transfer_connect: float = 10
    transfer_idle: float = 30
    discovery: float = 15


@dataclass
class JournalConfig:
    path: str = "nac_journal.db"


@dataclass
class BuildConfig:
    """The Linux machine that cross-compiles nac_src/ (see nac_src/BUILD.md)."""
    host: str = ""
    user: str = ""
    key: str = "~/.ssh/nac_buildvm_ed25519"
    remote_dir: str = "nac-build/nac_src"  # relative to the user's home
    # the VAN/CAN bridge repo, for tools/update_bridge_src.py (can_table/bridge/)
    bridge_repo: str = ""


@dataclass
class BridgeConfig:
    """The PSA VAN/CAN bridge (ESP32) feeding the NAC's CAN bus, for the VUC
    tab's Bridge view (its bus monitor: http://<host>/monitor.html)."""
    host: str = ""


@dataclass
class RelayConfig:
    """A WebSocket relay to a shell on the NAC, instead of the serial port."""
    url: str = "ws://192.168.4.1/ws/shell"
    log_dir: str = "relay_logs"  # one file per connection with all its traffic (also a TCP shell's); "": none


@dataclass
class TcpShellConfig:
    """A bare shell the NAC serves on a TCP port (nc -llp31337 -e/bin/sh), instead of the serial port."""
    address: str = "192.168.4.2:31337"


@dataclass
class AppConfig:
    serial: SerialConfig = field(default_factory=SerialConfig)
    network: NetworkConfig = field(default_factory=NetworkConfig)
    paths: PathsConfig = field(default_factory=PathsConfig)
    timeouts: TimeoutsConfig = field(default_factory=TimeoutsConfig)
    journal: JournalConfig = field(default_factory=JournalConfig)
    build: BuildConfig = field(default_factory=BuildConfig)
    bridge: BridgeConfig = field(default_factory=BridgeConfig)
    relay: RelayConfig = field(default_factory=RelayConfig)
    tcp_shell: TcpShellConfig = field(default_factory=TcpShellConfig)


def _merge_section(dc: Any, raw: dict[str, Any]) -> None:
    for k, v in raw.items():
        if hasattr(dc, k):
            setattr(dc, k, v)


def load_config(path: Path | None = None) -> AppConfig:
    cfg = AppConfig()
    if path and path.exists():
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        for section_name in ("serial", "network", "paths", "timeouts", "journal", "build", "bridge", "relay", "tcp_shell"):
            if section_name in raw:
                _merge_section(getattr(cfg, section_name), raw[section_name])
    return cfg
