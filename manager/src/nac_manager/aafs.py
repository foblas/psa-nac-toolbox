"""Android Auto full screen: the phone's picture across the whole 1920x720
screen instead of a 1200-wide window (nac/apps/aafs/src/, docs/research/AA_FULLSCREEN.md).
This module knows the settings file and the commands to install, apply and
remove it.

On the NAC:
    /Data/mnt-wt/custom/bin/libnac-aafs.so    patches AndroidAutoApp's visible area as it starts
                                              (LD_PRELOAD, by a systemd drop-in in /run)
    /Data/mnt-wt/custom/start.d/64-aafs.sh    the cfg over /home/root, the drop-in and the
                                              restarts, at every boot; all undone when off
    /Data/mnt-wt/custom/etc/aafs.conf         the settings (FULLSCREEN)
    /Data/mnt-wt/custom/etc/aafs.failed       AndroidAutoApp didn't stay up with this build
    /Data/mnt-wt/custom/share/aafs/settings   what the NAC settings page shows (the on/off switch)
    /tmp/nac-aafs.state                       64-aafs.sh's last result
    /tmp/nac-aafs.log                         the library's report (one line per start)
"""

from __future__ import annotations

from dataclasses import dataclass

from nac_manager.shell.quoting import shell_quote

CUSTOM = "/Data/mnt-wt/custom"
LIB = f"{CUSTOM}/bin/libnac-aafs.so"
START = f"{CUSTOM}/start.d/64-aafs.sh"
CONF = f"{CUSTOM}/etc/aafs.conf"
FAILED = f"{CUSTOM}/etc/aafs.failed"
DESCRIPTION = f"{CUSTOM}/share/aafs/settings"
DROPIN = "/run/systemd/system/ovip-sys-connsrv-androidauto.service.d/50-aafs.conf"
HOME = "/home/root"
COLUMNS_QML = ("/media/datastore/ui/HMIApplications/UIFramework/UIFwkApplications/HMIInternalApplication/qml/"
               "StatusBar/LWHDScreenUILogicZ5.qml",
               "/media/datastore/ui/HMIApplications/UIFramework/UIFwkApplications/HMIInternalApplication/qml/"
               "StatusBar/RWHDScreenUILogicZ5.qml")
STATE = "/tmp/nac-aafs.state"
LOG = "/tmp/nac-aafs.log"
START_LOG = "/tmp/nac-custom/64-aafs.log"

HELP = {
    "FULLSCREEN": "1 = Android Auto on the whole screen (switching restarts AndroidAutoApp and Bluetooth)",
    "HIDE_COLUMNS": "1 = the side columns move away while Android Auto is in front (with FULLSCREEN=1)",
}
KEYS = tuple(HELP)


@dataclass
class AafsSettings:
    FULLSCREEN: int = 0
    HIDE_COLUMNS: int = 1

    def errors(self) -> dict[str, str]:
        return {key: "0 or 1" for key in KEYS if getattr(self, key) not in (0, 1)}


def render_conf(s: AafsSettings) -> bytes:
    lines = [
        "# Android Auto full screen: the phone's picture across the whole screen.",
        "# Applied at every boot by start.d/64-aafs.sh (firmware 42.01.72.32 only). To apply a",
        "# change now: sh /Data/mnt-wt/custom/start.d/64-aafs.sh",
        "# Written by nac-uart-manager (Tasks > Android Auto full screen: settings); edits by hand are fine.",
        "",
    ]
    for key in KEYS:
        line = f"{key}={getattr(s, key)}"
        lines.append(f"{line:<18} # {HELP[key]}")
    return ("\n".join(lines) + "\n").encode()


def parse_conf(text: str) -> AafsSettings:
    """As the script reads it: KEY=0|1, the last one wins, anything else keeps the default."""
    s = AafsSettings()
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("#") or "=" not in line:
            continue
        key, value = (x.strip() for x in line.split("=", 1))
        if key in KEYS and value[:1] in ("0", "1"):
            setattr(s, key, int(value[0]))
    return s


@dataclass
class AafsStatus:
    installed: bool = False   # the library is there
    script: bool = False      # 64-aafs.sh is there
    mounted: bool = False     # the cfg is mounted over /home/root
    dropin: bool = False      # AndroidAutoApp's drop-in is there
    patched_pid: str = ""     # AndroidAutoApp's pid, if the library reported it patched
    columns: bool = False     # both side columns' copies are mounted
    failed: bool = False
    state: str = ""

    @property
    def anything_on(self) -> bool:
        return self.mounted or self.dropin or bool(self.patched_pid) or self.columns


# --- commands run on the NAC ---------------------------------------------------------

def read_conf_command() -> str:
    c = shell_quote(CONF)
    return f"if [ -f {c} ]; then echo AF_CONF; cat {c}; else echo AF_NO_CONF; fi"


def parse_read_conf(output: str) -> AafsSettings | None:
    lines = [line.rstrip() for line in output.splitlines()]
    if "AF_CONF" not in lines:
        return None
    return parse_conf("\n".join(lines[lines.index("AF_CONF") + 1:]))


def status_command() -> str:
    return (f"[ -f {shell_quote(LIB)} ] && echo AF_INSTALLED; "
            f"[ -f {shell_quote(START)} ] && echo AF_SCRIPT; "
            f"[ -f {shell_quote(FAILED)} ] && echo AF_FAILED; "
            f"[ -f {shell_quote(DROPIN)} ] && echo AF_DROPIN; "
            f"grep -q ' {HOME} ' /proc/mounts && echo AF_MOUNTED; "
            # /proc/mounts has the real path (/media is a link)
            f'grep -qF " $(readlink -f {COLUMNS_QML[0]})" /proc/mounts && '
            f'grep -qF " $(readlink -f {COLUMNS_QML[1]})" /proc/mounts && echo AF_COLUMNS; '
            "p=$(pidof AndroidAutoApp | cut -d' ' -f1); "
            f'[ -n "$p" ] && grep -q libnac-aafs /proc/$p/maps 2>/dev/null && '
            f'grep -qE "^pid=$p (patched|already) " {shell_quote(LOG)} 2>/dev/null && echo "AF_PATCHED=$p"; '
            f'echo "AF_STATE=$(cat {shell_quote(STATE)} 2>/dev/null)"')


def parse_status(output: str) -> AafsStatus:
    st = AafsStatus()
    flags = {"AF_INSTALLED": "installed", "AF_SCRIPT": "script", "AF_FAILED": "failed",
             "AF_DROPIN": "dropin", "AF_MOUNTED": "mounted", "AF_COLUMNS": "columns"}
    for line in output.splitlines():
        line = line.strip()
        if line in flags:
            setattr(st, flags[line], True)
        elif line.startswith("AF_PATCHED="):
            st.patched_pid = line.split("=", 1)[1]
        elif line.startswith("AF_STATE="):
            st.state = line.split("=", 1)[1]
    return st


def apply_command(retry_failed: bool = True) -> str:
    """Run 64-aafs.sh now (it restarts only on a change), then the status.
    *retry_failed*: forget a build marked as failed first."""
    forget = f"rm -f {shell_quote(FAILED)}; " if retry_failed else ""
    return (f"{forget}mkdir -p /tmp/nac-custom && "
            f"sh {shell_quote(START)} > {shell_quote(START_LOG)} 2>&1; "
            "echo AF_APPLIED; " + status_command())


def remove_command(keep_settings: bool = True) -> str:
    """Switch it off (64 with FULLSCREEN=0 undoes everything) and delete the files."""
    c, s = shell_quote(CONF), shell_quote(START)
    files = [LIB, START, FAILED, DESCRIPTION] + ([] if keep_settings else [CONF])
    return (f"if [ -f {s} ]; then [ -f {c} ] && cp {c} {c}.keep; "
            f"printf 'FULLSCREEN=0\\n' > {c}; sh {s} > {shell_quote(START_LOG)} 2>&1; "
            f"[ -f {c}.keep ] && mv -f {c}.keep {c} || rm -f {c}; fi; "
            f"rm -f {' '.join(shell_quote(f) for f in files)} {s}.bak {shell_quote(STATE)}; "
            f"rmdir {shell_quote(DESCRIPTION.rsplit('/', 1)[0])} 2>/dev/null; "
            "echo AF_REMOVED")
