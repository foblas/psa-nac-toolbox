"""Wireless Android Auto: the phone connects to the NAC's Android Auto over the
NAC's Wi-Fi instead of a USB cable (nac/apps/aawifi/src/, docs/research/AA_WIRELESS.md).
This module knows the settings file and the commands to install, apply and
remove it.

On the NAC:
    /Data/mnt-wt/custom/bin/libnac-aawifi.so    the hook in the Android Auto service (LD_PRELOAD,
                                                loaded by start.d/65-aanav.sh next to libnac-aanav.so)
    /Data/mnt-wt/custom/bin/nac-aawifi          the daemon (handshake, hotspot, session) and the
                                                Bluetooth patcher
    /Data/mnt-wt/custom/bin/aawifi-helper.sh    hotspot on/off, the Wi-Fi client off/on
    /Data/mnt-wt/custom/start.d/65-aanav.sh     the Android Auto service's drop-in (shared with
                                                turn-by-turn)
    /Data/mnt-wt/custom/start.d/66-aawifi.sh    the Bluetooth patch, firewall, daemon at every boot
    /Data/mnt-wt/custom/etc/aawifi.conf         the settings
    /Data/mnt-wt/custom/etc/aawifi.key          the hotspot's key (made once, 0600)
    /Data/mnt-wt/custom/etc/aawifi.failed       Bluetooth didn't come back with the patch
    /Data/mnt-wt/custom/share/aawifi/settings   what the NAC settings page shows (all but SSID and PORT)
    /tmp/nac-aawifi.state                       66-aawifi.sh's last result
    /tmp/nac-aawifi.log                         the daemon's log
    /Data/mnt-wt/custom/var/aawifi-events.log   what happened, kept across reboots (.1: the older part)
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from nac_manager.shell.quoting import shell_quote

CUSTOM = "/Data/mnt-wt/custom"
LIB = f"{CUSTOM}/bin/libnac-aawifi.so"
DAEMON = f"{CUSTOM}/bin/nac-aawifi"
HELPER = f"{CUSTOM}/bin/aawifi-helper.sh"
EVENTS = f"{CUSTOM}/var/aawifi-events.log"
AANAV_START = f"{CUSTOM}/start.d/65-aanav.sh"
START = f"{CUSTOM}/start.d/66-aawifi.sh"
CONF = f"{CUSTOM}/etc/aawifi.conf"
KEY = f"{CUSTOM}/etc/aawifi.key"
FAILED = f"{CUSTOM}/etc/aawifi.failed"
# What the NAC settings page shows (NAC_SETTINGS_PLAN.md): all settings but SSID and PORT, applied by
# nac-appserver running 65-aanav.sh and 66-aawifi.sh again (apply=restart)
DESCRIPTION = f"{CUSTOM}/share/aawifi/settings"
STATE = "/tmp/nac-aawifi.state"
LOG = "/tmp/nac-aawifi.log"
SESSION = "/tmp/nac-aawifi.session"
AANAV_LOG = "/tmp/nac-custom/65-aanav.log"
START_LOG = "/tmp/nac-custom/66-aawifi.log"
SPP = "/usr/lib/libbt-spp.so.1.0"

HELP = {
    "WIRELESS": "1 = offer wireless Android Auto (the phone pairs over Bluetooth as usual)",
    "SSID": "the hotspot's name while a phone uses it (the NAC's own hotspot settings stay)",
    "CLIENT_OFF": "1 = disconnect the NAC's Wi-Fi client during a session (it shares the radio)",
    "IDLE": "seconds without a phone or session before the hotspot goes off again",
    "PORT": "TCP port the phone connects to",
    "RESCUE": "1 = recover by itself: restart Bluetooth or reset the Wi-Fi chip when wireless stays stuck "
              "(not during a call or session); with wireless off, keeps the NAC's Wi-Fi client on its network",
    "STUCK": "seconds a phone may stay connected or trying without opening Android Auto's channel",
}
KEYS = tuple(HELP)
SSID_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")


@dataclass
class AawifiSettings:
    WIRELESS: int = 0
    SSID: str = "NAC-AndroidAuto"
    CLIENT_OFF: int = 1
    IDLE: int = 120
    PORT: int = 5288
    RESCUE: int = 1
    STUCK: int = 90

    def errors(self) -> dict[str, str]:
        errs: dict[str, str] = {}
        for key in ("WIRELESS", "CLIENT_OFF", "RESCUE"):
            if getattr(self, key) not in (0, 1):
                errs[key] = "0 or 1"
        if not SSID_RE.match(self.SSID):
            errs["SSID"] = "1-32 characters: letters, digits, '.', '_' or '-'"
        if not 10 <= self.IDLE <= 3600:
            errs["IDLE"] = "10 to 3600 seconds"
        if not 1024 <= self.PORT <= 65535:
            errs["PORT"] = "1024 to 65535"
        if not 30 <= self.STUCK <= 600:
            errs["STUCK"] = "30 to 600 seconds"
        return errs


def render_conf(s: AawifiSettings) -> bytes:
    lines = [
        "# Wireless Android Auto: the phone connects over the NAC's Wi-Fi instead of a USB cable.",
        "# Applied at every boot by start.d/65-aanav.sh (the hook in the Android Auto service) and",
        "# start.d/66-aawifi.sh (Bluetooth, firewall, nac-aawifi daemon). To apply a change now:",
        "#   sh /Data/mnt-wt/custom/start.d/65-aanav.sh; sh /Data/mnt-wt/custom/start.d/66-aawifi.sh",
        "# Written by nac-uart-manager (Tasks > Wireless Android Auto: settings); edits by hand are fine.",
        "# The hotspot's key is in etc/aawifi.key (made once; delete it for a new one).",
        "",
    ]
    for key in KEYS:
        line = f"{key}={getattr(s, key)}"
        lines.append(f"{line:<18} # {HELP[key]}")
    return ("\n".join(lines) + "\n").encode()


def parse_conf(text: str) -> AawifiSettings:
    """Read the file as the scripts and the daemon do: KEY=value, a '#' after a
    blank starts a comment, the last one wins, invalid values keep the default."""
    s = AawifiSettings()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        for i in range(1, len(line)):
            if line[i] == "#" and line[i - 1] in " \t":
                line = line[:i]
                break
        key, value = (x.strip() for x in line.split("=", 1))
        if key in ("WIRELESS", "CLIENT_OFF", "RESCUE") and value[:1] in ("0", "1"):
            setattr(s, key, int(value[0]))
        elif key == "SSID" and SSID_RE.match(value):
            s.SSID = value
        elif key in ("IDLE", "PORT", "STUCK") and value.isdigit():
            setattr(s, key, int(value))
    return s


@dataclass
class AawifiStatus:
    installed: bool = False       # the daemon and the hook are there
    script: bool = False          # 66-aawifi.sh is there
    patched: bool = False         # the Bluetooth library is the patched one (mounted)
    daemon_pid: str = ""          # nac-aawifi daemon (wireless Android Auto on)
    watch_pid: str = ""           # nac-aawifi client-watch (off, RESCUE=1: the Wi-Fi client watchdog)
    hooked_pid: str = ""          # the Android Auto service's pid, if it has the wireless hook
    session: bool = False         # a wireless session runs
    failed: bool = False          # Bluetooth didn't come back with the patch
    state: str = ""               # 66-aawifi.sh's last result


# --- commands run on the NAC ---------------------------------------------------------

def read_conf_command() -> str:
    """Prints the settings file after an AW_CONF marker, or AW_NO_CONF."""
    c = shell_quote(CONF)
    return f"if [ -f {c} ]; then echo AW_CONF; cat {c}; else echo AW_NO_CONF; fi"


def parse_read_conf(output: str) -> AawifiSettings | None:
    lines = [line.rstrip() for line in output.splitlines()]
    if "AW_CONF" not in lines:
        return None
    return parse_conf("\n".join(lines[lines.index("AW_CONF") + 1:]))


def status_command() -> str:
    return (f"[ -f {shell_quote(LIB)} ] && [ -f {shell_quote(DAEMON)} ] && echo AW_INSTALLED; "
            f"[ -f {shell_quote(START)} ] && echo AW_SCRIPT; "
            f"[ -f {shell_quote(FAILED)} ] && echo AW_FAILED; "
            f"grep -q ' {SPP} ' /proc/mounts && echo AW_PATCHED; "
            # the daemon and the client watch by their command line (NUL-separated)
            'for d in $(pidof nac-aawifi); do case "$(tr "\\0" " " < /proc/$d/cmdline 2>/dev/null)" in '
            '*" daemon "*) echo "AW_DAEMON=$d" ;; *" client-watch "*) echo "AW_WATCH=$d" ;; esac; done; '
            "p=$(pidof conn_AndroidAutoProjection.out | cut -d' ' -f1); "
            '[ -n "$p" ] && grep -q libnac-aawifi /proc/$p/maps 2>/dev/null && echo "AW_HOOKED=$p"; '
            'grep -q 1 /tmp/nac-aawifi.session 2>/dev/null && echo AW_SESSION; '
            f'echo "AW_STATE=$(cat {shell_quote(STATE)} 2>/dev/null)"')


def parse_status(output: str) -> AawifiStatus:
    st = AawifiStatus()
    for line in output.splitlines():
        line = line.strip()
        if line == "AW_INSTALLED":
            st.installed = True
        elif line == "AW_SCRIPT":
            st.script = True
        elif line == "AW_FAILED":
            st.failed = True
        elif line == "AW_PATCHED":
            st.patched = True
        elif line == "AW_SESSION":
            st.session = True
        elif line.startswith("AW_DAEMON="):
            st.daemon_pid = line.split("=", 1)[1]
        elif line.startswith("AW_WATCH="):
            st.watch_pid = line.split("=", 1)[1]
        elif line.startswith("AW_HOOKED="):
            st.hooked_pid = line.split("=", 1)[1]
        elif line.startswith("AW_STATE="):
            st.state = line.split("=", 1)[1]
    return st


def apply_command(retry_failed: bool = True) -> str:
    """Run both boot scripts now (65: the hook in the Android Auto service, 66: the
    Bluetooth patch, firewall and daemon; each restarts only what changes), then
    the status. *retry_failed*: forget a Bluetooth patch marked as failed first."""
    forget = f"rm -f {shell_quote(FAILED)}; " if retry_failed else ""
    return (f"{forget}mkdir -p /tmp/nac-custom && "
            f"sh {shell_quote(AANAV_START)} > {shell_quote(AANAV_LOG)} 2>&1; "
            f"sh {shell_quote(START)} > {shell_quote(START_LOG)} 2>&1; "
            "echo AW_APPLIED; " + status_command())


def events_command(lines: int = 100) -> str:
    """The last LINES lines of the event log (the rotated .1 first, so a fresh
    rotation doesn't hide the lines just before it), the running state after
    them. Read only."""
    e = shell_quote(EVENTS)
    n = max(1, min(int(lines), 2000))
    return (f"if [ -f {e} ] || [ -f {e}.1 ]; then cat {e}.1 {e} 2>/dev/null | tail -n {n}; "
            "else echo AW_NO_EVENTS; fi; "
            f"echo AW_STATE session=$(cat {shell_quote(SESSION)} 2>/dev/null) "
            "daemon=$(pidof nac-aawifi) "
            "hotspot=$(iwconfig unifi1 2>/dev/null | grep -o 'Mode:[A-Za-z]*') "
            "client=$(iwconfig unifi0 2>/dev/null | grep -o 'ESSID:\"[^\"]*\"')")


def parse_events(out: str) -> tuple[str, str]:
    """(the event lines, or "" when there is no log yet; the state line)"""
    lines = out.replace("\r", "").splitlines()
    state = next((ln[len("AW_STATE "):] for ln in lines if ln.startswith("AW_STATE ")), "")
    events = [ln for ln in lines if not ln.startswith(("AW_STATE ", "AW_NO_EVENTS"))]
    return "\n".join(events).strip("\n"), state


def remove_command(keep_settings: bool = True) -> str:
    """Switch everything off (66 with WIRELESS=0 and RESCUE=0 undoes the patch,
    firewall and daemon and starts no client watch; 65 then drops the hook from
    the service), delete the files. The key is kept with the settings.
    65-aanav.sh stays: turn-by-turn shares it."""
    c, s = shell_quote(CONF), shell_quote(START)
    files = [LIB, DAEMON, HELPER, START, FAILED, DESCRIPTION, EVENTS, EVENTS + ".1"] + ([] if keep_settings else [CONF, KEY])
    return (f"if [ -f {s} ]; then [ -f {c} ] && cp {c} {c}.keep; "
            f"printf 'WIRELESS=0\\nRESCUE=0\\n' > {c}; sh {s} > {shell_quote(START_LOG)} 2>&1; "
            f"[ -f {c}.keep ] && mv -f {c}.keep {c} || rm -f {c}; fi; "
            f"rm -f {' '.join(shell_quote(f) for f in files)} {s}.bak {shell_quote(STATE)}; "
            f"rmdir {shell_quote(DESCRIPTION.rsplit('/', 1)[0])} {shell_quote(EVENTS.rsplit('/', 1)[0])} "
            "2>/dev/null; "
            f"[ -f {shell_quote(AANAV_START)} ] && sh {shell_quote(AANAV_START)} > "
            f"{shell_quote(AANAV_LOG)} 2>&1; "
            "echo AW_REMOVED")
