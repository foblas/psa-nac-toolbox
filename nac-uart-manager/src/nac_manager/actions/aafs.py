"""Android Auto full screen: install, settings, remove. See nac_manager.aafs."""

from __future__ import annotations

import time
from typing import Any

from nac_manager import aafs as af
from nac_manager import remote_files
from nac_manager import usbupdate as uu
from nac_manager.actions.base import Action, ActionParam, ActionPlan
from nac_manager.actions.registry import register
from nac_manager.models import ActionStatus, DangerLevel, JournalEntry, Reversibility
from nac_manager.permanent_ssh import parse_status as parse_pssh_status
from nac_manager.permanent_ssh import status_command as pssh_status_command
from nac_manager.shell.quoting import shell_quote

# 64 may wait for the shared lock (up to 300 s at boot, rarely now), restarts
# AndroidAutoApp (up to 90 s), Bluetooth and the Android Auto service, waits 15 + 20 s,
# and on a failure undoes it with the same restarts
APPLY_TIMEOUT = 420.0


def _fail(journal: JournalEntry, start: float, error: str) -> JournalEntry:
    journal.status = ActionStatus.FAILED
    journal.error = error
    journal.duration = time.time() - start
    return journal


def _settings_from(kwargs: dict[str, Any]) -> af.AafsSettings:
    s = af.AafsSettings()
    for key in af.KEYS:
        value = kwargs.get(key.lower())
        if value not in (None, ""):
            setattr(s, key, int(bool(value)) if isinstance(value, bool) else int(value))
    return s


def load_settings_values(runner: Any) -> tuple[dict[str, Any] | None, str]:
    r = runner.run(af.read_conf_command(), timeout=10.0)
    s = af.parse_read_conf(r.stdout)
    if s is None:
        return None, f"{af.CONF} isn't on the NAC (full screen not installed?): showing the defaults"
    return ({"fullscreen": bool(s.FULLSCREEN), "hide_columns": bool(s.HIDE_COLUMNS)},
            f"loaded from the NAC ({af.CONF})")


def _describe(st: af.AafsStatus) -> str:
    if st.patched_pid and st.mounted:
        return (f"on: AndroidAutoApp (pid {st.patched_pid}) patched, the 1080p cfg mounted"
                + ("; side columns away while Android Auto is in front" if st.columns else ""))
    return st.state or "off"


def _apply(runner: Any) -> af.AafsStatus:
    return af.parse_status(runner.run(af.apply_command(retry_failed=True), timeout=APPLY_TIMEOUT).stdout)


def _check_result(settings: af.AafsSettings | None, st: af.AafsStatus) -> str:
    """'' when the NAC is as the settings ask, else what isn't."""
    if settings and settings.FULLSCREEN:
        if not (st.patched_pid and st.mounted and st.dropin):
            return f"not on: {st.state}"
        if bool(settings.HIDE_COLUMNS) != st.columns:
            return f"the side columns aren't as asked: {st.state}"
        return ""
    if st.anything_on:
        return f"switched off, but something is still on: {st.state}"
    return ""


@register
class InstallAafs(Action):
    id = "aafs_install"
    name = "Install Android Auto full screen"
    description = ("Copy the full-screen library and start-up script to the NAC, write the default "
                   "settings (off) if there are none, and apply them (needs SSH)")
    category = "custom"
    danger = DangerLevel.MEDIUM
    reversibility = Reversibility.FULLY
    params: list[ActionParam] = []

    def check(self, **kwargs: Any) -> list[str]:
        if not remote_files.local_path(af.LIB).is_file():
            return [f"{af.LIB} isn't built yet: run tools/build_nac.py (see nac_src/BUILD.md)"]
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        return ActionPlan(
            nac_commands=[
                f"copy {af.LIB} (over SSH, SHA-256 checked) and {af.START}",
                f"write {af.CONF} with the defaults (FULLSCREEN=0), only if it doesn't exist",
                f"copy {af.DESCRIPTION} (the on/off switch on the NAC settings page)",
                f"sh {af.START}: with FULLSCREEN=1 AndroidAutoApp, Bluetooth and the Android Auto "
                "service are restarted once (a connected phone reconnects); undone again if "
                "AndroidAutoApp doesn't stay up with it",
            ],
            undo_commands=["switch it off, delete the files (settings kept)"],
            description="Android Auto full screen: the phone's picture across the whole screen",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        dirs = " ".join(shell_quote(d) for d in (f"{af.CUSTOM}/bin", f"{af.CUSTOM}/etc", f"{af.CUSTOM}/start.d",
                                                 af.DESCRIPTION.rsplit("/", 1)[0]))
        r = self._runner.run(f"mkdir -p {dirs} && echo ok", timeout=15.0)
        if "ok" not in r.stdout:
            return _fail(journal, start, f"Could not prepare the folders: {r.stdout}")

        step = self._add_substep(journal, "copy_files")
        try:
            # a running AndroidAutoApp keeps the old library mapped: the copy is renamed into place
            lib = remote_files.copy(self._runner, af.LIB, remote_files.read(af.LIB), "755",
                                    uploader=self.uploader, binary=True)
            script = remote_files.copy(self._runner, af.START, remote_files.read(af.START), "755",
                                       uploader=self.uploader)
            remote_files.copy(self._runner, af.DESCRIPTION, remote_files.read(af.DESCRIPTION), "644",
                              uploader=self.uploader)
            have_conf = "yes" in self._runner.run(f"[ -f {shell_quote(af.CONF)} ] && echo yes",
                                                  timeout=5.0).stdout
            if not have_conf:
                remote_files.copy(self._runner, af.CONF, remote_files.read(af.CONF), "644",
                                  uploader=self.uploader)
        except remote_files.CopyError as e:
            self._complete_substep(step, "error")
            return _fail(journal, start, str(e))
        self._complete_substep(step, "done", library=lib.route, settings="kept" if have_conf else "defaults")

        step = self._add_substep(journal, "apply")
        if lib.changed:
            # a new build replaces one AndroidAutoApp has loaded: 64 restarts it to load the new one
            self._runner.run(f"rm -f {shell_quote(af.DROPIN)}", timeout=5.0)
        st = _apply(self._runner)
        settings = af.parse_read_conf(self._runner.run(af.read_conf_command(), timeout=10.0).stdout)
        problem = _check_result(settings, st)
        if problem:
            self._complete_substep(step, "error")
            return _fail(journal, start, f"Android Auto full screen: {problem}")
        self._complete_substep(step, "done", state=_describe(st))

        hook = parse_pssh_status(self._runner.run(pssh_status_command(), timeout=10.0).stdout).hook
        journal.after_state = {
            "Android Auto full screen": _describe(st),
            "settings": f"{af.CONF} ({'kept' if have_conf else 'defaults written: FULLSCREEN=0, switch it on in the settings'})",
            "library": f"{af.LIB} ({'updated' if lib.changed else 'unchanged'})",
            "applied at boot": "yes" if hook else
            "NO: the boot hook isn't installed (Enable SSH access with 'Keep after reboot' installs it)",
            "USB updates": uu.record(self._runner, "aafs"),
        }
        if script.backup:
            journal.after_state["replaced (old copy kept)"] = script.backup
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal

    def undo(self, journal: JournalEntry) -> JournalEntry:
        r = self._runner.run(af.remove_command(keep_settings=True), timeout=APPLY_TIMEOUT)
        uu.forget(self._runner, "aafs")
        journal.status = ActionStatus.UNDONE if "AF_REMOVED" in r.stdout else ActionStatus.UNDO_FAILED
        return journal


SETTING_PARAMS = [
    ActionParam("fullscreen", f"FULLSCREEN: {af.HELP['FULLSCREEN']}", type="bool", required=False, default=False),
    ActionParam("hide_columns", f"HIDE_COLUMNS: {af.HELP['HIDE_COLUMNS']}", type="bool", required=False,
                default=True),
]


@register
class AafsSettingsAction(Action):
    id = "aafs_settings"
    name = "Android Auto full screen settings"
    description = f"Write {af.CONF} and apply it (AndroidAutoApp and Bluetooth restart only on a change)"
    category = "custom"
    danger = DangerLevel.MEDIUM
    reversibility = Reversibility.FULLY
    params = SETTING_PARAMS

    def check(self, **kwargs: Any) -> list[str]:
        return [f"{k}: {v}" for k, v in _settings_from(kwargs).errors().items()]

    def plan(self, **kwargs: Any) -> ActionPlan:
        text = af.render_conf(_settings_from(kwargs)).decode()
        return ActionPlan(
            nac_commands=[f"write {af.CONF}:"] + [f"  {line}" for line in text.splitlines()
                                                    if line and not line.startswith("#")]
                         + [f"sh {af.START}  (restarts AndroidAutoApp, Bluetooth and the Android Auto "
                            "service only if this switches it on or off; a connected phone reconnects)"],
            description="Change the Android Auto full screen settings",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        settings = _settings_from(kwargs)
        if "AF_SCRIPT" not in self._runner.run(af.status_command(), timeout=10.0).stdout:
            return _fail(journal, start, f"{af.START} isn't on the NAC: run Android Auto full screen: install")
        try:
            res = remote_files.copy(self._runner, af.CONF, af.render_conf(settings), "644",
                                    uploader=self.uploader)
        except remote_files.CopyError as e:
            return _fail(journal, start, str(e))
        st = _apply(self._runner)
        problem = _check_result(settings, st)
        if problem:
            return _fail(journal, start, f"Settings written, but {problem}")
        journal.after_state = {
            "settings": af.CONF + (" (unchanged)" if not res.changed else ""),
            "Android Auto full screen": _describe(st),
        }
        if res.backup:
            journal.after_state["previous settings kept as"] = res.backup
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal


@register
class RemoveAafs(Action):
    id = "aafs_remove"
    name = "Remove Android Auto full screen"
    description = "Switch Android Auto full screen off (back to the factory window) and delete its files"
    category = "custom"
    danger = DangerLevel.MEDIUM
    reversibility = Reversibility.IRREVERSIBLE
    params = [ActionParam("keep_settings", "Keep the settings file", type="bool", required=False, default=True)]

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        files = [af.LIB, af.START, af.DESCRIPTION] + ([] if kwargs.get("keep_settings", True) else [af.CONF])
        return ActionPlan(nac_commands=[f"sh {af.START} with FULLSCREEN=0 (the cfg mount, drop-in and patch "
                                        "out; AndroidAutoApp and Bluetooth restarted if it was on)",
                                        f"rm {' '.join(files)}"],
                          description="Remove Android Auto full screen")

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        keep = bool(kwargs.get("keep_settings", True))
        r = self._runner.run(af.remove_command(keep), timeout=APPLY_TIMEOUT)
        if "AF_REMOVED" not in r.stdout:
            return _fail(journal, start, f"Removal failed: {r.stdout}")
        uu.forget(self._runner, "aafs")
        st = af.parse_status(self._runner.run(af.status_command(), timeout=10.0).stdout)
        journal.after_state = {
            "Android Auto full screen": "removed" if not st.anything_on
            else f"removed, but something is still on: {st.state}",
            "settings": "kept" if keep else "deleted",
        }
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal
