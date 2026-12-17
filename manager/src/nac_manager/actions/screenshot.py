"""Screenshot of a NAC display, over SSH (see nac_manager.screenshot)."""

from __future__ import annotations

import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from nac_manager.actions.base import Action, ActionParam, ActionPlan
from nac_manager.actions.registry import register
from nac_manager.bundle import home
from nac_manager.models import ActionStatus, DangerLevel, JournalEntry, Reversibility
from nac_manager.nac_ssh import DEFAULT_PORT, NacSsh, SshError
from nac_manager.screenshot import capture
from nac_manager.shell.quoting import validate_ip

DEFAULT_SCREENSHOT_DIR = home() / "screenshots"


def open_file(path: Path) -> None:
    """Open a file with the default viewer (best effort)."""
    if sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined]


@register
class TakeScreenshot(Action):
    id = "take_screenshot"
    name = "Take screenshot"
    description = "Save what a NAC display shows as a PNG on this PC (needs SSH)"
    category = "diagnostics"
    danger = DangerLevel.SAFE
    reversibility = Reversibility.READ_ONLY
    needs_console = False  # SSH only
    params = [
        ActionParam("nac_ip", "NAC IP address", type="ip"),
        ActionParam("ssh_port", "SSH port", type="int", required=False, default=DEFAULT_PORT),
        ActionParam("fb", "Framebuffer (0 = main display)", type="int", required=False, default=0),
        ActionParam("out_dir", "Folder on this PC", required=False, default=str(DEFAULT_SCREENSHOT_DIR)),
        ActionParam("open_after", "Open the image", type="bool", required=False, default=True),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        try:
            validate_ip(kwargs.get("nac_ip", ""))
        except ValueError:
            return ["NAC IP missing or invalid"]
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        fb = int(kwargs.get("fb", 0))
        port = int(kwargs.get("ssh_port", DEFAULT_PORT))
        return ActionPlan(
            nac_commands=[
                f"cat /sys/class/graphics/fb{fb}/{{virtual_size,bits_per_pixel,stride,mode,pan}}",
                f"dd if=/dev/fb{fb} (visible rows only) | gzip -1",
            ],
            host_commands=[
                f"ssh -p {port} root@{kwargs.get('nac_ip', '?')}",
                f"save PNG in {kwargs.get('out_dir') or DEFAULT_SCREENSHOT_DIR}",
            ],
            description=f"Screenshot of /dev/fb{fb} over SSH (read-only)",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        fb = int(kwargs.get("fb", 0))
        out_dir = Path(kwargs.get("out_dir") or DEFAULT_SCREENSHOT_DIR)
        ssh = NacSsh(validate_ip(kwargs["nac_ip"]), int(kwargs.get("ssh_port", DEFAULT_PORT)))
        journal.status = ActionStatus.RUNNING
        start = time.time()
        try:
            step = self._add_substep(journal, "capture")
            info, png = capture(ssh, fb)
            self._complete_substep(step, "done")
            out_dir.mkdir(parents=True, exist_ok=True)
            path = out_dir / f"nac-fb{fb}-{datetime.now():%Y%m%d-%H%M%S}.png"
            path.write_bytes(png)
            journal.after_state = {
                "saved": str(path),
                "display": f"{info.name} {info.width}x{info.height}, {info.bpp} bpp",
            }
            journal.status = ActionStatus.VERIFIED
            if kwargs.get("open_after", True):
                try:
                    open_file(path)
                except OSError:
                    pass
        except (SshError, OSError, ValueError) as e:
            journal.status = ActionStatus.FAILED
            hint = " Is SSH enabled? (Tasks > Enable SSH access)" if "ssh" in str(e).lower() else ""
            journal.error = f"{str(e).rstrip('.')}.{hint}"
        journal.duration = time.time() - start
        return journal
