"""Device discovery and capability detection."""

from __future__ import annotations

import logging
import re

from nac_manager.models import DeviceInfo
from nac_manager.shell.command_runner import CommandRunner

log = logging.getLogger(__name__)


_OS_RELEASE_RE = re.compile(r'^(\w+)=(?:"((?:[^"\\]|\\.)*)"|\'([^\']*)\'|(\S*))', re.MULTILINE)


def parse_os_release(text: str) -> dict[str, str]:
    """Parse /etc/os-release. Quoted values may span lines on the NAC
    (NAME="NAC\\nWAVE_W4_NAC Linux"); whitespace is collapsed to one space."""
    result: dict[str, str] = {}
    for m in _OS_RELEASE_RE.finditer(text):
        value = next((g for g in m.groups()[1:] if g is not None), "")
        value = re.sub(r"\\(.)", r"\1", value)
        result[m.group(1)] = " ".join(value.split())
    return result


class DeviceDiscovery:
    def __init__(self, runner: CommandRunner) -> None:
        self._runner = runner

    def discover(self, timeout: float = 15.0) -> DeviceInfo:
        info = DeviceInfo()
        cmd_timeout = min(timeout / 3, 5.0)

        # OS / firmware release
        r = self._runner.run("cat /etc/os-release", timeout=cmd_timeout)
        if r.success:
            info.os_release = parse_os_release(r.stdout)

        # Kernel
        r = self._runner.run("uname -a", timeout=cmd_timeout)
        if r.success:
            info.kernel = r.stdout.strip()
            if "armv7" in r.stdout.lower():
                info.arch = "armv7l"

        # Hostname
        r = self._runner.run("hostname", timeout=cmd_timeout)
        if r.success:
            info.hostname = r.stdout.strip()

        # Root check
        r = self._runner.run("id -u", timeout=cmd_timeout)
        if r.success:
            info.root_user = r.stdout.strip() == "0"

        # BusyBox
        r = self._runner.run("busybox --help 2>&1 | head -1", timeout=cmd_timeout)
        if r.success and "BusyBox" in r.stdout:
            m = re.search(r"BusyBox v([\d.]+)", r.stdout)
            if m:
                info.busybox_version = m.group(1)

        # BusyBox applets
        r = self._runner.run("busybox --list", timeout=cmd_timeout)
        if r.success:
            info.busybox_applets = [a.strip() for a in r.stdout.split("\n") if a.strip()]

        # Network interfaces and IPs
        r = self._runner.run("ip -4 addr show 2>/dev/null || ifconfig -a", timeout=cmd_timeout)
        if r.success:
            self._parse_ip_info(r.stdout, info)

        # /tmp free space
        r = self._runner.run("df /tmp 2>/dev/null | tail -1", timeout=cmd_timeout)
        if r.success:
            self._parse_df(r.stdout, info)

        # PTY
        r = self._runner.run("test -c /dev/ptmx && echo yes || echo no", timeout=cmd_timeout)
        if r.success:
            info.pty_support = "yes" in r.stdout

        # Hash commands
        for cmd in ("sha256sum", "md5sum"):
            r = self._runner.run(f"command -v {cmd} 2>/dev/null || busybox {cmd} --help 2>&1 | head -1", timeout=cmd_timeout)
            if r.success and ("not found" not in r.stdout.lower() and "unknown" not in r.stdout.lower()):
                info.hash_commands.append(cmd)

        # Firewall policies
        r = self._runner.run("iptables -L INPUT -n 2>/dev/null | head -1", timeout=cmd_timeout)
        if r.success:
            m = re.search(r"policy (\w+)", r.stdout)
            if m:
                info.fw_input_policy = m.group(1)

        r = self._runner.run("iptables -L OUTPUT -n 2>/dev/null | head -1", timeout=cmd_timeout)
        if r.success:
            m = re.search(r"policy (\w+)", r.stdout)
            if m:
                info.fw_output_policy = m.group(1)

        return info

    def _parse_ip_info(self, output: str, info: DeviceInfo) -> None:
        current_iface = ""
        for line in output.split("\n"):
            # ip addr format
            m = re.match(r"^\d+:\s+(\S+):", line)
            if m:
                current_iface = m.group(1)
                if current_iface not in info.interfaces:
                    info.interfaces.append(current_iface)
            m = re.search(r"inet\s+([\d.]+)", line)
            if m and current_iface:
                info.ip_addresses[current_iface] = m.group(1)

            # ifconfig format
            m = re.match(r"^(\S+)\s+Link", line)
            if m:
                current_iface = m.group(1)
                if current_iface not in info.interfaces:
                    info.interfaces.append(current_iface)
            m = re.search(r"inet addr:([\d.]+)", line)
            if m and current_iface:
                info.ip_addresses[current_iface] = m.group(1)

    def _parse_df(self, output: str, info: DeviceInfo) -> None:
        parts = output.split()
        if len(parts) >= 4:
            try:
                # df output: Filesystem 1K-blocks Used Available Use% Mounted
                info.tmp_total_bytes = int(parts[1]) * 1024
                info.tmp_free_bytes = int(parts[3]) * 1024
            except (ValueError, IndexError):
                pass
