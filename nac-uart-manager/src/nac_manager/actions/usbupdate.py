"""USB updates: install and remove the updater. See nac_manager.usbupdate."""

from __future__ import annotations

import time
from typing import Any

from nac_manager import remote_files
from nac_manager import usbupdate as uu
from nac_manager.actions.base import Action, ActionPlan
from nac_manager.actions.registry import register
from nac_manager.models import ActionStatus, DangerLevel, JournalEntry, Reversibility
from nac_manager.permanent_ssh import parse_status as parse_pssh_status
from nac_manager.permanent_ssh import status_command as pssh_status_command
from nac_manager.shell.quoting import shell_quote


def _fail(journal: JournalEntry, start: float, error: str) -> JournalEntry:
    journal.status = ActionStatus.FAILED
    journal.error = error
    journal.duration = time.time() - start
    return journal


@register
class InstallUsbUpdate(Action):
    id = "usbupdate_install"
    name = "Install USB updates"
    description = ("Copy the USB updater (start.d/40-usbupdate.sh) to the NAC and start it: from then on "
                   "the NAC installs, updates and removes apps from a USB stick")
    category = "custom"
    danger = DangerLevel.LOW
    reversibility = Reversibility.FULLY
    params: list = []

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        return ActionPlan(
            nac_commands=[
                f"copy {uu.SCRIPT} (SHA-256 checked; over SSH or the console)",
                f"write its record: {uu.APPS_DIR}/{uu.ME}/FILES and VERSION",
                "stop a running updater, start the new one (it checks the sticks every 5 s)",
                f"run its self-test: sh {uu.SCRIPT} --selftest",
            ],
            undo_commands=["stop it and delete it (USB updates: remove)"],
            warnings=["Anyone who can plug a USB stick into the car can then install programs that run "
                      "as root on the NAC (no signature; see USB_UPDATE_PLAN.md)."],
            description="USB updates: install, update and remove NAC apps from a USB stick",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        r = self._runner.run(f"mkdir -p {shell_quote(uu.CUSTOM + '/start.d')} && echo UU_DIR", timeout=10.0)
        if "UU_DIR" not in r.stdout:
            return _fail(journal, start, f"Could not prepare the folder: {r.stdout.strip()}")

        step = self._add_substep(journal, "copy_script")
        try:
            script = remote_files.copy(self._runner, uu.SCRIPT, remote_files.read(uu.SCRIPT), "755",
                                       uploader=self.uploader)
        except remote_files.CopyError as e:
            self._complete_substep(step, "error")
            return _fail(journal, start, str(e))
        self._complete_substep(step, "done", route=script.route)

        record = uu.record(self._runner, uu.ME)

        step = self._add_substep(journal, "start")
        self._runner.run(uu.stop_command(), timeout=15.0)
        status = uu.parse_status(self._runner.run(uu.start_command(), timeout=20.0).stdout)
        if not status.running:
            self._complete_substep(step, "error")
            log = self._runner.run(f"tail -n 5 {shell_quote(uu.LOG)}", timeout=5.0).stdout
            return _fail(journal, start, f"The updater didn't start: {log.strip() or 'no log'}")
        self._complete_substep(step, "done", pid=status.running)

        selftest = self._runner.run(uu.selftest_command(), timeout=15.0).stdout.strip()
        hook = parse_pssh_status(self._runner.run(pssh_status_command(), timeout=10.0).stdout).hook
        others = {a: v for a, v in status.apps.items() if a != uu.ME}
        journal.after_state = {
            "running": f"pid {status.running}, checks the USB sticks every 5 s",
            "updater": f"{uu.SCRIPT} ({'updated' if script.changed else 'unchanged'})",
            "self-test": selftest.splitlines()[-1] if selftest else "no answer",
            "record": record,
            "apps known": ", ".join(f"{a} ({v or 'no version'})" for a, v in sorted(others.items()))
            or "none yet (App service and Swipe volume installs record theirs)",
            "starts at boot": "yes" if hook else
            "NO: the boot hook isn't installed (Enable SSH access with 'Keep after reboot' installs it)",
            "packages": "python tools/make_usb_update.py <app> <version> (see USB_UPDATE_PLAN.md)",
        }
        if script.backup:
            journal.after_state["replaced (old copy kept)"] = script.backup
        if "selftest: ok" not in selftest:
            journal.after_state["warning"] = "the self-test didn't pass: see above"
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal

    def undo(self, journal: JournalEntry) -> JournalEntry:
        r = self._runner.run(f"{uu.stop_command()}; {uu.remove_command()}", timeout=15.0)
        journal.status = ActionStatus.UNDONE if "UU_REMOVED" in r.stdout else ActionStatus.UNDO_FAILED
        return journal


@register
class RemoveUsbUpdate(Action):
    id = "usbupdate_remove"
    name = "Remove USB updates"
    description = "Stop the USB updater and delete it; the apps it installed stay"
    category = "custom"
    danger = DangerLevel.LOW
    reversibility = Reversibility.IRREVERSIBLE
    params: list = []

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        return ActionPlan(
            nac_commands=["stop the updater", f"rm {uu.SCRIPT} (and .bak/.old copies)",
                          f"rm -r {uu.APPS_DIR}/{uu.ME}"],
            description="Remove USB updates: sticks are ignored again; installed apps and their records stay",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        r = self._runner.run(f"{uu.stop_command()}; {uu.remove_command()}", timeout=15.0)
        if "UU_REMOVED" not in r.stdout:
            return _fail(journal, start, f"Removal failed: {r.stdout.strip()}")
        stopped = next((line.split("=", 1)[1] for line in r.stdout.splitlines()
                        if line.startswith("UU_STOPPED_PID=")), "")
        journal.after_state = {"stopped": f"pid {stopped}" if stopped else "wasn't running",
                               "apps": f"left as they are (their records stay in {uu.APPS_DIR})"}
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal
