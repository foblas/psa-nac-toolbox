"""Android Auto turn-by-turn (libnac-aanav.so): a hook in the NAC's Android Auto
service that fills in the turn callbacks the service leaves out, so the phone
sends its turns and distances (nac/apps/aanav/src/, docs/research/ANDROID_AUTO.md).
nac-appserver serves them as GET navigation.json. This module knows the
settings file and the commands to install, apply and remove it.

On the NAC:
    /Data/mnt-wt/custom/bin/libnac-aanav.so     the hook (LD_PRELOAD)
    /Data/mnt-wt/custom/bin/nac-aanavmon        prints what the hook sends
    /Data/mnt-wt/custom/start.d/65-aanav.sh     applies the settings at every boot
    /Data/mnt-wt/custom/etc/aanav.conf          the settings (ENABLED, START)
    /Data/mnt-wt/custom/etc/aanav.failed        the hook build the service didn't stay up with
    /run/systemd/system/oip-pi-androidauto.service.d/50-aanav.conf
                                                the drop-in the script writes (gone at reboot)
    /tmp/nac-aanav.state                        the script's last result ("on: ..." / "off: ...")
    /tmp/nac-custom/65-aanav.log                its log
"""

from __future__ import annotations

from dataclasses import dataclass

from nac_manager.shell.quoting import shell_quote

LIB = "/Data/mnt-wt/custom/bin/libnac-aanav.so"
MON = "/Data/mnt-wt/custom/bin/nac-aanavmon"
START = "/Data/mnt-wt/custom/start.d/65-aanav.sh"
CONF = "/Data/mnt-wt/custom/etc/aanav.conf"
DESCRIPTION = "/Data/mnt-wt/custom/share/aanav/settings"
FAILED = "/Data/mnt-wt/custom/etc/aanav.failed"
DROPIN = "/run/systemd/system/oip-pi-androidauto.service.d/50-aanav.conf"
STATE = "/tmp/nac-aanav.state"
LOG = "/tmp/nac-custom/65-aanav.log"
UNIT = "oip-pi-androidauto.service"

HELP = {
    "ENABLED": "1 = load the hook, so the phone sends its turns (nac-appserver: navigation.json)",
    "START": "1 = also ask the phone to start the feed (not needed with the phones tried)",
    "TURN_IMAGE": "1 = also get the phone's own turn pictures (nac-appserver: navturn.json; next phone connect)",
    "LANES": "experiment: 1 = report Android Auto 1.6 so the phone may send lane guidance (next phone connect)",
    "LANE_TEXT": "1 = also put texts in the lane picture: the street in the large box, the distance left and the arrival time in the narrow one (at once)",
    "QUIET_NAV": "1 = keep the NAC's own navigation off the displays while Android Auto guides (at once); 0 = only write over it",
    "LANE_TEST": "experiment: 1 = show the display's junction pictures 1-9, 5 s each, twice, while nothing guides (off and on again to repeat)",
    "LOG": "1 = log the directions, with the streets of the route, to /tmp/nac-aanav*.log and why the turn "
           "pop-up opened and closed, and the NAC's system log to /tmp/nac-syslog (at once, nothing restarts)",
    "CLUSTER": "1 = also show the turns on the car's displays (CAN 0x169, street name; nac-appserver)",
    "STREET_MAP": "1 = in street names for the displays, replace letters as the MAP lines say",
    "CLUSTER_OFFSET": "only for a firmware the App service doesn't know: added to the displays' signal IDs from 900 up (docs/research/SENSOR_INJECT_44.md)",
}
SWITCHES = ("ENABLED", "START", "TURN_IMAGE", "CLUSTER", "STREET_MAP", "LANES", "LANE_TEXT", "QUIET_NAV", "LANE_TEST", "LOG")
# CLUSTER_OFFSET's range: cluster.h's CLUSTER_OFFSET_MAX (docs/research/SENSOR_INJECT_44.md)
OFFSET_MAX = 200

# Street name replacements, for letters a display can't draw (the bench MATT shows
# "ő" as "_"): the same defaults as CLUSTER_DEFAULT_MAP in nac/apps/appserver/src/cluster.h.
DEFAULT_MAP: tuple[tuple[str, str], ...] = (("ő", "ö"), ("Ő", "Ö"), ("ű", "ü"), ("Ű", "Ü"))
MAP_MAX = 64          # CLUSTER_MAP_MAX
MAP_TEXT_BYTES = 15   # CLUSTER_MAP_TEXT - 1


@dataclass
class AanavSettings:
    ENABLED: int = 0   # off by default, as every app's switch
    START: int = 0
    TURN_IMAGE: int = 1
    CLUSTER: int = 0
    STREET_MAP: int = 1
    LANES: int = 0     # experiment, off by default
    LANE_TEXT: int = 0
    QUIET_NAV: int = 1
    LANE_TEST: int = 0  # experiment, off by default
    LOG: int = 0       # the directions have the route in them: only when asked for
    CLUSTER_OFFSET: int = 0
    MAP: tuple[tuple[str, str], ...] = DEFAULT_MAP

    def errors(self) -> dict[str, str]:
        errs = {k: "0 or 1" for k in SWITCHES if getattr(self, k) not in (0, 1)}
        if not 0 <= self.CLUSTER_OFFSET <= OFFSET_MAX:
            errs["CLUSTER_OFFSET"] = f"0 to {OFFSET_MAX}"
        problems = [p for p in (map_problem(f, t) for f, t in self.MAP) if p]
        if len(self.MAP) > MAP_MAX:
            problems.append(f"at most {MAP_MAX} replacements")
        if problems:
            errs["MAP"] = "; ".join(problems)
        return errs


def map_problem(src: str, dst: str) -> str:
    """Why a replacement can't be written to the file ('' if it can)."""
    if not src:
        return "an empty 'from'"
    for side in (src, dst):
        if len(side.encode()) > MAP_TEXT_BYTES:
            return f"{side!r} is longer than {MAP_TEXT_BYTES} bytes"
        if any(c in side for c in ">#\n\r\t ") or any(ord(c) < 32 for c in side):
            return f"{side!r} has a space, '>', '#' or a control character"
    return ""


def map_to_text(entries) -> str:
    """The table as one line for a form: 'ő>ö Ő>Ö ...'."""
    return " ".join(f"{a}>{b}" for a, b in entries)


def map_from_text(text: str) -> tuple[tuple[str, str], ...]:
    """'ő>ö Ő>Ö' -> (('ő', 'ö'), ('Ő', 'Ö')); ValueError for an item without '>'."""
    out = []
    for item in text.split():
        if ">" not in item:
            raise ValueError(f"{item!r}: write replacements as from>to, e.g. ő>ö")
        a, b = item.split(">", 1)
        out.append((a, b))
    return tuple(out)


def render_conf(s: AanavSettings) -> bytes:
    lines = [
        "# Android Auto turn-by-turn: libnac-aanav.so in the NAC's Android Auto service.",
        "# Applied at every boot by start.d/65-aanav.sh (it restarts the Android Auto service once",
        "# when something changes). To apply a change now: sh /Data/mnt-wt/custom/start.d/65-aanav.sh",
        "# Written by nac-uart-manager (Tasks > Android Auto turn-by-turn: settings); edits by hand are fine.",
        "",
    ]
    for key in SWITCHES + ("CLUSTER_OFFSET",):
        line = f"{key}={getattr(s, key)}"
        lines.append(f"{line:<18} # {HELP[key]}")
    lines += [
        "",
        "# Street name replacements (with STREET_MAP=1), one per line: MAP=from>to, UTF-8. For letters",
        "# a display can't draw: the bench MATT shows \"ő\" as \"_\". No MAP line at all: these defaults.",
    ]
    lines += [f"MAP={a}>{b}" for a, b in s.MAP] or ["MAP=               # (no replacements)"]
    return ("\n".join(lines) + "\n").encode()


def _value(raw: str) -> tuple[str, str] | None:
    """KEY, value of a line as the C side reads it: a '#' after a blank starts a comment."""
    line = raw.strip()
    if not line or line.startswith("#") or "=" not in line:
        return None
    for i in range(1, len(line)):
        if line[i] == "#" and line[i - 1] in " \t":
            line = line[:i]
            break
    key, value = line.split("=", 1)
    return key.strip(), value.strip()


def parse_conf(text: str) -> AanavSettings:
    """Read the file the way the script and nac-appserver do: KEY=0|1, the last one
    wins, anything else ignored (the defaults stay); MAP=from>to lines replace the
    default table (only valid ones count)."""
    s = AanavSettings()
    entries: list[tuple[str, str]] = []
    seen_map = False
    for raw in text.splitlines():
        kv = _value(raw)
        if not kv:
            continue
        key, value = kv
        if key in SWITCHES and value[:1] in ("0", "1"):
            setattr(s, key, int(value[0]))
        elif key == "CLUSTER_OFFSET" and value.isascii() and value.isdigit() and int(value) <= OFFSET_MAX:
            s.CLUSTER_OFFSET = int(value)
        elif key == "MAP":
            seen_map = True
            if ">" in value:
                a, b = value.split(">", 1)
                if a and len(a.encode()) <= MAP_TEXT_BYTES and len(b.encode()) <= MAP_TEXT_BYTES                         and len(entries) < MAP_MAX:
                    entries.append((a, b))
    if seen_map:
        s.MAP = tuple(entries)
    return s


@dataclass
class AanavStatus:
    installed: bool = False       # the library is there
    script: bool = False          # the boot script is there
    dropin: bool = False          # the /run drop-in exists
    hooked_pid: str = ""          # the Android Auto service's pid, if it has the hook loaded
    service_pid: str = ""
    state: str = ""               # the script's last result
    failed: bool = False          # a hook build is marked as failed


# --- commands run on the NAC ---------------------------------------------------------

def read_conf_command() -> str:
    """Prints the settings file after an AN_CONF marker, or AN_NO_CONF."""
    c = shell_quote(CONF)
    return f"if [ -f {c} ]; then echo AN_CONF; cat {c}; else echo AN_NO_CONF; fi"


def parse_read_conf(output: str) -> AanavSettings | None:
    lines = [line.rstrip() for line in output.splitlines()]
    if "AN_CONF" not in lines:
        return None
    return parse_conf("\n".join(lines[lines.index("AN_CONF") + 1:]))


def status_command() -> str:
    return (f"[ -f {shell_quote(LIB)} ] && echo AN_INSTALLED; "
            f"[ -f {shell_quote(START)} ] && echo AN_SCRIPT; "
            f"[ -f {shell_quote(DROPIN)} ] && echo AN_DROPIN; "
            f"[ -f {shell_quote(FAILED)} ] && echo AN_FAILED; "
            "p=$(pidof conn_AndroidAutoProjection.out | cut -d' ' -f1); "
            '[ -n "$p" ] && echo "AN_SERVICE=$p"; '
            '[ -n "$p" ] && grep -q libnac-aanav /proc/$p/maps 2>/dev/null && echo "AN_HOOKED=$p"; '
            f'echo "AN_STATE=$(cat {shell_quote(STATE)} 2>/dev/null)"')


def parse_status(output: str) -> AanavStatus:
    st = AanavStatus()
    for line in output.splitlines():
        line = line.strip()
        if line == "AN_INSTALLED":
            st.installed = True
        elif line == "AN_SCRIPT":
            st.script = True
        elif line == "AN_DROPIN":
            st.dropin = True
        elif line == "AN_FAILED":
            st.failed = True
        elif line.startswith("AN_SERVICE="):
            st.service_pid = line.split("=", 1)[1]
        elif line.startswith("AN_HOOKED="):
            st.hooked_pid = line.split("=", 1)[1]
        elif line.startswith("AN_STATE="):
            st.state = line.split("=", 1)[1]
    return st


def apply_command(retry_failed: bool = True) -> str:
    """Run the boot script now (it restarts the Android Auto service only when the
    settings ask for a change), then the status. *retry_failed*: forget a build
    marked as failed first, so it is tried again."""
    forget = f"rm -f {shell_quote(FAILED)}; " if retry_failed else ""
    return (f"{forget}mkdir -p /tmp/nac-custom && sh {shell_quote(START)} > {shell_quote(LOG)} 2>&1; "
            "echo AN_APPLIED; " + status_command())


WIRELESS_LIB = "/Data/mnt-wt/custom/bin/libnac-aawifi.so"  # nac_manager.aawifi.LIB


def remove_command(keep_settings: bool = True) -> str:
    """Take the hook out of the service (restart only if it has it), delete the files.
    While wireless Android Auto is installed, 65-aanav.sh stays (it loads that hook
    too) and is run again without libnac-aanav.so instead."""
    files = [LIB, MON, FAILED, DESCRIPTION, DESCRIPTION + ".bak"] + ([] if keep_settings else [CONF])
    q = " ".join(shell_quote(f) for f in files)
    return (f"if [ -f {shell_quote(WIRELESS_LIB)} ]; then "
            f"rm -f {q} {shell_quote(STATE)}; "
            "p=$(pidof conn_AndroidAutoProjection.out | cut -d' ' -f1); "
            '[ -n "$p" ] && grep -q libnac-aanav /proc/$p/maps 2>/dev/null && echo AN_RESTARTED; '
            f"sh {shell_quote(START)} > {shell_quote(LOG)} 2>&1; "
            f"else rm -f {shell_quote(DROPIN)}; systemctl daemon-reload; "
            "p=$(pidof conn_AndroidAutoProjection.out | cut -d' ' -f1); "
            '[ -n "$p" ] && grep -q libnac-aanav /proc/$p/maps 2>/dev/null && '
            f"systemctl restart {UNIT} && echo AN_RESTARTED; "
            f"rm -f {q} {shell_quote(START)} {shell_quote(START)}.bak {shell_quote(STATE)}; fi; "
            f"rmdir {shell_quote(DESCRIPTION.rsplit('/', 1)[0])} 2>/dev/null; echo AN_REMOVED")
