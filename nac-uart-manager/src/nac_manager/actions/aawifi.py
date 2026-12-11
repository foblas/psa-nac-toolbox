"""Wireless Android Auto: install, settings, remove. See nac_manager.aawifi."""

from __future__ import annotations

import time
from typing import Any

from nac_manager import aanav as an
from nac_manager import aawifi as aw
from nac_manager import remote_files
from nac_manager import usbupdate as uu
from nac_manager.actions.base import Action, ActionParam, ActionPlan
from nac_manager.actions.registry import register
from nac_manager.models import ActionStatus, DangerLevel, JournalEntry, Reversibility
from nac_manager.permanent_ssh import parse_status as parse_pssh_status
from nac_manager.permanent_ssh import status_command as pssh_status_command
from nac_manager.shell.quoting import shell_quote

# 65 waits for the Android Auto service to stay up (3 + 20 s), 66 for Bluetooth
# to come back with the patch (up to 40 s) and the daemon to stop (up to 30 s)
APPLY_TIMEOUT = 150.0


def _fail(journal: JournalEntry, start: float, error: str) -> JournalEntry:
    journal.status = ActionStatus.FAILED
    journal.error = error
    journal.duration = time.time() - start
    return journal


def _settings_from(kwargs: dict[str, Any]) -> aw.AawifiSettings:
    s = aw.AawifiSettings()
    for key in ("WIRELESS", "CLIENT_OFF", "RESCUE"):
        value = kwargs.get(key.lower())
        if value not in (None, ""):
            setattr(s, key, int(bool(value)) if isinstance(value, bool) else int(value))
    if kwargs.get("ssid") not in (None, ""):
        s.SSID = str(kwargs["ssid"]).strip()
    for key in ("IDLE", "PORT", "STUCK"):
        value = kwargs.get(key.lower())
        if value not in (None, ""):
            s_val = str(value).strip()
            setattr(s, key, int(s_val) if s_val.isdigit() else -1)
    return s


def load_settings_values(runner: Any) -> tuple[dict[str, Any] | None, str]:
    """The settings form's values as they are on the NAC now, and where they came from."""
    r = runner.run(aw.read_conf_command(), timeout=10.0)
    s = aw.parse_read_conf(r.stdout)
    if s is None:
        return None, f"{aw.CONF} isn't on the NAC (wireless Android Auto not installed?): showing the defaults"
    return ({"wireless": bool(s.WIRELESS), "ssid": s.SSID, "client_off": bool(s.CLIENT_OFF),
             "idle": str(s.IDLE), "port": str(s.PORT), "rescue": bool(s.RESCUE), "stuck": str(s.STUCK)},
            f"loaded from the NAC ({aw.CONF})")


def _describe(st: aw.AawifiStatus) -> str:
    if st.state.startswith("on") and st.daemon_pid and st.hooked_pid:
        return ("on: Bluetooth serves Android Auto's wireless service, the daemon runs (pid "
                f"{st.daemon_pid}), the Android Auto service has the hook"
                + ("; a wireless session is running" if st.session else ""))
    return st.state or "off"


def _apply(runner: Any) -> aw.AawifiStatus:
    r = runner.run(aw.apply_command(retry_failed=True), timeout=APPLY_TIMEOUT)
    return aw.parse_status(r.stdout)


def _check_result(settings: aw.AawifiSettings | None, st: aw.AawifiStatus) -> str:
    """'' when the NAC is as the settings ask, else what isn't."""
    if settings and settings.WIRELESS:
        missing = [what for what, ok in (("the Bluetooth patch", st.patched), ("the daemon", st.daemon_pid),
                                         ("the hook in the Android Auto service", st.hooked_pid)) if not ok]
        return f"not all on ({', '.join(missing)} missing): {st.state}" if missing else ""
    if st.patched or st.daemon_pid or st.hooked_pid:
        return f"switched off, but something is still on: {st.state}"
    return ""


@register
class InstallAawifi(Action):
    id = "aawifi_install"
    name = "Install wireless Android Auto"
    description = ("Copy the wireless Android Auto hook, daemon and scripts to the NAC, write the "
                   "default settings (off) if there are none, and apply them (needs SSH)")
    category = "custom"
    danger = DangerLevel.MEDIUM
    reversibility = Reversibility.FULLY
    params: list[ActionParam] = []

    def check(self, **kwargs: Any) -> list[str]:
        missing = [p for p in (aw.LIB, aw.DAEMON) if not remote_files.local_path(p).is_file()]
        if missing:
            return [f"{', '.join(missing)} isn't built yet: run tools/build_nac.py (see nac_src/BUILD.md)"]
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        return ActionPlan(
            nac_commands=[
                f"copy {aw.LIB}, {aw.DAEMON} and {aw.HELPER} (over SSH, SHA-256 checked)",
                f"copy {aw.START} and {aw.AANAV_START} (shared with turn-by-turn)",
                f"write {aw.CONF} with the defaults (WIRELESS=0), only if it doesn't exist",
                f"copy {aw.DESCRIPTION} (the on/off switch on the NAC settings page)",
                f"sh {aw.AANAV_START}; sh {aw.START}: with WIRELESS=1 the Android Auto service and "
                "Bluetooth are restarted once (a connected phone reconnects); the Bluetooth patch is "
                "undone again if Bluetooth doesn't come back with it",
            ],
            undo_commands=["switch it off, delete the files (settings kept)"],
            description="Wireless Android Auto: the phone over the NAC's Wi-Fi instead of a cable",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        dirs = " ".join(shell_quote(d) for d in (f"{aw.CUSTOM}/bin", f"{aw.CUSTOM}/etc", f"{aw.CUSTOM}/start.d",
                                                 aw.DESCRIPTION.rsplit("/", 1)[0]))
        r = self._runner.run(f"mkdir -p {dirs} && echo ok", timeout=15.0)
        if "ok" not in r.stdout:
            return _fail(journal, start, f"Could not prepare the folders: {r.stdout}")

        step = self._add_substep(journal, "copy_files")
        try:
            # a running service keeps the old library mapped: the copy is renamed into place
            lib = remote_files.copy(self._runner, aw.LIB, remote_files.read(aw.LIB), "755",
                                    uploader=self.uploader, binary=True)
            daemon = remote_files.copy(self._runner, aw.DAEMON, remote_files.read(aw.DAEMON), "755",
                                       uploader=self.uploader, binary=True)
            remote_files.copy(self._runner, aw.HELPER, remote_files.read(aw.HELPER), "755",
                              uploader=self.uploader)
            remote_files.copy(self._runner, aw.AANAV_START, remote_files.read(aw.AANAV_START), "755",
                              uploader=self.uploader)
            script = remote_files.copy(self._runner, aw.START, remote_files.read(aw.START), "755",
                                       uploader=self.uploader)
            remote_files.copy(self._runner, aw.DESCRIPTION, remote_files.read(aw.DESCRIPTION), "644",
                              uploader=self.uploader)
            have_conf = "yes" in self._runner.run(f"[ -f {shell_quote(aw.CONF)} ] && echo yes",
                                                  timeout=5.0).stdout
            if not have_conf:
                remote_files.copy(self._runner, aw.CONF, remote_files.read(aw.CONF), "644",
                                  uploader=self.uploader)
        except remote_files.CopyError as e:
            self._complete_substep(step, "error")
            return _fail(journal, start, str(e))
        self._complete_substep(step, "done", library=lib.route, settings="kept" if have_conf else "defaults")

        step = self._add_substep(journal, "apply")
        if lib.changed:
            # a new build replaces one a running service has loaded: 65 restarts it once to load the new one
            self._runner.run(f"rm -f {shell_quote(an.DROPIN)}", timeout=5.0)
        st = _apply(self._runner)  # 66 restarts the daemon in any case
        settings = aw.parse_read_conf(self._runner.run(aw.read_conf_command(), timeout=10.0).stdout)
        problem = _check_result(settings, st)
        if problem:
            self._complete_substep(step, "error")
            return _fail(journal, start, f"Wireless Android Auto: {problem}")
        self._complete_substep(step, "done", state=_describe(st))

        hook = parse_pssh_status(self._runner.run(pssh_status_command(), timeout=10.0).stdout).hook
        journal.after_state = {
            "wireless Android Auto": _describe(st),
            "settings": f"{aw.CONF} ({'kept' if have_conf else 'defaults written: WIRELESS=0, switch it on in the settings'})",
            "hook": f"{aw.LIB} ({'updated' if lib.changed else 'unchanged'})",
            "daemon": f"{aw.DAEMON} ({'updated' if daemon.changed else 'unchanged'})",
            "applied at boot": "yes" if hook else
            "NO: the boot hook isn't installed (Enable SSH access with 'Keep after reboot' installs it)",
            "USB updates": uu.record(self._runner, "aawifi"),
        }
        if script.backup:
            journal.after_state["replaced (old copy kept)"] = script.backup
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal

    def undo(self, journal: JournalEntry) -> JournalEntry:
        r = self._runner.run(aw.remove_command(keep_settings=True), timeout=APPLY_TIMEOUT)
        uu.forget(self._runner, "aawifi")
        journal.status = ActionStatus.UNDONE if "AW_REMOVED" in r.stdout else ActionStatus.UNDO_FAILED
        return journal


SETTING_PARAMS = [
    ActionParam("wireless", f"WIRELESS: {aw.HELP['WIRELESS']}", type="bool", required=False, default=False),
    ActionParam("ssid", f"SSID: {aw.HELP['SSID']}", type="str", required=False, default="NAC-AndroidAuto"),
    ActionParam("client_off", f"CLIENT_OFF: {aw.HELP['CLIENT_OFF']}", type="bool", required=False, default=True),
    ActionParam("idle", f"IDLE: {aw.HELP['IDLE']}", type="str", required=False, default="120"),
    ActionParam("port", f"PORT: {aw.HELP['PORT']}", type="str", required=False, default="5288"),
    ActionParam("rescue", f"RESCUE: {aw.HELP['RESCUE']}", type="bool", required=False, default=True),
    ActionParam("stuck", f"STUCK: {aw.HELP['STUCK']}", type="str", required=False, default="90"),
]


@register
class AawifiSettingsAction(Action):
    id = "aawifi_settings"
    name = "Wireless Android Auto settings"
    description = f"Write {aw.CONF} and apply it (Bluetooth and the Android Auto service restart only on a change)"
    category = "custom"
    danger = DangerLevel.MEDIUM
    reversibility = Reversibility.PARTIAL
    params = SETTING_PARAMS

    def check(self, **kwargs: Any) -> list[str]:
        return [f"{k}: {v}" for k, v in _settings_from(kwargs).errors().items()]

    def plan(self, **kwargs: Any) -> ActionPlan:
        text = aw.render_conf(_settings_from(kwargs)).decode()
        return ActionPlan(
            nac_commands=[f"write {aw.CONF}:"] + [f"  {line}" for line in text.splitlines()
                                                    if line and not line.startswith("#")]
                         + [f"sh {aw.AANAV_START}; sh {aw.START}  (restart the Android Auto service and "
                            "Bluetooth only if this changes what they run; a connected phone reconnects)"],
            description="Change the wireless Android Auto settings",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        settings = _settings_from(kwargs)
        if "AW_SCRIPT" not in self._runner.run(aw.status_command(), timeout=10.0).stdout:
            return _fail(journal, start, f"{aw.START} isn't on the NAC: run Wireless Android Auto: install")
        try:
            res = remote_files.copy(self._runner, aw.CONF, aw.render_conf(settings), "644",
                                    uploader=self.uploader)
        except remote_files.CopyError as e:
            return _fail(journal, start, str(e))
        st = _apply(self._runner)
        problem = _check_result(settings, st)
        if problem:
            return _fail(journal, start, f"Settings written, but {problem}")
        journal.after_state = {
            "settings": aw.CONF + (" (unchanged)" if not res.changed else ""),
            "wireless Android Auto": _describe(st),
            "Wi-Fi client": ("disconnected while a phone uses the hotspot (SSH over Wi-Fi drops then)"
                             if settings.CLIENT_OFF else "stays connected (sessions may drop while it scans)"),
        }
        if res.backup:
            journal.after_state["previous settings kept as"] = res.backup
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal


@register
class RemoveAawifi(Action):
    id = "aawifi_remove"
    name = "Remove wireless Android Auto"
    description = "Switch wireless Android Auto off and delete its files"
    category = "custom"
    danger = DangerLevel.MEDIUM
    reversibility = Reversibility.IRREVERSIBLE
    params = [ActionParam("keep_settings", "Keep the settings file and the hotspot key", type="bool",
                          required=False, default=True)]

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        files = [aw.LIB, aw.DAEMON, aw.HELPER, aw.START, aw.DESCRIPTION] + ([] if kwargs.get("keep_settings", True)
                                                              else [aw.CONF, aw.KEY])
        return ActionPlan(nac_commands=[f"sh {aw.START} with WIRELESS=0 (Bluetooth patch, firewall, daemon off)",
                                        f"rm {' '.join(files)}",
                                        f"sh {aw.AANAV_START}  (the hook out of the Android Auto service)"],
                          description="Remove wireless Android Auto")

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        keep = bool(kwargs.get("keep_settings", True))
        r = self._runner.run(aw.remove_command(keep), timeout=APPLY_TIMEOUT)
        if "AW_REMOVED" not in r.stdout:
            return _fail(journal, start, f"Removal failed: {r.stdout}")
        uu.forget(self._runner, "aawifi")
        st = aw.parse_status(self._runner.run(aw.status_command(), timeout=10.0).stdout)
        journal.after_state = {
            "wireless Android Auto": "removed" if not (st.patched or st.daemon_pid or st.watch_pid or st.hooked_pid)
            else f"removed, but something is still on: {st.state}",
            "settings": "kept" if keep else "deleted",
        }
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal


@register
class AawifiEvents(Action):
    id = "aawifi_events"
    name = "Wireless Android Auto event log"
    description = f"Show the last lines of {aw.EVENTS} and the current state (read only)"
    category = "custom"
    danger = DangerLevel.SAFE
    reversibility = Reversibility.READ_ONLY
    params = [ActionParam("lines", "How many of the last lines", type="int", required=False, default=100)]

    def check(self, **kwargs: Any) -> list[str]:
        try:
            n = int(kwargs.get("lines", 100))
        except (TypeError, ValueError):
            return ["lines: a number"]
        return [] if 1 <= n <= 2000 else ["lines: 1 to 2000"]

    def plan(self, **kwargs: Any) -> ActionPlan:
        n = int(kwargs.get("lines", 100))
        return ActionPlan(nac_commands=[f"tail -n {n} {aw.EVENTS} (the rotated .1 first)"],
                          description="Show the wireless Android Auto event log")

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        n = int(kwargs.get("lines", 100))
        r = self._runner.run(aw.events_command(n), timeout=30.0)
        if "AW_STATE" not in r.stdout:
            return _fail(journal, start, f"Reading the event log failed: {r.stdout}")
        events, state = aw.parse_events(r.stdout)
        journal.after_state = {
            "now": state,
            "events": events + "\n" if events else "(no event log yet: wireless Android Auto hasn't run "
                                                    "since it was installed, or it isn't installed)",
        }
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal
