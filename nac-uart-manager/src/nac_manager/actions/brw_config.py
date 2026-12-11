"""Save / restore the browser's settings.ini, restart the browser.
See nac_manager.brw_config. The editor is the Browser tab."""

from __future__ import annotations

import time
from typing import Any

from nac_manager import brw_config as bc
from nac_manager import remote_files
from nac_manager.actions.base import Action, ActionParam, ActionPlan
from nac_manager.actions.registry import register
from nac_manager.models import ActionStatus, DangerLevel, JournalEntry, Reversibility


def restart(runner: Any) -> tuple[ActionStatus, str, str]:
    """Restart the browser: (status, error, page window id)."""
    r = runner.run(bc.restart_command(), timeout=75.0)
    window = next((line.split("=", 1)[1].strip() for line in r.stdout.splitlines()
                   if line.startswith("BRW_WINDOW=")), "")
    if "BRW_RESTART_RC=0" not in r.stdout:
        return ActionStatus.FAILED, f"systemctl failed: {r.stdout.strip()[-200:] or 'no answer'}", window
    if not window:
        return (ActionStatus.PARTIALLY_APPLIED,
                "started, but the browser has no page window yet: open Connected Apps", window)
    return ActionStatus.VERIFIED, "", window


def _write_then_restart(runner: Any, journal: JournalEntry, command: str, expect_sha: str | None,
                        start: float, done: str) -> JournalEntry:
    """Run *command* (it stops the browser and writes settings.ini), then
    start the browser again, whatever the write did."""
    out = runner.run(command, timeout=30.0).stdout
    res = bc.parse_write(out, expect_sha)
    status, error, window = restart(runner)
    journal.after_state = {"settings.ini sha256": res.sha or "-", "page window": window or "-"}
    if res.error:
        journal.status = ActionStatus.FAILED
        journal.error = res.error + ("" if status == ActionStatus.VERIFIED else f"; browser: {error}")
    else:
        journal.status = ActionStatus.VERIFIED if status == ActionStatus.VERIFIED else ActionStatus.PARTIALLY_APPLIED
        journal.error = "" if status == ActionStatus.VERIFIED else f"{done}, but the browser: {error}"
    journal.duration = time.time() - start
    return journal


@register
class SaveBrowserSettings(Action):
    id = "brw_settings_save"
    name = "Save the browser's settings"
    description = "Write an edited settings.ini of Connected Apps, restarting the browser"
    category = "custom"
    danger = DangerLevel.MEDIUM
    reversibility = Reversibility.FULLY
    params = [
        ActionParam("content", "The whole new settings.ini"),
        ActionParam("base_sha", "SHA-256 of settings.ini as read (refused if it changed since)"),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        issues = []
        content = str(kwargs.get("content") or "")
        if not content.strip():
            issues.append("the new file is empty")
        if "\r" in content:
            issues.append("the new file has CR line endings")
        if problem := bc.check_doc(bc.IniDoc(content)):
            issues.append(problem)
        return issues

    def plan(self, **kwargs: Any) -> ActionPlan:
        return ActionPlan(
            nac_commands=[f"copy the new file to {bc.STAGE}",
                          f"stop the browser ({bc.APP_SERVICE}, {bc.ENGINE_SERVICE})",
                          f"keep {bc.SETTINGS} as {bc.NAME}.orig (first save only), put the new file in place",
                          "start the browser again"],
            undo_commands=[f"Browser tab > Restore original (copies {bc.NAME}.orig back)"],
            description="Save the browser's settings.ini",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        content = str(kwargs["content"])
        if not content.endswith("\n"):
            content += "\n"
        stage_dir = bc.STAGE.rsplit("/", 1)[0]
        self._runner.run(f"mkdir -p {stage_dir} && chmod 700 {stage_dir}", timeout=10.0)
        try:
            remote_files.copy(self._runner, bc.STAGE, content.encode(), "600", uploader=self.uploader)
        except remote_files.CopyError as e:
            journal.status, journal.error = ActionStatus.FAILED, str(e)
            journal.duration = time.time() - start
            return journal
        new_sha = bc.sha256(content)
        return _write_then_restart(self._runner, journal, bc.write_command(str(kwargs["base_sha"]), new_sha),
                                   new_sha, start, "saved")


@register
class RestoreBrowserSettings(Action):
    id = "brw_settings_restore"
    name = "Restore the browser's settings"
    description = "Put settings.ini.orig (as before the first save) back, restarting the browser"
    category = "custom"
    danger = DangerLevel.MEDIUM
    reversibility = Reversibility.PARTIAL
    params: list[ActionParam] = []

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        return ActionPlan(nac_commands=["stop the browser", f"copy {bc.NAME}.orig over {bc.SETTINGS}",
                                        "start the browser again"],
                          undo_commands=["(the edited file isn't kept)"],
                          description="Restore the browser's settings.ini")

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        return _write_then_restart(self._runner, journal, bc.restore_command(), None, start, "restored")


@register
class RestartBrowser(Action):
    id = "browser_restart"
    name = "Restart the browser"
    description = "Restart Connected Apps and its browser engine (they read their settings when they start)"
    category = "custom"
    danger = DangerLevel.LOW
    reversibility = Reversibility.FULLY
    params: list[ActionParam] = []

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        return ActionPlan(nac_commands=[f"systemctl stop {bc.APP_SERVICE} {bc.ENGINE_SERVICE}",
                                        f"systemctl restart {bc.FACTORY_SERVICE}",
                                        f"systemctl start {bc.APP_SERVICE}",
                                        "wait for the browser's page window (up to 20 s; once more if it doesn't come)"],
                          undo_commands=["(nothing to undo)"], description="Restart the browser")

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        journal.status, journal.error, window = restart(self._runner)
        journal.after_state = {"page window": window or "-"}
        journal.duration = time.time() - start
        return journal
