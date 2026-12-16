"""Android Auto turn-by-turn (libnac-aanav.so): install, settings, remove. See
nac_manager.aanav."""

from __future__ import annotations

import time
from typing import Any

from nac_manager import aanav as an
from nac_manager import remote_files
from nac_manager import usbupdate as uu
from nac_manager.actions.base import Action, ActionParam, ActionPlan
from nac_manager.actions.registry import register
from nac_manager.models import ActionStatus, DangerLevel, JournalEntry, Reversibility
from nac_manager.permanent_ssh import parse_status as parse_pssh_status
from nac_manager.permanent_ssh import status_command as pssh_status_command
from nac_manager.shell.quoting import shell_quote

# Enabling waits for the Android Auto service to stay up with the hook (3 + 20 s)
APPLY_TIMEOUT = 90.0


def _fail(journal: JournalEntry, start: float, error: str) -> JournalEntry:
    journal.status = ActionStatus.FAILED
    journal.error = error
    journal.duration = time.time() - start
    return journal


def _settings_from(kwargs: dict[str, Any]) -> an.AanavSettings:
    s = an.AanavSettings()
    for key in an.SWITCHES:
        value = kwargs.get(key.lower())
        if value not in (None, ""):
            setattr(s, key, int(bool(value)) if isinstance(value, bool) else int(value))
    offset = kwargs.get("cluster_offset")
    if offset not in (None, ""):
        s.CLUSTER_OFFSET = int(offset)  # ValueError for a non-number
    text = kwargs.get("map")
    if text is not None:
        s.MAP = an.map_from_text(str(text))  # ValueError for an item without '>'
    return s


def load_settings_values(runner: Any) -> tuple[dict[str, Any] | None, str]:
    """The settings form's values as they are on the NAC now, and where they came from."""
    r = runner.run(an.read_conf_command(), timeout=10.0)
    s = an.parse_read_conf(r.stdout)
    if s is None:
        return None, f"{an.CONF} isn't on the NAC (turn-by-turn not installed?): showing the defaults"
    return ({"enabled": bool(s.ENABLED), "start": bool(s.START), "turn_image": bool(s.TURN_IMAGE),
             "cluster": bool(s.CLUSTER), "cluster_offset": s.CLUSTER_OFFSET,
             "street_map": bool(s.STREET_MAP), "lanes": bool(s.LANES), "lane_text": bool(s.LANE_TEXT),
             "quiet_nav": bool(s.QUIET_NAV), "lane_test": bool(s.LANE_TEST), "log": bool(s.LOG),
             "map": an.map_to_text(s.MAP)},
            f"loaded from the NAC ({an.CONF})")


def _describe(st: an.AanavStatus) -> str:
    if st.hooked_pid:
        return f"on: the Android Auto service (pid {st.hooked_pid}) has the hook"
    return st.state or ("off" if st.service_pid else "off (the Android Auto service isn't running)")


def _apply(runner: Any) -> an.AanavStatus:
    r = runner.run(an.apply_command(retry_failed=True), timeout=APPLY_TIMEOUT)
    return an.parse_status(r.stdout)


@register
class InstallAanav(Action):
    id = "aanav_install"
    name = "Install Android Auto turn-by-turn"
    description = ("Copy libnac-aanav.so, nac-aanavmon and the start-up script to the NAC, write the "
                   "default settings if there are none, and apply them (needs SSH)")
    category = "custom"
    danger = DangerLevel.MEDIUM
    reversibility = Reversibility.FULLY
    params: list[ActionParam] = []

    def check(self, **kwargs: Any) -> list[str]:
        missing = [p for p in (an.LIB, an.MON) if not remote_files.local_path(p).is_file()]
        if missing:
            return [f"{', '.join(missing)} isn't built yet: run tools/build_nac.py (see nac/BUILD.md)"]
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        return ActionPlan(
            nac_commands=[
                f"copy {an.LIB} and {an.MON} (over SSH, SHA-256 checked)",
                f"copy {an.START}",
                f"copy {an.DESCRIPTION} (the NAC settings page controls)",
                f"write {an.CONF} with the defaults, only if it doesn't exist",
                f"sh {an.START}: when enabled, a drop-in in /run loads the hook and the Android Auto "
                "service is restarted once (a connected phone reconnects); it is taken out again if "
                "the service doesn't stay up with it",
            ],
            undo_commands=["take the hook out of the service, delete the files (settings kept)"],
            description="Android Auto turn-by-turn: the phone's next turn and distance for the NAC",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        dirs = " ".join(shell_quote(d) for d in ("/Data/mnt-wt/custom/bin", "/Data/mnt-wt/custom/etc",
                                                 "/Data/mnt-wt/custom/start.d",
                                                 an.DESCRIPTION.rsplit("/", 1)[0]))
        r = self._runner.run(f"mkdir -p {dirs} && echo ok", timeout=15.0)
        if "ok" not in r.stdout:
            return _fail(journal, start, f"Could not prepare the folders: {r.stdout}")

        step = self._add_substep(journal, "copy_files")
        try:
            # a running service keeps the old library mapped: the copy is renamed into place
            lib = remote_files.copy(self._runner, an.LIB, remote_files.read(an.LIB), "755",
                                    uploader=self.uploader, binary=True)
            mon = remote_files.copy(self._runner, an.MON, remote_files.read(an.MON), "755",
                                    uploader=self.uploader, binary=True)
            script = remote_files.copy(self._runner, an.START, remote_files.read(an.START), "755",
                                       uploader=self.uploader)
            remote_files.copy(self._runner, an.DESCRIPTION, remote_files.read(an.DESCRIPTION), "644",
                              uploader=self.uploader)
            have_conf = "yes" in self._runner.run(f"[ -f {shell_quote(an.CONF)} ] && echo yes",
                                                  timeout=5.0).stdout
            if not have_conf:
                remote_files.copy(self._runner, an.CONF, remote_files.read(an.CONF), "644",
                                  uploader=self.uploader)
        except remote_files.CopyError as e:
            self._complete_substep(step, "error")
            return _fail(journal, start, str(e))
        self._complete_substep(step, "done", library=lib.route, settings="kept" if have_conf else "defaults")

        step = self._add_substep(journal, "apply")
        if lib.changed:
            # a new build replaces one a running service has loaded: restart it once to load the new one
            self._runner.run(f"rm -f {shell_quote(an.DROPIN)}", timeout=5.0)
        st = _apply(self._runner)
        settings = an.parse_read_conf(self._runner.run(an.read_conf_command(), timeout=10.0).stdout)
        wanted = bool(settings and settings.ENABLED)
        if wanted and not st.hooked_pid:
            self._complete_substep(step, "error")
            log = self._runner.run(f"tail -n 5 {shell_quote(an.LOG)}", timeout=5.0).stdout
            return _fail(journal, start, f"The hook isn't in the Android Auto service: {st.state or log}")
        self._complete_substep(step, "done", state=_describe(st))

        hook = parse_pssh_status(self._runner.run(pssh_status_command(), timeout=10.0).stdout).hook
        journal.after_state = {
            "turn-by-turn": _describe(st),
            "settings": f"{an.CONF} ({'kept' if have_conf else 'defaults written'})",
            "library": f"{an.LIB} ({'updated' if lib.changed else 'unchanged'})",
            "monitor": f"{an.MON} ({'updated' if mon.changed else 'unchanged'})",
            "applied at boot": "yes" if hook else
            "NO: the boot hook isn't installed (Enable SSH access with 'Keep after reboot' installs it)",
            "navigation.json": "needs nac-appserver with turn-by-turn (App service: install)",
            "USB updates": uu.record(self._runner, "aanav"),
        }
        if script.backup:
            journal.after_state["replaced (old copy kept)"] = script.backup
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal

    def undo(self, journal: JournalEntry) -> JournalEntry:
        r = self._runner.run(an.remove_command(keep_settings=True), timeout=60.0)
        uu.forget(self._runner, "aanav")
        journal.status = ActionStatus.UNDONE if "AN_REMOVED" in r.stdout else ActionStatus.UNDO_FAILED
        return journal


SETTING_PARAMS = [
    ActionParam("enabled", f"ENABLED: {an.HELP['ENABLED']}", type="bool", required=False, default=False),
    ActionParam("start", f"START: {an.HELP['START']}", type="bool", required=False, default=False),
    ActionParam("turn_image", f"TURN_IMAGE: {an.HELP['TURN_IMAGE']}", type="bool", required=False,
                default=True),
    ActionParam("cluster", f"CLUSTER: {an.HELP['CLUSTER']}", type="bool", required=False, default=False),
    ActionParam("cluster_offset", f"CLUSTER_OFFSET: {an.HELP['CLUSTER_OFFSET']} (0 to {an.OFFSET_MAX}; "
                "find a new firmware's with 'Send a test track to the cluster')",
                type="int", required=False, default=0),
    ActionParam("street_map", f"STREET_MAP: {an.HELP['STREET_MAP']}", type="bool", required=False, default=True),
    ActionParam("lanes", f"LANES: {an.HELP['LANES']}", type="bool", required=False, default=False),
    ActionParam("lane_text", f"LANE_TEXT: {an.HELP['LANE_TEXT']}", type="bool", required=False, default=False),
    ActionParam("quiet_nav", f"QUIET_NAV: {an.HELP['QUIET_NAV']}", type="bool", required=False, default=True),
    ActionParam("lane_test", f"LANE_TEST: {an.HELP['LANE_TEST']}", type="bool", required=False, default=False),
    ActionParam("log", f"LOG: {an.HELP['LOG']}", type="bool", required=False, default=False),
    ActionParam("map", "MAP: the replacements, from>to separated by spaces (UTF-8; empty = none)",
                type="str", required=False, default=an.map_to_text(an.DEFAULT_MAP)),
]


@register
class AanavSettingsAction(Action):
    id = "aanav_settings"
    name = "Android Auto turn-by-turn settings"
    description = f"Write {an.CONF} and apply it (the Android Auto service restarts only on a change)"
    category = "custom"
    danger = DangerLevel.MEDIUM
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
            text = an.render_conf(_settings_from(kwargs)).decode()
        except ValueError:
            text = "(invalid values)"
        return ActionPlan(
            nac_commands=[f"write {an.CONF}:"] + [f"  {line}" for line in text.splitlines()
                                                    if line and not line.startswith("#")]
                         + [f"sh {an.START}  (restarts the Android Auto service only if this changes "
                            "what it runs; a connected phone reconnects)"],
            description="Change the Android Auto turn-by-turn settings",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        settings = _settings_from(kwargs)
        if "AN_SCRIPT" not in self._runner.run(an.status_command(), timeout=10.0).stdout:
            return _fail(journal, start, f"{an.START} isn't on the NAC: run Android Auto turn-by-turn: install")
        try:
            res = remote_files.copy(self._runner, an.CONF, an.render_conf(settings), "644",
                                    uploader=self.uploader)
        except remote_files.CopyError as e:
            return _fail(journal, start, str(e))
        st = _apply(self._runner)
        if settings.ENABLED and not st.hooked_pid:
            return _fail(journal, start, f"Settings written, but the hook isn't in the service: {st.state}")
        if not settings.ENABLED and st.hooked_pid:
            return _fail(journal, start, f"Settings written, but the service still has the hook: {st.state}")
        journal.after_state = {
            "settings": an.CONF + (" (unchanged)" if not res.changed else ""),
            "turn-by-turn": _describe(st),
            "turn pictures": ("on: the phone sends its own picture with each turn (from its next "
                              "connect; nac-appserver: navturn.json)") if settings.TURN_IMAGE else "off",
            "car's displays": ("on: nac-appserver sends Android Auto's turns while it guides "
                               "(needs the App service with this feature)") if settings.CLUSTER else "off",
            "signal ID offset": f"+{settings.CLUSTER_OFFSET} (nac-appserver uses it at once)",
            "street names": (f"replaced: {an.map_to_text(settings.MAP) or '(no replacements)'}"
                             if settings.STREET_MAP else "sent as they are"),
            "lane experiment": ("on: the NAC reports Android Auto 1.6 from the phone's next connect")
                               if settings.LANES else "off",
            "texts in the lane picture": "on: street, distance left and arrival time" if settings.LANE_TEXT else "off",
            "the NAC's own navigation": "kept off the displays while Android Auto guides" if settings.QUIET_NAV else "may write to the displays",
            "junction picture test": "on" if settings.LANE_TEST else "off",
            "logging": "on: /tmp/nac-aanav*.log, with the streets of the route" if settings.LOG else "off",
        }
        if res.backup:
            journal.after_state["previous settings kept as"] = res.backup
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal


@register
class RemoveAanav(Action):
    id = "aanav_remove"
    name = "Remove Android Auto turn-by-turn"
    description = "Take the hook out of the Android Auto service and delete its files"
    category = "custom"
    danger = DangerLevel.MEDIUM
    reversibility = Reversibility.IRREVERSIBLE
    params = [ActionParam("keep_settings", "Keep the settings file", type="bool", required=False, default=True)]

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        files = [an.LIB, an.MON, an.START, an.DESCRIPTION] + ([] if kwargs.get("keep_settings", True) else [an.CONF])
        return ActionPlan(nac_commands=[f"rm {an.DROPIN}; systemctl daemon-reload",
                                        f"systemctl restart {an.UNIT}  (only if it has the hook)",
                                        f"rm {' '.join(files)}"],
                          description="Remove Android Auto turn-by-turn")

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        keep = bool(kwargs.get("keep_settings", True))
        r = self._runner.run(an.remove_command(keep), timeout=60.0)
        if "AN_REMOVED" not in r.stdout:
            return _fail(journal, start, f"Removal failed: {r.stdout}")
        uu.forget(self._runner, "aanav")
        journal.after_state = {
            "Android Auto service": "restarted without the hook" if "AN_RESTARTED" in r.stdout
            else "didn't have the hook (not restarted)",
            "settings": "kept" if keep else "deleted",
        }
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal
