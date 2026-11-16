"""Reboot the NAC.

/sbin/reboot on the NAC is /usr/bin/nsm-reboot: it asks the Node State
Manager (over D-Bus) for the reboot, so the apps shut down the way they do
when the car switches off. It is started in its own session two seconds
later, so the command returns first (over SSH, the connection is then
closed cleanly instead of breaking mid-command).
"""

from __future__ import annotations

import time
from typing import Any

from nac_manager.actions.base import Action, ActionParam, ActionPlan
from nac_manager.actions.registry import register
from nac_manager.models import ActionStatus, DangerLevel, JournalEntry, Reversibility

REBOOT = "/sbin/reboot"
# nsm-reboot needs this: the services get it from systemd, a login shell
# doesn't, and the library's default socket (/var/run/dbus/...) doesn't
# exist on the NAC ("Failed to connect to dbus").
BUS = "DBUS_SYSTEM_BUS_ADDRESS=unix:path=/run/dbus/system_bus_socket"
DELAY_S = 2
LOG = "/tmp/nac-reboot.log"
MARK = "NAC_REBOOT_REQUESTED"
CHECKED = "NAC_REBOOT_CHECKED"


def reboot_command() -> str:
    """Sync, then reboot in DELAY_S seconds, detached from this shell; its
    output goes to LOG. Prints NAC_REBOOT_REQUESTED, or NAC_REBOOT_MISSING."""
    return (f"if [ -x {REBOOT} ]; then sync; rm -f {LOG}; "
            f"setsid sh -c 'sleep {DELAY_S}; {BUS} {REBOOT} >{LOG} 2>&1; echo rc=$? >>{LOG}' "
            f"</dev/null >/dev/null 2>&1 & echo {MARK}; else echo NAC_REBOOT_MISSING; fi")


def check_command() -> str:
    """A few seconds after the request: what the reboot command said. When
    the NAC is shutting down this doesn't get an answer, which is fine."""
    return f"sleep {DELAY_S + 3}; cat {LOG} 2>/dev/null; echo {CHECKED}"


def failure(output: str) -> str:
    """The reboot command's error, from check_command()'s output ("" = none
    seen: it is shutting down)."""
    lines = [line.strip() for line in output.splitlines()
             if line.strip() and line.strip() != CHECKED]
    rc = next((line[3:] for line in lines if line.startswith("rc=")), None)
    if rc is None or rc == "0":
        return ""
    said = "; ".join(line for line in lines if not line.startswith("rc="))
    return f"the reboot command failed (rc {rc}){': ' + said if said else ''}"


@register
class RebootNac(Action):
    id = "nac_reboot"
    name = "Reboot the NAC"
    description = "Restart the head unit (nsm-reboot, a clean shutdown and start)"
    category = "system"
    danger = DangerLevel.HIGH
    reversibility = Reversibility.IRREVERSIBLE
    params: list[ActionParam] = []

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        return ActionPlan(
            nac_commands=["sync", f"in {DELAY_S} s: {REBOOT} (-> nsm-reboot)"],
            undo_commands=["(none: the NAC restarts)"],
            warnings=["The screen goes dark and the unit restarts; it takes about a minute.",
                      "Everything in /tmp is gone afterwards: SSH comes back only if it is kept "
                      "after reboot (Enable SSH access > Keep after reboot); otherwise only the "
                      "UART reaches the NAC."],
            description="Reboot the NAC",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        r = self._runner.run(reboot_command(), timeout=15.0)
        if MARK in r.stdout:
            try:  # did it start? An error is in the log; no answer means it is shutting down
                check = self._runner.run(check_command(), timeout=15.0).stdout
            except Exception:  # noqa: BLE001  the connection went down with the NAC
                check = ""
            error = failure(check)
            if error:
                journal.status, journal.error = ActionStatus.FAILED, error
            else:
                journal.status = ActionStatus.VERIFIED
                journal.after_state = {"note": "rebooting; reconnect in about a minute"}
        else:
            journal.status = ActionStatus.FAILED
            journal.error = ("no reboot command on the NAC" if "NAC_REBOOT_MISSING" in r.stdout
                             else f"the reboot wasn't started: {r.stdout.strip()[-200:] or 'no answer'}")
        journal.duration = time.time() - start
        return journal
