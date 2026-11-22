"""NAC app service (nac-appserver): install and remove. See nac_manager.appserver."""

from __future__ import annotations

import time
from typing import Any

from nac_manager import appserver as asv
from nac_manager import remote_files
from nac_manager.actions.base import Action, ActionParam, ActionPlan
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


INSTALL_PARAMS: list[ActionParam] = []

# How long the install waits for the service's first check (reading the start
# page and, when it names a bridge, downloading the app over the NAC's Wi-Fi).
FIRST_CHECK_WAIT = 45.0


@register
class InstallAppServer(Action):
    id = "appserver_install"
    name = "Install the app service"
    description = ("Copy nac-appserver, nac-urlpsa and the start-up script to the NAC and start the "
                   "service; it fetches the app from the bridge named in the NAC's start page (needs SSH)")
    category = "custom"
    danger = DangerLevel.LOW
    reversibility = Reversibility.FULLY
    params = INSTALL_PARAMS

    def check(self, **kwargs: Any) -> list[str]:
        return [f"{path} isn't built yet: run tools/build_nac.py (see nac_src/BUILD.md)"
                for path in (asv.BIN, asv.URLPSA_BIN) if not remote_files.local_path(path).is_file()]

    def plan(self, **kwargs: Any) -> ActionPlan:
        return ActionPlan(
            nac_commands=[
                "stop a running nac-appserver",
                f"copy {asv.BIN} and {asv.URLPSA_BIN} (over SSH, SHA-256 checked)",
                f"copy {asv.START}",
                f"start it: sh {asv.START}",
                "wait for its first check: it reads the NAC's start page (URL_PSA) and, when that names "
                f"a bridge, downloads the app from it into {asv.WWW}",
            ],
            undo_commands=["stop it, delete the programs, the start-up script and the app copy"],
            description="NAC app service: the bridge's web app from the NAC itself (ws://127.0.0.1:18300)",
        )

    def _first_check(self) -> str:
        """The service's first check result from its log ('' if none in time)."""
        deadline = time.time() + FIRST_CHECK_WAIT
        while time.time() < deadline:
            log = self._runner.run(f"cat {shell_quote(asv.LOG)} 2>/dev/null", timeout=10.0).stdout
            for line in reversed(log.splitlines()):
                text = line.split("] ", 1)[-1].strip()
                if text.startswith(("start page", "bridge ", "can't run")):
                    return text
            time.sleep(1.0)
        return ""

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        dirs = " ".join(shell_quote(d) for d in ("/Data/mnt-wt/custom/bin", "/Data/mnt-wt/custom/start.d",
                                                 asv.WWW))
        r = self._runner.run(f"{asv.stop_command()}; mkdir -p {dirs} && echo ok", timeout=15.0)
        if "ok" not in r.stdout:
            return _fail(journal, start, f"Could not prepare the folders: {r.stdout}")

        step = self._add_substep(journal, "copy_files")
        try:
            prog = remote_files.copy(self._runner, asv.BIN, remote_files.read(asv.BIN), "755",
                                     uploader=self.uploader, binary=True)
            remote_files.copy(self._runner, asv.URLPSA_BIN, remote_files.read(asv.URLPSA_BIN), "755",
                              uploader=self.uploader, binary=True)
            script = remote_files.copy(self._runner, asv.START, remote_files.read(asv.START), "755",
                                       uploader=self.uploader)
        except remote_files.CopyError as e:
            self._complete_substep(step, "error")
            return _fail(journal, start, str(e))
        self._complete_substep(step, "done", program=prog.route)

        step = self._add_substep(journal, "start")
        status = asv.parse_status(self._runner.run(asv.start_command(), timeout=20.0).stdout)
        if not status.running or not status.listening:
            self._complete_substep(step, "error")
            log = self._runner.run(f"tail -n 5 {shell_quote(asv.LOG)}", timeout=5.0).stdout
            return _fail(journal, start, f"nac-appserver didn't start: {log.strip() or 'no log'}")
        self._complete_substep(step, "done", pid=status.running)

        step = self._add_substep(journal, "first_check")
        result = self._first_check()
        status = asv.parse_status(self._runner.run(asv.status_command(), timeout=10.0).stdout)
        self._complete_substep(step, "done" if result else "timeout")

        hook = parse_pssh_status(self._runner.run(pssh_status_command(), timeout=10.0).stdout).hook
        journal.after_state = {
            "running": f"pid {status.running or '?'}, ws://127.0.0.1:{asv.PORT}",
            "program": f"{asv.BIN} ({'updated' if prog.changed else 'unchanged'})",
            "first check": result or f"no result within {FIRST_CHECK_WAIT:.0f} s (see {asv.LOG})",
            "app copy": "present" if status.copy else
            "none yet: the service fetches it as soon as the NAC's start page names a bridge "
            "(the bridge's Setup, NAC app), and checks again every 5 minutes",
            "starts at boot": "yes" if hook else
            "NO: the boot hook isn't installed (Enable SSH access with 'Keep after reboot' installs it)",
            "used by": "loader v4 (NACL v4 in the browser's System.Settings key L), which tries this "
                       "service before the bridge",
        }
        if script.backup:
            journal.after_state["replaced (old copy kept)"] = script.backup
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal

    def undo(self, journal: JournalEntry) -> JournalEntry:
        r = self._runner.run(f"{asv.stop_command()}; {asv.remove_command()}", timeout=15.0)
        journal.status = ActionStatus.UNDONE if "AS_REMOVED" in r.stdout else ActionStatus.UNDO_FAILED
        return journal

REMOVE_PARAMS = [ActionParam("keep_copy", "Keep the app copy", type="bool", required=False, default=False)]


@register
class RemoveAppServer(Action):
    id = "appserver_remove"
    name = "Remove the app service"
    description = "Stop nac-appserver and delete it, its start-up script and the app copy"
    category = "custom"
    danger = DangerLevel.LOW
    reversibility = Reversibility.IRREVERSIBLE
    params = REMOVE_PARAMS

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        files = [asv.BIN, asv.URLPSA_BIN, asv.START] + ([] if kwargs.get("keep_copy", False) else [asv.WWW + "/"])
        return ActionPlan(nac_commands=["stop nac-appserver", f"rm {' '.join(files)}"],
                          description="Remove the app service: the NAC loads the app from the bridge again")

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        keep = bool(kwargs.get("keep_copy", False))
        r = self._runner.run(f"{asv.stop_command()}; {asv.remove_command(keep)}", timeout=15.0)
        if "AS_REMOVED" not in r.stdout:
            return _fail(journal, start, f"Removal failed: {r.stdout}")
        stopped = next((line.split("=", 1)[1] for line in r.stdout.splitlines()
                        if line.startswith("AS_STOPPED_PID=")), "")
        journal.after_state = {"stopped": f"pid {stopped}" if stopped else "wasn't running",
                               "app copy": "kept" if keep else "deleted",
                               "the NAC browser": "loads the app from the bridge again"}
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal
