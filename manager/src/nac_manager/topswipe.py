"""Swipe volume (nac-topswipe): drag along the top bar of the NAC's screen to
change the volume. The program is nac/apps/topswipe/src/ (C, runs on the NAC);
this module knows its settings file and how to install, configure and stop it.

On the NAC:
    /Data/mnt-wt/custom/bin/nac-topswipe          the program
    /Data/mnt-wt/custom/start.d/70-topswipe.sh    starts it at every boot
    /Data/mnt-wt/custom/etc/topswipe.conf         its settings (KEY=value)
    /tmp/nac-topswipe.pid                          pid of the running program
    /tmp/nac-custom/70-topswipe.log                its log (after a boot)

The manager and the NAC page use the settings description shipped with the
app. tests/test_topswipe.py checks it against nac/apps/topswipe/src/gesture.c.
"""

from __future__ import annotations

from dataclasses import dataclass, fields

from nac_manager import remote_files
from nac_manager.shell.quoting import shell_quote

BIN = "/Data/mnt-wt/custom/bin/nac-topswipe"
START = "/Data/mnt-wt/custom/start.d/70-topswipe.sh"
CONF = "/Data/mnt-wt/custom/etc/topswipe.conf"
# What the NAC settings page shows for these settings (NAC_SETTINGS_PLAN.md)
DESCRIPTION = "/Data/mnt-wt/custom/share/topswipe/settings"
PIDFILE = "/tmp/nac-topswipe.pid"
LOG = "/tmp/nac-custom/70-topswipe.log"

SCREEN_W, SCREEN_H = 1920, 720


@dataclass
class Setting:
    key: str
    default: int | str
    label: str
    lo: int = 0
    hi: int = 0
    choices: tuple[str, ...] = ()  # for text settings


def _read_description() -> list[Setting]:
    settings = []
    for raw in remote_files.read(DESCRIPTION).decode("utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "title=", "file=", "apply=")):
            continue
        key, kind, limits, default, label = line.split(maxsplit=4)
        if len(label) < 2 or not (label.startswith('"') and label.endswith('"')):
            raise ValueError(f"{DESCRIPTION}: {key} needs a quoted label")
        label = label[1:-1]
        if kind == "enum":
            settings.append(Setting(key, default, label, choices=tuple(limits.split("|"))))
        elif kind == "bool" and limits == "-":
            settings.append(Setting(key, int(default), label, 0, 1))
        elif kind == "int":
            lo, hi = map(int, limits.split(".."))
            settings.append(Setting(key, int(default), label, lo, hi))
        else:
            raise ValueError(f"{DESCRIPTION}: unsupported type or range for {key}")
    return settings


SETTINGS = _read_description()
BY_KEY = {s.key: s for s in SETTINGS}

# Extra context for people editing topswipe.conf by hand.
CONF_COMMENTS = {
    "ENABLED": "0 = ignore all gestures (and don't start at boot)",
    "ZONE_X0": "area where a drag must start, screen pixels",
    "ZONE_X1": "right edge (exclusive): the clock is left alone",
    "ZONE_Y1": "bottom edge (exclusive): the top bar",
    "AXIS": "x = drag left/right, y = drag up/down",
    "INVERT": "1 = swap the directions",
    "STEP_PX": "movement per volume step",
    "DEADZONE_PX": "movement ignored before the first step",
    "MAX_STEPS": "cap per touch report (knob notches), so a fast flick can't jump too far",
}


@dataclass
class TopswipeSettings:
    ENABLED: int = int(BY_KEY["ENABLED"].default)
    ZONE_X0: int = int(BY_KEY["ZONE_X0"].default)
    ZONE_X1: int = int(BY_KEY["ZONE_X1"].default)
    ZONE_Y0: int = int(BY_KEY["ZONE_Y0"].default)
    ZONE_Y1: int = int(BY_KEY["ZONE_Y1"].default)
    AXIS: str = str(BY_KEY["AXIS"].default)
    INVERT: int = int(BY_KEY["INVERT"].default)
    STEP_PX: int = int(BY_KEY["STEP_PX"].default)
    DEADZONE_PX: int = int(BY_KEY["DEADZONE_PX"].default)
    MAX_STEPS: int = int(BY_KEY["MAX_STEPS"].default)

    def errors(self) -> dict[str, str]:
        """{key: problem} for values the program would reject."""
        errs: dict[str, str] = {}
        for f in fields(self):
            s = BY_KEY[f.name]
            v = getattr(self, f.name)
            if s.choices:
                if v not in s.choices:
                    errs[f.name] = " or ".join(s.choices)
            elif not isinstance(v, int) or not s.lo <= v <= s.hi:
                errs[f.name] = f"{s.lo}..{s.hi}"
        if not errs.get("ZONE_X0") and not errs.get("ZONE_X1") and self.ZONE_X0 >= self.ZONE_X1:
            errs["ZONE_X1"] = "must be greater than ZONE_X0"
        if not errs.get("ZONE_Y0") and not errs.get("ZONE_Y1") and self.ZONE_Y0 >= self.ZONE_Y1:
            errs["ZONE_Y1"] = "must be greater than ZONE_Y0"
        return errs


def render_conf(s: TopswipeSettings) -> bytes:
    """The settings file, with a comment per setting."""
    lines = [
        "# nac-topswipe settings: change the volume by dragging along the top bar.",
        f"# Screen pixels ({SCREEN_W}x{SCREEN_H}). A drag must start inside the zone; taps do nothing.",
        "# Re-read without a restart: kill -HUP $(cat /tmp/nac-topswipe.pid)",
        "# Written by nac-uart-manager (Tasks > Swipe volume: settings); edits by hand are fine.",
        "",
    ]
    for f in fields(s):
        help_ = CONF_COMMENTS.get(f.name)
        line = f"{f.name}={getattr(s, f.name)}"
        lines.append(f"{line:<18} # {help_}" if help_ else line)
    return ("\n".join(lines) + "\n").encode()


def parse_conf(text: str) -> TopswipeSettings:
    """Read a settings file the way the program does: unknown keys (and the
    old METHOD, SINK, FEEDBACK) and invalid values are ignored (the defaults
    stay)."""
    s = TopswipeSettings()
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if "=" not in line:
            continue
        key, value = (p.strip().strip("\"'") for p in line.split("=", 1))
        if key not in BY_KEY:
            continue
        if BY_KEY[key].choices:
            if value in BY_KEY[key].choices:
                setattr(s, key, value)
            continue
        try:
            v = int(value)
        except ValueError:
            continue
        if BY_KEY[key].lo <= v <= BY_KEY[key].hi:
            setattr(s, key, v)
    return s


# --- commands run on the NAC ---------------------------------------------------------

def read_conf_command() -> str:
    """Prints the settings file after a TS_CONF marker, or TS_NO_CONF."""
    c = shell_quote(CONF)
    return f"if [ -f {c} ]; then echo TS_CONF; cat {c}; else echo TS_NO_CONF; fi"


def parse_read_conf(output: str) -> TopswipeSettings | None:
    """The settings from read_conf_command()'s output; None if there's no file."""
    lines = [line.rstrip() for line in output.splitlines()]
    if "TS_CONF" not in lines:
        return None
    return parse_conf("\n".join(lines[lines.index("TS_CONF") + 1:]))


def status_command() -> str:
    """Prints TS_RUNNING=<pid> or TS_STOPPED, TS_INSTALLED if the program is there."""
    p = shell_quote(PIDFILE)
    return (f"[ -x {shell_quote(BIN)} ] && echo TS_INSTALLED; "
            f"pid=$(cat {p} 2>/dev/null); "
            'if [ -n "$pid" ] && grep -q nac-topswipe /proc/$pid/cmdline 2>/dev/null; '
            'then echo "TS_RUNNING=$pid"; else echo TS_STOPPED; fi')


def start_command() -> str:
    """Start it now the way the boot does (detached, output to the boot log)."""
    return (f"mkdir -p /tmp/nac-custom && setsid sh {shell_quote(START)} > {shell_quote(LOG)} 2>&1 "
            "< /dev/null & sleep 1; " + status_command())


def reload_command() -> str:
    p = shell_quote(PIDFILE)
    return (f"pid=$(cat {p} 2>/dev/null); "
            'if [ -n "$pid" ] && grep -q nac-topswipe /proc/$pid/cmdline 2>/dev/null; '
            'then kill -HUP $pid && echo TS_RELOADED; else echo TS_NOT_RUNNING; fi')


def stop_command() -> str:
    p = shell_quote(PIDFILE)
    return (f"pid=$(cat {p} 2>/dev/null); "
            'if [ -n "$pid" ] && grep -q nac-topswipe /proc/$pid/cmdline 2>/dev/null; '
            'then kill $pid; sleep 1; echo "TS_STOPPED_PID=$pid"; fi; '
            f"rm -f {p}")


def remove_command(keep_settings: bool = True) -> str:
    files = [BIN, START, DESCRIPTION] + ([] if keep_settings else [CONF])
    return (f"rm -f {' '.join(shell_quote(f) for f in files)} {shell_quote(START)}.bak; "
            f"rmdir {shell_quote(DESCRIPTION.rsplit('/', 1)[0])} 2>/dev/null; echo TS_REMOVED")
