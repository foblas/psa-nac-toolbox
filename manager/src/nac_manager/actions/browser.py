"""Open a URL in the NAC's browser (Connected Apps). See nac_manager.browser."""

from __future__ import annotations

import time
from typing import Any

from nac_manager import browser
from nac_manager.actions.base import Action, ActionParam, ActionPlan
from nac_manager.actions.registry import register
from nac_manager.models import ActionStatus, DangerLevel, JournalEntry, Reversibility


@register
class OpenUrl(Action):
    id = "browser_open_url"
    name = "Open a URL in the browser"
    description = "Load a URL into the NAC's browser (Connected Apps) and show it"
    category = "custom"
    danger = DangerLevel.LOW
    reversibility = Reversibility.PARTIAL
    params = [
        ActionParam("url", "URL (http://, https://, data:, file://)", presets=browser.URL_PRESETS),
        ActionParam("show", "Bring up the browser screen", type="bool", required=False, default=True),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        problem = browser.check_url(str(kwargs.get("url") or ""))
        return [problem] if problem else []

    def plan(self, **kwargs: Any) -> ActionPlan:
        url = str(kwargs.get("url") or "")
        commands = [
            f"find the browser's page window ({browser.ENGINE} /Browser getPageWindows)",
            f"load {url} into it (conn.brw.IWebPageWindow.load)",
        ]
        if kwargs.get("show", True):
            commands.append(f"show the browser screen ({browser.PORTAL} sltShowPortalBrowserScreen 0)")
        return ActionPlan(
            nac_commands=commands,
            undo_commands=["(none: the browser keeps this page until something else is loaded)"],
            description="Open a URL in Connected Apps",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        url = str(kwargs["url"]).strip()
        show = bool(kwargs.get("show", True))
        try:
            r = self._runner.run(browser.open_url_command(url, show), timeout=20.0)
        except ValueError as e:  # the UART console's line limit
            journal.status = ActionStatus.FAILED
            journal.error = f"{e}. Connect over SSH for a URL this long."
            journal.duration = time.time() - start
            return journal
        _finish(journal, browser.parse_open(r.stdout), r.stdout, show, "loaded")
        journal.duration = time.time() - start
        return journal


@register
class ReloadPage(Action):
    id = "browser_reload"
    name = "Reload the browser page"
    description = "Reload the page the NAC's browser (Connected Apps) shows now"
    category = "custom"
    danger = DangerLevel.LOW
    reversibility = Reversibility.FULLY
    params = [
        ActionParam("show", "Bring up the browser screen", type="bool", required=False, default=True),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        commands = [
            f"find the browser's page window ({browser.ENGINE} /Browser getPageWindows)",
            "reload its page (conn.brw.IWebPageWindow.reload)",
        ]
        if kwargs.get("show", True):
            commands.append(f"show the browser screen ({browser.PORTAL} sltShowPortalBrowserScreen 0)")
        return ActionPlan(nac_commands=commands, undo_commands=["(nothing to undo)"],
                          description="Reload the page in Connected Apps")

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        show = bool(kwargs.get("show", True))
        r = self._runner.run(browser.reload_command(show), timeout=20.0)
        _finish(journal, browser.parse_open(r.stdout), r.stdout, show, "reloaded")
        journal.duration = time.time() - start
        return journal


def _finish(journal: JournalEntry, res: browser.OpenResult, stdout: str, show: bool, done: str) -> None:
    journal.after_state = {"page window": res.window or "-", "page now": res.url or "-"}
    if show:
        journal.after_state["browser screen"] = "shown" if res.shown else "NOT shown"
    if res.error or not res.loaded:
        journal.status = ActionStatus.FAILED
        journal.error = res.error or f"no answer from the browser: {stdout[-200:]}"
    elif show and not res.shown:
        journal.status = ActionStatus.PARTIALLY_APPLIED
        journal.error = f"the page was {done}, but the browser screen didn't come up"
    else:
        journal.status = ActionStatus.VERIFIED
