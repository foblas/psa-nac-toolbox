"""NAC app service (nac-appserver): serves the bridge's web app to the NAC
browser from a local copy, on ws://127.0.0.1:18300. The program is
nac/apps/appserver/src/ (C, runs on the NAC); this module knows its files, how to
start and stop it, and how to fetch the app from the bridge. See
WEBAPP_ROADMAP.md.

On the NAC:
    /Data/mnt-wt/custom/bin/nac-appserver          the program
    /Data/mnt-wt/custom/bin/nac-urlpsa             prints the NAC's start page
                                                    (URL_PSA) and the bridge in it
    /Data/mnt-wt/custom/start.d/60-appserver.sh    starts it at every boot
    /Data/mnt-wt/custom/www/bootloader.js           the local copy of the app:
    /Data/mnt-wt/custom/www/app-bundle.json         served only when both exist
    /tmp/nac-appserver.pid                          pid of the running program
    /tmp/nac-custom/60-appserver.log                its log (after a boot)
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from nac_manager.shell.quoting import shell_quote

BIN = "/Data/mnt-wt/custom/bin/nac-appserver"
URLPSA_BIN = "/Data/mnt-wt/custom/bin/nac-urlpsa"  # reads the NAC's start page (URL_PSA)
START = "/Data/mnt-wt/custom/start.d/60-appserver.sh"
WWW = "/Data/mnt-wt/custom/www"
BOOTLOADER = WWW + "/bootloader.js"
BUNDLE = WWW + "/app-bundle.json"
# The NAC settings page (nac/webapp; NAC_SETTINGS_PLAN.md): served on ?nacpage=1, and
# GET nacpage.json says whether it is there.
PAGE = "/Data/mnt-wt/custom/share/appserver/nac-page.js"
# Opens that page on its own, without the bridge's web app (Tasks: Browser, open a URL).
PAGE_LOADER = "/Data/mnt-wt/custom/share/appserver/nac-page.html"
PAGE_LOADER_URL = "file://" + PAGE_LOADER
PIDFILE = "/tmp/nac-appserver.pid"
LOG = "/tmp/nac-custom/60-appserver.log"
PORT = 18300
# The ELM327 websocket for PyPSADiag (docs/research/BLUETOOTH_SPP.md): "websocket=<port>" in this file
# makes the start-up script run the service with the Bluetooth ELM327 and ws://<NAC>:<port>/ws.
ELM327_CONF = "/Data/mnt-wt/custom/etc/elm327.conf"
ELM327_DEFAULT_PORT = 18302


@dataclass
class AppCopy:
    bootloader: bytes
    bundle: bytes
    bundle_id: str


def fetch_app(host: str, timeout: float = 15.0) -> AppCopy:
    """The bridge's bootloader and app envelope, fetched the way the NAC browser
    does (the startup socket, then resource=app-bundle with chunks-v1), checked
    against the transfer metadata. Raises BridgeError/OSError/ValueError."""
    from nac_manager import bridge
    name, _, port = host.partition(":")
    port_no = int(port) if port else 80
    ws = bridge.WebSocket(name, "/", port=port_no, timeout=timeout)
    try:
        boot = ws.recv()
    finally:
        ws.close()
    if not boot:
        raise ValueError("the bridge sent no bootloader")
    ws = bridge.WebSocket(name, "/?resource=app-bundle&transfer=chunks-v1", port=port_no, timeout=timeout)
    try:
        meta = json.loads(ws.recv() or "{}")
        parts = []
        while (part := ws.recv()) is not None:
            parts.append(part)
    finally:
        ws.close()
    if not meta.get("ok") or meta.get("transfer") != "chunks-v1":
        raise ValueError(f"unexpected transfer metadata: {meta}")
    envelope = "".join(parts).encode("ascii")
    bundle_id = hashlib.sha256(envelope).hexdigest()[:32]
    if len(envelope) != meta.get("totalBytes"):
        raise ValueError(f"got {len(envelope)} bytes of the app, the bridge announced {meta.get('totalBytes')}")
    if meta.get("bundleId") and bundle_id != meta["bundleId"]:
        raise ValueError(f"bundle ID {bundle_id} doesn't match the bridge's {meta['bundleId']}")
    return AppCopy(boot.encode(), envelope, bundle_id)


def default_bridge_host(path: Path = Path("config.toml")) -> str:
    """Configured bridge host, falling back to the bridge's access point."""
    from nac_manager.config import load_config
    try:
        host = load_config(path if path.exists() else None).bridge.host
    except Exception:  # a broken config must not stop the task
        host = ""
    return host or "192.168.100.1"


# --- commands run on the NAC ---------------------------------------------------------

def status_command() -> str:
    """Prints AS_INSTALLED if the program is there, AS_RUNNING=<pid> or
    AS_STOPPED, AS_LISTENING if the port is open, AS_COPY if both app files are
    there."""
    p = shell_quote(PIDFILE)
    return (f"[ -x {shell_quote(BIN)} ] && echo AS_INSTALLED; "
            f"pid=$(cat {p} 2>/dev/null); "
            'if [ -n "$pid" ] && grep -q nac-appserver /proc/$pid/cmdline 2>/dev/null; '
            'then echo "AS_RUNNING=$pid"; else echo AS_STOPPED; fi; '
            f"netstat -lnt 2>/dev/null | grep -q ':{PORT} ' && echo AS_LISTENING; "
            f"[ -s {shell_quote(BOOTLOADER)} ] && [ -s {shell_quote(BUNDLE)} ] && echo AS_COPY; true")


def start_command() -> str:
    """Start it now the way the boot does (detached, output to the boot log)."""
    return (f"mkdir -p /tmp/nac-custom && setsid sh {shell_quote(START)} > {shell_quote(LOG)} 2>&1 "
            "< /dev/null & sleep 1; " + status_command())


def stop_command() -> str:
    p = shell_quote(PIDFILE)
    return (f"pid=$(cat {p} 2>/dev/null); "
            'if [ -n "$pid" ] && grep -q nac-appserver /proc/$pid/cmdline 2>/dev/null; '
            'then kill $pid; sleep 1; echo "AS_STOPPED_PID=$pid"; fi; '
            f"rm -f {p}")


def remove_command(keep_copy: bool = False) -> str:
    files = " ".join(shell_quote(f) for f in (BIN, URLPSA_BIN, START, START + ".bak", PAGE, PAGE_LOADER))
    www = "" if keep_copy else f"rm -rf {shell_quote(WWW)}; "
    return (f"rm -f {files}; rmdir {shell_quote(PAGE.rsplit('/', 1)[0])} 2>/dev/null; "
            f"{www}echo AS_REMOVED")


@dataclass
class Status:
    installed: bool = False
    running: str = ""
    listening: bool = False
    copy: bool = False


def parse_status(output: str) -> Status:
    s = Status()
    for line in output.splitlines():
        line = line.strip()
        if line == "AS_INSTALLED":
            s.installed = True
        elif line.startswith("AS_RUNNING="):
            s.running = line.split("=", 1)[1]
        elif line == "AS_LISTENING":
            s.listening = True
        elif line == "AS_COPY":
            s.copy = True
    return s


def valid_websocket_port(port: int) -> bool:
    # 18301: a second test copy on the bench; 18303: the NAC page for phones (60-appserver.sh -W);
    # 18304: tools/elm327_pypsadiag.py
    return 1024 <= port <= 65535 and port not in (PORT, 18301, 18303, 18304)


def websocket_read_command() -> str:
    """Prints ELM_WS=<port> for each websocket line in the ELM327 settings, ELM_ADDRESS=<mac> for the
    remembered adapter."""
    c = shell_quote(ELM327_CONF)
    return (f"sed -n 's/^websocket=\\([0-9][0-9]*\\).*/ELM_WS=\\1/p; "
            f"s/^address=\\(..:..:..:..:..:..\\).*/ELM_ADDRESS=\\1/p' {c} 2>/dev/null; true")


def parse_websocket(output: str) -> tuple[int | None, str]:
    """The websocket port set on the NAC (None: off) and the remembered adapter ('' if none)."""
    port, address = None, ""
    for line in output.splitlines():
        line = line.strip()
        if line.startswith("ELM_WS=") and line[7:].isdigit():
            port = int(line[7:])
        elif line.startswith("ELM_ADDRESS="):
            address = line.split("=", 1)[1]
    return port, address


def websocket_set_command(port: int | None, adapter: str = "") -> str:
    """Closes the firewall for any websocket port set now, then writes the setting (port None: off),
    keeping the other lines (the adapter, the PIN). An adapter address replaces the remembered one.
    Prints ELM_WS_SET."""
    if port is not None and not valid_websocket_port(port):
        raise ValueError(f"port {port} isn't usable")
    c = shell_quote(ELM327_CONF)
    close = ("for old in $(sed -n 's/^websocket=\\([0-9][0-9]*\\).*/\\1/p' " + c + " 2>/dev/null); do "
             'while iptables -C INPUT -p tcp --dport "$old" -j ACCEPT 2>/dev/null; do '
             'iptables -D INPUT -p tcp --dport "$old" -j ACCEPT; done; '
             'while iptables -C OUTPUT -p tcp --sport "$old" -j ACCEPT 2>/dev/null; do '
             'iptables -D OUTPUT -p tcp --sport "$old" -j ACCEPT; done; done; ')
    drop = "^websocket=" + ("\\|^address=" if adapter else "")
    lines = (f"echo websocket={port}; " if port is not None else "") + (f"echo address={adapter}; " if adapter else "")
    return (close + "mkdir -p /Data/mnt-wt/custom/etc && "
            f"{{ grep -v '{drop}' {c} 2>/dev/null; {lines}true; }} > {c}.new && mv {c}.new {c} && echo ELM_WS_SET")

