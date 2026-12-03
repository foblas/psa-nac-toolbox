"""Swipe volume (nac-topswipe): install, configure, remove. See nac_manager.topswipe."""

from __future__ import annotations

import time
from dataclasses import fields
from typing import Any

from nac_manager import remote_files, topswipe as ts
from nac_manager import usbupdate as uu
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


def _settings_from(kwargs: dict[str, Any]) -> ts.TopswipeSettings:
    s = ts.TopswipeSettings()
    for f in fields(s):
        param = f.name.lower()
        if param in kwargs and kwargs[param] not in (None, ""):
            value = kwargs[param]
            setattr(s, f.name, str(value).strip() if ts.BY_KEY[f.name].choices else int(value))
    return s


def load_settings_values(runner: Any) -> tuple[dict[str, Any] | None, str]:
    """The settings form's values as they are on the NAC now, and a note on
    where they came from. None: no settings file there (use the defaults)."""
    r = runner.run(ts.read_conf_command(), timeout=10.0)
    s = ts.parse_read_conf(r.stdout)
    if s is None:
        return None, f"{ts.CONF} isn't on the NAC (swipe volume not installed?): showing the defaults"
    return {f.name.lower(): getattr(s, f.name) for f in fields(s)}, f"loaded from the NAC ({ts.CONF})"


@register
class InstallTopswipe(Action):
    id = "topswipe_install"
    name = "Install swipe volume"
    description = ("Copy nac-topswipe and its start-up script to the NAC, write the default settings "
                   "if there are none, and start it (needs SSH)")
    category = "custom"
    danger = DangerLevel.LOW
    reversibility = Reversibility.FULLY
    params: list[ActionParam] = []

    def check(self, **kwargs: Any) -> list[str]:
        if not remote_files.local_path(ts.BIN).is_file():
            return [f"{ts.BIN} isn't built yet: run tools/build_nac.py (see nac_src/BUILD.md)"]
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        return ActionPlan(
            nac_commands=[
                "stop a running nac-topswipe",
                f"copy {ts.BIN} (over SSH, SHA-256 checked)",
                f"copy {ts.START}",
                f"copy {ts.DESCRIPTION} (what the NAC settings page shows)",
                f"write {ts.CONF} with the defaults, only if it doesn't exist",
                f"start it: sh {ts.START}",
            ],
            undo_commands=["stop it, delete the program and the start-up script (settings kept)"],
            description="Swipe volume: drag along the top bar to change the volume",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        dirs = " ".join(shell_quote(d) for d in ("/Data/mnt-wt/custom/bin", "/Data/mnt-wt/custom/etc",
                                                 "/Data/mnt-wt/custom/start.d",
                                                 ts.DESCRIPTION.rsplit("/", 1)[0]))
        r = self._runner.run(f"{ts.stop_command()}; mkdir -p {dirs} && echo ok", timeout=15.0)
        if "ok" not in r.stdout:
            return _fail(journal, start, f"Could not prepare the folders: {r.stdout}")

        step = self._add_substep(journal, "copy_files")
        try:
            prog = remote_files.copy(self._runner, ts.BIN, remote_files.read(ts.BIN), "755",
                                     uploader=self.uploader, binary=True)
            script = remote_files.copy(self._runner, ts.START, remote_files.read(ts.START), "755",
                                       uploader=self.uploader)
            remote_files.copy(self._runner, ts.DESCRIPTION, remote_files.read(ts.DESCRIPTION), "644",
                              uploader=self.uploader)
            have_conf = "yes" in self._runner.run(f"[ -f {shell_quote(ts.CONF)} ] && echo yes",
                                                  timeout=5.0).stdout
            if not have_conf:
                remote_files.copy(self._runner, ts.CONF, remote_files.read(ts.CONF), "644",
                                  uploader=self.uploader)
        except remote_files.CopyError as e:
            self._complete_substep(step, "error")
            return _fail(journal, start, str(e))
        self._complete_substep(step, "done", program=prog.route, settings="kept" if have_conf else "defaults")

        step = self._add_substep(journal, "start")
        r = self._runner.run(ts.start_command(), timeout=20.0)
        running = next((line.split("=", 1)[1] for line in r.stdout.splitlines()
                        if line.startswith("TS_RUNNING=")), "")
        if not running:
            self._complete_substep(step, "error")
            log = self._runner.run(f"tail -n 5 {shell_quote(ts.LOG)}", timeout=5.0).stdout
            return _fail(journal, start, f"nac-topswipe didn't start: {log or r.stdout}")
        self._complete_substep(step, "done", pid=running)

        hook = parse_pssh_status(self._runner.run(pssh_status_command(), timeout=10.0).stdout).hook
        journal.after_state = {
            "running": f"pid {running}",
            "settings": f"{ts.CONF} ({'kept' if have_conf else 'defaults written'})",
            "program": f"{ts.BIN} ({'updated' if prog.changed else 'unchanged'})",
            "starts at boot": "yes" if hook else
            "NO: the boot hook isn't installed (Enable SSH access with 'Keep after reboot' installs it)",
            "USB updates": uu.record(self._runner, "topswipe"),
        }
        if script.backup or prog.backup:
            journal.after_state["replaced (old copies kept)"] = ", ".join(
                b for b in (prog.backup, script.backup) if b)
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal

    def undo(self, journal: JournalEntry) -> JournalEntry:
        r = self._runner.run(f"{ts.stop_command()}; {ts.remove_command(keep_settings=True)}", timeout=15.0)
        uu.forget(self._runner, "topswipe")
        journal.status = ActionStatus.UNDONE if "TS_REMOVED" in r.stdout else ActionStatus.UNDO_FAILED
        return journal


SETTING_PARAMS = [
    ActionParam(s.key.lower(), f"{s.key}: {s.help}" if s.help else s.key,
                type="int" if isinstance(s.default, int) else "str", required=False, default=s.default)
    for s in ts.SETTINGS
]


@register
class TopswipeSettingsAction(Action):
    id = "topswipe_settings"
    name = "Swipe volume settings"
    description = f"Write {ts.CONF} and make the running nac-topswipe re-read it"
    category = "custom"
    danger = DangerLevel.LOW
    reversibility = Reversibility.PARTIAL
    params = SETTING_PARAMS

    def check(self, **kwargs: Any) -> list[str]:
        try:
            errs = _settings_from(kwargs).errors()
        except ValueError as e:
            return [str(e)]
        return [f"{k}: {v}" for k, v in errs.items()]

    def plan(self, **kwargs: Any) -> ActionPlan:
        try:
            text = ts.render_conf(_settings_from(kwargs)).decode()
        except ValueError:
            text = "(invalid values)"
        return ActionPlan(
            nac_commands=[f"write {ts.CONF}:"] + [f"  {line}" for line in text.splitlines()
                                                    if line and not line.startswith("#")]
                         + [f"kill -HUP $(cat {ts.PIDFILE})  (re-read the settings)"],
            description="Change the swipe volume settings",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        settings = _settings_from(kwargs)
        try:
            res = remote_files.copy(self._runner, ts.CONF, ts.render_conf(settings), "644",
                                    uploader=self.uploader)
        except remote_files.CopyError as e:
            return _fail(journal, start, str(e))
        r = self._runner.run(ts.reload_command(), timeout=10.0)
        reloaded = "TS_RELOADED" in r.stdout
        journal.after_state = {
            "settings": ts.CONF + (" (unchanged)" if not res.changed else ""),
            "applied": "now (the program re-read the file)" if reloaded else
            "at the next start (nac-topswipe isn't running)",
        }
        if res.backup:
            journal.after_state["previous settings kept as"] = res.backup
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal


@register
class RemoveTopswipe(Action):
    id = "topswipe_remove"
    name = "Remove swipe volume"
    description = "Stop nac-topswipe and delete it and its start-up script"
    category = "custom"
    danger = DangerLevel.LOW
    reversibility = Reversibility.IRREVERSIBLE
    params = [ActionParam("keep_settings", "Keep the settings file", type="bool", required=False, default=True)]

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        files = [ts.BIN, ts.START, ts.DESCRIPTION] + ([] if kwargs.get("keep_settings", True) else [ts.CONF])
        return ActionPlan(nac_commands=["stop nac-topswipe", f"rm {' '.join(files)}"],
                          description="Remove swipe volume")

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        keep = bool(kwargs.get("keep_settings", True))
        r = self._runner.run(f"{ts.stop_command()}; {ts.remove_command(keep)}", timeout=15.0)
        if "TS_REMOVED" not in r.stdout:
            return _fail(journal, start, f"Removal failed: {r.stdout}")
        uu.forget(self._runner, "topswipe")
        stopped = next((line.split("=", 1)[1] for line in r.stdout.splitlines()
                        if line.startswith("TS_STOPPED_PID=")), "")
        journal.after_state = {"stopped": f"pid {stopped}" if stopped else "wasn't running",
                               "settings": "kept" if keep else "deleted"}
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal
