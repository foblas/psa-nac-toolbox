"""Android Auto turn-by-turn (libnac-aanav.so): a hook in the NAC's Android Auto
service that fills in the turn callbacks the service leaves out, so the phone
sends its turns and distances (nac_src/aanav/, nac_src/ANDROID_AUTO.md).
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

from dataclasses import dataclass, fields

from nac_manager.shell.quoting import shell_quote

LIB = "/Data/mnt-wt/custom/bin/libnac-aanav.so"
MON = "/Data/mnt-wt/custom/bin/nac-aanavmon"
START = "/Data/mnt-wt/custom/start.d/65-aanav.sh"
CONF = "/Data/mnt-wt/custom/etc/aanav.conf"
FAILED = "/Data/mnt-wt/custom/etc/aanav.failed"
DROPIN = "/run/systemd/system/oip-pi-androidauto.service.d/50-aanav.conf"
STATE = "/tmp/nac-aanav.state"
LOG = "/tmp/nac-custom/65-aanav.log"
UNIT = "oip-pi-androidauto.service"

HELP = {
    "ENABLED": "1 = load the hook, so the phone sends its turns (nac-appserver: navigation.json)",
    "START": "1 = also ask the phone to start the feed (not needed with the phones tried)",
    "CLUSTER": "1 = also show the turns on the car's displays (CAN 0x169, street name; nac-appserver)",
}


@dataclass
class AanavSettings:
    ENABLED: int = 1
    START: int = 0
    CLUSTER: int = 0

    def errors(self) -> dict[str, str]:
        return {f.name: "0 or 1" for f in fields(self) if getattr(self, f.name) not in (0, 1)}


def render_conf(s: AanavSettings) -> bytes:
    lines = [
        "# Android Auto turn-by-turn: libnac-aanav.so in the NAC's Android Auto service.",
        "# Applied at every boot by start.d/65-aanav.sh (it restarts the Android Auto service once",
        "# when something changes). To apply a change now: sh /Data/mnt-wt/custom/start.d/65-aanav.sh",
        "# Written by nac-uart-manager (Tasks > Android Auto turn-by-turn: settings); edits by hand are fine.",
        "",
    ]
    for f in fields(s):
        line = f"{f.name}={getattr(s, f.name)}"
        lines.append(f"{line:<18} # {HELP[f.name]}")
    return ("\n".join(lines) + "\n").encode()


def parse_conf(text: str) -> AanavSettings:
    """Read the file the way the script does: KEY=0|1, the last one wins, anything
    else ignored (the defaults stay)."""
    s = AanavSettings()
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if "=" not in line:
            continue
        key, value = (p.strip() for p in line.split("=", 1))
        if key in HELP and value[:1] in ("0", "1"):
            setattr(s, key, int(value[0]))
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


def remove_command(keep_settings: bool = True) -> str:
    """Take the hook out of the service (restart only if it has it), delete the files."""
    files = [LIB, MON, START, FAILED] + ([] if keep_settings else [CONF])
    return (f"rm -f {shell_quote(DROPIN)}; systemctl daemon-reload; "
            "p=$(pidof conn_AndroidAutoProjection.out | cut -d' ' -f1); "
            '[ -n "$p" ] && grep -q libnac-aanav /proc/$p/maps 2>/dev/null && '
            f"systemctl restart {UNIT} && echo AN_RESTARTED; "
            f"rm -f {' '.join(shell_quote(f) for f in files)} {shell_quote(START)}.bak {shell_quote(STATE)}; "
            "echo AN_REMOVED")
