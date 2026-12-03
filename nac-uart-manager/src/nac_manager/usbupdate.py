"""USB updates: the updater on the NAC that installs, updates and removes apps
from a USB stick (start.d/40-usbupdate.sh; see USB_UPDATE_PLAN.md). This module
knows its files, the apps and their files, and the records the updater keeps,
so the manager's own installs can write the same records.

On the NAC:
    /Data/mnt-wt/custom/start.d/40-usbupdate.sh    the updater (a loop, started at every boot)
    /Data/mnt-wt/custom/apps/<app>/VERSION         the installed version of each app
    /Data/mnt-wt/custom/apps/<app>/FILES           its files, one path under custom/ per line
    /Data/mnt-wt/custom/update.log                 what each stick did
    /tmp/nac-usbupdate.pid                         pid of the running loop
    /tmp/nac-custom/40-usbupdate.log               its log
"""

from __future__ import annotations

from dataclasses import dataclass, field

from nac_manager.shell.quoting import shell_quote

CUSTOM = "/Data/mnt-wt/custom"
SCRIPT = CUSTOM + "/start.d/40-usbupdate.sh"
APPS_DIR = CUSTOM + "/apps"
UPDATE_LOG = CUSTOM + "/update.log"
PIDFILE = "/tmp/nac-usbupdate.pid"
LOG = "/tmp/nac-custom/40-usbupdate.log"
ME = "usbupdate"

# Which files belong to which app, as paths under /Data/mnt-wt/custom (the
# packages of tools/make_usb_update.py hold exactly these). bin/ and start.d/
# are installed executable, etc/ only where it is missing (the user's
# settings), share/ as data that updates (e.g. share/<app>/settings, what the
# NAC settings page shows: NAC_SETTINGS_PLAN.md). Not apps:
# start.d/50-ssh.sh (SSH stays as the manager set it up) and the bench tools
# nac-liveview and nac-vucspy (the manager copies those itself).
APPS: dict[str, list[str]] = {
    "usbupdate": ["start.d/40-usbupdate.sh"],
    # share/appserver/nac-page.js: the NAC settings page (webapp-nac), served by nac-appserver
    "appserver": ["bin/nac-appserver", "bin/nac-urlpsa", "start.d/60-appserver.sh",
                  "share/appserver/nac-page.js"],
    "topswipe": ["bin/nac-topswipe", "start.d/70-topswipe.sh", "etc/topswipe.conf",
                 "share/topswipe/settings"],
    "aanav": ["bin/libnac-aanav.so", "bin/nac-aanavmon", "start.d/65-aanav.sh", "etc/aanav.conf",
              "share/aanav/settings"],
    # wireless Android Auto: its hook is loaded by start.d/65-aanav.sh, which belongs to
    # "aanav" (one app per file): a stick install needs the aanav package too
    "aawifi": ["bin/libnac-aawifi.so", "bin/nac-aawifi", "bin/aawifi-helper.sh", "start.d/66-aawifi.sh",
               "etc/aawifi.conf", "share/aawifi/settings"],
}

# The version recorded for an app the manager installed: not a number, so any
# package on a stick counts as different and installs.
MANAGER_VERSION = "manager"


def files_of(app: str) -> list[str]:
    """The app's files in the order the updater writes FILES (sorted)."""
    return sorted(APPS[app])


# --- commands run on the NAC ---------------------------------------------------------

def record_command(app: str) -> str:
    """Write apps/<app>/ as the updater would after an install: FILES, no
    remove.sh, VERSION last. Prints USB_RECORDED."""
    d = shell_quote(f"{APPS_DIR}/{app}")
    files = " ".join(shell_quote(f) for f in files_of(app))
    return (f"D={d}; mkdir -p \"$D\" && printf '%s\\n' {files} > \"$D/FILES.new\" && "
            'mv -f "$D/FILES.new" "$D/FILES" && rm -f "$D/remove.sh" && '
            f'echo {MANAGER_VERSION} > "$D/VERSION.new" && mv -f "$D/VERSION.new" "$D/VERSION" && '
            "sync && echo USB_RECORDED")


def forget_command(app: str) -> str:
    """Delete apps/<app>/ (the app was removed). Prints USB_FORGOTTEN."""
    return f"rm -rf {shell_quote(f'{APPS_DIR}/{app}')} && echo USB_FORGOTTEN"


def status_command() -> str:
    """Prints UU_INSTALLED if the updater is there, UU_RUNNING=<pid> or
    UU_STOPPED, and UU_APP=<app> <version> for each app record."""
    p = shell_quote(PIDFILE)
    return (f"[ -f {shell_quote(SCRIPT)} ] && echo UU_INSTALLED; "
            f"pid=$(cat {p} 2>/dev/null); "
            'if [ -n "$pid" ] && grep -q 40-usbupdate /proc/$pid/cmdline 2>/dev/null; '
            'then echo "UU_RUNNING=$pid"; else echo UU_STOPPED; fi; '
            f"for d in {shell_quote(APPS_DIR)}/*; do [ -d \"$d\" ] && "
            'echo "UU_APP=${d##*/} $(head -n 1 "$d/VERSION" 2>/dev/null)"; done; true')


def start_command() -> str:
    """Start the loop now the way the boot does (detached, output to its log)."""
    return (f"mkdir -p /tmp/nac-custom && setsid sh {shell_quote(SCRIPT)} > {shell_quote(LOG)} 2>&1 "
            "< /dev/null & sleep 1; " + status_command())


def stop_command() -> str:
    p = shell_quote(PIDFILE)
    return (f"pid=$(cat {p} 2>/dev/null); "
            'if [ -n "$pid" ] && grep -q 40-usbupdate /proc/$pid/cmdline 2>/dev/null; '
            'then kill $pid; sleep 1; echo "UU_STOPPED_PID=$pid"; fi; '
            f"rm -f {p}")


def selftest_command() -> str:
    return f"sh {shell_quote(SCRIPT)} --selftest 2>&1"


def remove_command() -> str:
    files = " ".join(shell_quote(SCRIPT + s) for s in ("", ".bak", ".old", ".tmp"))
    return f"rm -f {files}; {forget_command(ME)}; echo UU_REMOVED"


@dataclass
class Status:
    installed: bool = False
    running: str = ""
    apps: dict[str, str] = field(default_factory=dict)  # app -> recorded version ('' if none)


def parse_status(output: str) -> Status:
    s = Status()
    for line in output.splitlines():
        line = line.strip()
        if line == "UU_INSTALLED":
            s.installed = True
        elif line.startswith("UU_RUNNING="):
            s.running = line.split("=", 1)[1]
        elif line.startswith("UU_APP="):
            app, _, version = line[7:].partition(" ")
            s.apps[app] = version.strip()
    return s


def record(runner, app: str) -> str:
    """Write the app's record after a manager install; a short note for the
    task's result (a failure doesn't fail the install)."""
    r = runner.run(record_command(app), timeout=10.0)
    if "USB_RECORDED" in r.stdout:
        return f"recorded ({APPS_DIR}/{app}): a USB stick can update or remove it"
    return f"NOT recorded ({r.stdout.strip() or 'no answer'}): USB updates still install over it"


def forget(runner, app: str) -> None:
    runner.run(forget_command(app), timeout=10.0)
