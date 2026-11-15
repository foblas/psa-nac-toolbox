"""Firmware backup over SSH (see nac_manager.backup)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from nac_manager.actions.base import Action, ActionParam, ActionPlan
from nac_manager.actions.registry import register
from nac_manager.backup import (
    DEFAULT_BACKUP_DIR,
    BackupCancelled,
    format_progress,
    run_backup,
    stream_command,
)
from nac_manager.backup_usb import run_usb_backup
from nac_manager.models import ActionStatus, DangerLevel, JournalEntry, Reversibility
from nac_manager.nac_ssh import DEFAULT_PORT, NacSsh, SshError
from nac_manager.shell.quoting import validate_ip

# action parameter -> backup group
GROUP_PARAMS = {
    "nand": "nand",
    "ubi": "ubi",
    "emmc_boot": "emmc-boot",
    "emmc_p2": "emmc-p2",
    "emmc_p3": "emmc-p3",
    "emmc_p4": "emmc-p4",
}
GROUP_PARAM_INFO = [
    ActionParam("nand", "Raw NAND: mtd0-2 (~1.1 GB, ~8 min)", type="bool", required=False, default=True),
    ActionParam("ubi", "UBI volumes, one image each (~0.8 GB)", type="bool", required=False, default=True),
    ActionParam("emmc_boot", "eMMC boot areas + p1 (~170 MB)", type="bool", required=False, default=True),
    ActionParam("emmc_p2", "eMMC p2 /mnt/mmc_ovip (~4 GB, ~35 min)", type="bool", required=False, default=False),
    ActionParam("emmc_p3", "eMMC p3 rw data (~1.2 GB)", type="bool", required=False, default=False),
    ActionParam("emmc_p4", "eMMC p4 maps (~26 GB, hours)", type="bool", required=False, default=False),
]
USB_PARAM = ActionParam("to_usb", "Save to the USB drive on the NAC (faster)", type="bool",
                        required=False, default=False)
OUT_PARAM = ActionParam("out_dir", "Resume into folder (empty = new)", required=False, default="")


def selected_groups(kwargs: dict[str, Any]) -> list[str]:
    return [g for p, g in GROUP_PARAMS.items()
            if kwargs.get(p, next(i.default for i in GROUP_PARAM_INFO if i.name == p))]


@register
class BackupFirmware(Action):
    id = "backup_firmware"
    name = "Back up firmware"
    description = "Copy the NAC's flash (NAND, UBI volumes, eMMC) to this PC, SHA-256 verified (needs SSH)"
    category = "diagnostics"
    danger = DangerLevel.SAFE
    reversibility = Reversibility.READ_ONLY
    needs_console = False  # SSH only
    interactive = True  # long-running: live log, progress and Stop
    params = [
        ActionParam("nac_ip", "NAC IP address", type="ip"),
        ActionParam("ssh_port", "SSH port", type="int", required=False, default=DEFAULT_PORT),
        *GROUP_PARAM_INFO,
        USB_PARAM,
        OUT_PARAM,
    ]

    def check(self, **kwargs: Any) -> list[str]:
        issues = []
        try:
            validate_ip(kwargs.get("nac_ip", ""))
        except ValueError:
            issues.append("NAC IP missing or invalid")
        if not selected_groups(kwargs):
            issues.append("Nothing selected to back up")
        return issues

    def plan(self, **kwargs: Any) -> ActionPlan:
        groups = selected_groups(kwargs)
        to_usb = kwargs.get("to_usb", False)
        if to_usb:
            out = f"USB drive on the NAC: /media/<drive>/{kwargs.get('out_dir') or 'nac-backup-<date>-<time>'}"
        else:
            out = kwargs.get("out_dir") or str(DEFAULT_BACKUP_DIR / "nac-<date>-<time>")
        warnings = []
        if to_usb:
            warnings.append("The USB drive is remounted read-write for the backup and read-only "
                            "afterwards. Images over 4 GiB are split into 2 GiB parts on FAT drives.")
        if any(g in groups for g in ("ubi", "emmc-p3")):
            warnings.append("Some UBI volumes / p3 are mounted read-write: their copies may be "
                            "inconsistent if the NAC writes during the backup.")
        return ActionPlan(
            nac_commands=[
                "list /proc/mtd, /sys/class/ubi, /sys/block/mmcblk*",
                ("per image: <read> | tee <fifo for sha256sum> > /media/<drive>/<folder>/<image>.part; "
                 "sync; drop caches; sha256sum <image>.part (read back)") if to_usb else
                "per image: " + stream_command("<nanddump --bb=padbad | cat /dev/ubi.. | dd if=/dev/mmcblk..>"),
            ],
            host_commands=[
                f"ssh -p {kwargs.get('ssh_port', DEFAULT_PORT)} root@{kwargs.get('nac_ip', '?')}",
                f"groups: {', '.join(groups) or '(none)'}",
                f"save to {out}  (+ manifest.json, SHA256SUMS, info.txt)",
            ],
            warnings=warnings,
            description="Read-only: nothing on the NAC is changed",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        log = kwargs.get("log") or (lambda _m: None)
        status = kwargs.get("status")
        out_dir = kwargs.get("out_dir") or None
        journal.status = ActionStatus.RUNNING
        start = time.time()
        try:
            ssh = NacSsh(validate_ip(kwargs["nac_ip"]), int(kwargs.get("ssh_port", DEFAULT_PORT)))
            show = dict(progress=(lambda p: status(format_progress(p))) if status else None,
                        log=log, cancel=kwargs.get("cancel"))
            if kwargs.get("to_usb"):
                result = run_usb_backup(ssh, selected_groups(kwargs), None, out_dir, **show)  # type: ignore[arg-type]
            else:
                result = run_backup(ssh, selected_groups(kwargs), Path(out_dir) if out_dir else None,
                                    **show)  # type: ignore[arg-type]
            journal.after_state = {
                "folder": str(result.folder),
                "saved": len(result.saved),
                "skipped (already there)": len(result.skipped),
                "size": f"{result.total_bytes / 1e6:.1f} MB",
                "minutes": round(result.seconds / 60, 1),
            }
            journal.status = ActionStatus.VERIFIED
        except BackupCancelled:
            journal.status = ActionStatus.FAILED
            journal.error = ("Stopped. Images saved so far are kept; run again with the same folder "
                             "to resume.")
        except (SshError, OSError, ValueError) as e:
            journal.status = ActionStatus.FAILED
            hint = " Is SSH enabled? (Tasks > Enable SSH access)" if "ssh" in str(e).lower() else ""
            journal.error = f"{str(e).rstrip('.')}.{hint}"
        journal.duration = time.time() - start
        return journal
