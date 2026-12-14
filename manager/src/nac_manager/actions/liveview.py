"""Live view of a NAC display in the browser, with remote touch (see nac_manager.liveview)."""

from __future__ import annotations

import threading
import time
from typing import Any

from nac_manager.actions.base import Action, ActionParam, ActionPlan
from nac_manager.actions.registry import register
from nac_manager.liveview import TOUCH_DEVICE, serve
from nac_manager.models import ActionStatus, DangerLevel, JournalEntry, Reversibility
from nac_manager.nac_ssh import DEFAULT_PORT, NacSsh, SshError
from nac_manager.shell.quoting import validate_ip, validate_port


@register
class LiveView(Action):
    id = "live_view"
    name = "Live view & remote touch"
    description = ("Show a NAC display in the browser, refreshed as it changes; clicks and drags "
                   "on it are sent to the NAC as touches (needs SSH)")
    category = "diagnostics"
    danger = DangerLevel.LOW  # changes nothing by itself; touches act like a finger on the screen
    reversibility = Reversibility.READ_ONLY
    needs_console = False  # SSH only
    interactive = True  # runs until Stop
    params = [
        ActionParam("nac_ip", "NAC IP address", type="ip"),
        ActionParam("ssh_port", "SSH port", type="int", required=False, default=DEFAULT_PORT),
        ActionParam("fb", "Framebuffer (0 = main display, with touch)", type="int", required=False, default=0),
        ActionParam("web_port", "Web page port on this PC", type="int", required=False, default=8765),
        ActionParam("open_browser", "Open it in the browser", type="bool", required=False, default=True),
        ActionParam("full_colour", "Start in full colour (about 3.5x more data than 5-bit colour; "
                    "also a switch on the page)", type="bool", required=False, default=False),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        issues = []
        try:
            validate_ip(kwargs.get("nac_ip", ""))
        except ValueError:
            issues.append("NAC IP missing or invalid")
        try:
            validate_port(int(kwargs.get("web_port", 8765)))
        except ValueError as e:
            issues.append(f"Web page port: {e}")
        return issues

    def plan(self, **kwargs: Any) -> ActionPlan:
        fb = int(kwargs.get("fb", 0))
        web_port = int(kwargs.get("web_port", 8765))
        return ActionPlan(
            nac_commands=[
                "nac-liveview (copied to /Data/mnt-wt/custom/bin if missing or changed), over one SSH session:",
                f"  sends the 128x48 tiles of /dev/fb{fb} that changed, compressed (5-bit colour by default)",
                f"  touches: input events written to {TOUCH_DEVICE}" if fb == 0 else "  (no touch on this display)",
            ],
            host_commands=[
                f"ssh -p {int(kwargs.get('ssh_port', DEFAULT_PORT))} root@{kwargs.get('nac_ip', '?')}",
                f"web page on http://127.0.0.1:{web_port}/ (this PC only), until Stop",
            ],
            warnings=["Clicks on the page press the NAC's touchscreen: they act like a real finger"]
            if fb == 0 else [],
            description="Live view (and remote touch) in the browser",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        status = kwargs.get("status") or (lambda _m: None)
        log = kwargs.get("log") or (lambda _m: None)
        cancel: threading.Event = kwargs.get("cancel") or threading.Event()
        fb = int(kwargs.get("fb", 0))
        web_port = int(kwargs.get("web_port", 8765))
        journal.status = ActionStatus.RUNNING
        start = time.time()
        try:
            ssh = NacSsh(validate_ip(kwargs["nac_ip"]), int(kwargs.get("ssh_port", DEFAULT_PORT)))
            log(f"Live view at http://127.0.0.1:{web_port}/  - press Stop to end it")
            serve(ssh, fb, web_port, bool(kwargs.get("open_browser", True)), cancel, status=status,
                  full_colour=bool(kwargs.get("full_colour", False)))
            journal.after_state = {"live view": f"http://127.0.0.1:{web_port}/ (ended)",
                                   "minutes": round((time.time() - start) / 60, 1)}
            journal.status = ActionStatus.VERIFIED
        except (SshError, OSError, ValueError) as e:
            journal.status = ActionStatus.FAILED
            hint = " Is SSH enabled? (Tasks > Enable SSH access)" if "ssh" in str(e).lower() else ""
            if isinstance(e, OSError) and getattr(e, "winerror", None) == 10048 or "in use" in str(e).lower():
                hint = f" Port {web_port} is in use: is another live view running?"
            journal.error = f"{str(e).rstrip('.')}.{hint}"
        journal.duration = time.time() - start
        return journal
