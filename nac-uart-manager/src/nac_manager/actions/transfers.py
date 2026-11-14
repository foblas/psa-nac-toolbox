"""File transfer actions integrating UART orchestration with TCP send."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from nac_manager.actions.base import Action, ActionParam, ActionPlan
from nac_manager.actions.firewall import TemporaryPortRule
from nac_manager.actions.registry import register
from nac_manager.models import (
    ActionStatus,
    DangerLevel,
    JournalEntry,
    Reversibility,
)
from nac_manager.shell.quoting import shell_quote, validate_ip, validate_port
from nac_manager.transfers.checksums import local_file_size, local_sha256
from nac_manager.transfers.netcat import NetcatTransfer, TransferError


@register
class TransferFile(Action):
    id = "transfer_file"
    name = "Transfer file to NAC"
    description = "Upload a file from Windows to NAC via UART-managed netcat receiver"
    category = "transfer"
    danger = DangerLevel.LOW
    reversibility = Reversibility.PARTIAL
    params = [
        ActionParam("local_path", "Windows file path to transfer"),
        ActionParam("remote_dir", "NAC destination directory", required=False, default="/tmp"),
        ActionParam("remote_name", "Override remote filename", required=False, default=""),
        ActionParam("nac_ip", "NAC IP address"),
        ActionParam("port", "Transfer port", type="int", required=False, default=9001),
        ActionParam("source_ip", "Windows host IP (for firewall rules)"),
        ActionParam("interface", "NAC interface", required=False, default="unifi0"),
        ActionParam("manage_firewall", "Auto-add/remove firewall rules", type="bool", required=False, default=True),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        issues = []
        lp = kwargs.get("local_path", "")
        if lp and not Path(lp).exists():
            issues.append(f"File not found: {lp}")
        if not kwargs.get("nac_ip"):
            issues.append("NAC IP required")
        if not kwargs.get("source_ip"):
            issues.append("Source IP required for firewall rules")
        return issues

    def plan(self, **kwargs: Any) -> ActionPlan:
        local_path = Path(kwargs["local_path"])
        remote_dir = kwargs.get("remote_dir", "/tmp")
        remote_name = kwargs.get("remote_name") or local_path.name
        port = int(kwargs.get("port", 9001))
        src = kwargs.get("source_ip", "?")
        iface = kwargs.get("interface", "unifi0")
        manage_fw = kwargs.get("manage_firewall", True)

        fw_open, fw_close = TemporaryPortRule.plan_commands(iface, src, port) if manage_fw else ([], [])
        cmds = [f"mkdir -p {remote_dir}", *fw_open]
        cmds.append(f"busybox nc -l -p {port} > {remote_dir}/{remote_name}.part &")
        cmds.append(f"[Windows TCP send → {port}]")
        cmds.append(f"mv {remote_dir}/{remote_name}.part {remote_dir}/{remote_name}")
        cmds.extend(fw_close)

        undo = [f"rm {remote_dir}/{remote_name}"]

        return ActionPlan(
            nac_commands=cmds,
            host_commands=[f"TCP stream {local_path} → {port}"],
            undo_commands=undo,
            description=f"Transfer {local_path.name} ({local_file_size(local_path)} bytes) → {remote_dir}/{remote_name}",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        local_path = Path(kwargs["local_path"])
        remote_dir = kwargs.get("remote_dir", "/tmp")
        remote_name = kwargs.get("remote_name") or local_path.name
        nac_ip = validate_ip(kwargs["nac_ip"])
        port = validate_port(int(kwargs.get("port", 9001)))
        source_ip = validate_ip(kwargs["source_ip"])
        iface = kwargs.get("interface", "unifi0")
        manage_fw = kwargs.get("manage_firewall", True)

        journal.status = ActionStatus.RUNNING
        start = time.time()
        fw = TemporaryPortRule(self._runner, iface, source_ip, port) if manage_fw else None

        try:
            # Open the transfer port only for the duration of the copy
            if fw:
                step = self._add_substep(journal, "open_transfer_port")
                fw.__enter__()
                self._complete_substep(step, "done", added=list(fw.added), already_open=sorted(fw.preexisting))

            # Run transfer
            step = self._add_substep(journal, "transfer_file")
            transfer = NetcatTransfer(self._runner)
            progress = transfer.send_file(
                local_path=local_path,
                remote_dir=remote_dir,
                remote_name=remote_name,
                nac_ip=nac_ip,
                port=port,
            )
            self._complete_substep(step, "done")

            journal.after_state = {
                "remote_path": f"{remote_dir}/{remote_name}",
                "size": progress.total_bytes,
                "local_hash": progress.local_hash,
                "remote_hash": progress.remote_hash,
                "verified": progress.verified,
                "rate_bps": progress.rate_bps,
            }
            journal.resources = {
                "remote_path": f"{remote_dir}/{remote_name}",
                "local_hash": progress.local_hash,
            }
            journal.undo_plan = f"rm {remote_dir}/{remote_name}"
            journal.reversibility = Reversibility.PARTIAL
            journal.status = ActionStatus.VERIFIED

        except TransferError as e:
            journal.status = ActionStatus.FAILED
            journal.error = str(e)
        except Exception as e:
            journal.status = ActionStatus.FAILED
            journal.error = f"Unexpected error: {e}"
        finally:
            # Close exactly the rules we opened (never a pre-existing one)
            if fw and fw.added:
                step = self._add_substep(journal, "close_transfer_port")
                fw.__exit__(None, None, None)
                self._complete_substep(step, "done")

            journal.duration = time.time() - start

        return journal

    def undo(self, journal: JournalEntry) -> JournalEntry:
        remote_path = journal.resources.get("remote_path", "")
        local_hash = journal.resources.get("local_hash", "")
        if not remote_path:
            journal.status = ActionStatus.UNDO_FAILED
            journal.error = "No remote path recorded"
            return journal

        # Verify file identity before removing
        from nac_manager.transfers.checksums import remote_sha256
        h = remote_sha256(self._runner, remote_path)
        if h and local_hash and h != local_hash:
            journal.status = ActionStatus.UNDO_FAILED
            journal.error = "File has been modified since transfer — refusing to delete"
            return journal

        r = self._runner.run(f"rm {shell_quote(remote_path)}", timeout=5.0)
        journal.status = ActionStatus.UNDONE if r.success else ActionStatus.UNDO_FAILED
        return journal


@register
class DownloadFile(Action):
    id = "download_file"
    name = "Download file from NAC"
    description = "Copy a file from the NAC to this PC over the network (BusyBox nc)"
    category = "transfer"
    danger = DangerLevel.LOW  # opens a port to this PC only, for the duration of the copy
    reversibility = Reversibility.READ_ONLY  # nothing on the NAC is changed
    params = [
        ActionParam("remote_path", "File on the NAC"),
        ActionParam("local_path", "Destination path on this PC"),
        ActionParam("nac_ip", "NAC IP address", type="ip"),
        ActionParam("source_ip", "This PC's IP address", type="ip"),
        ActionParam("port", "Transfer port", type="int", required=False, default=9001),
        ActionParam("interface", "NAC interface", required=False, default="unifi0"),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        issues = []
        for key, label in (("nac_ip", "NAC IP"), ("source_ip", "This PC's IP")):
            try:
                validate_ip(kwargs.get(key, ""))
            except ValueError:
                issues.append(f"{label} missing or invalid")
        if not Path(kwargs.get("local_path", "")).parent.is_dir():
            issues.append(f"Local folder not found: {Path(kwargs.get('local_path', '')).parent}")
        return issues

    def plan(self, **kwargs: Any) -> ActionPlan:
        remote = kwargs["remote_path"]
        port = int(kwargs.get("port", 9001))
        fw_open, fw_close = TemporaryPortRule.plan_commands(
            kwargs.get("interface", "unifi0"), kwargs.get("source_ip", "?"), port)
        return ActionPlan(
            nac_commands=[f"sha256sum {remote}", *fw_open, f"busybox nc -l -p {port} < {remote} &", *fw_close],
            host_commands=[f"TCP receive {kwargs.get('nac_ip', '?')}:{port} → {kwargs['local_path']}"],
            description=f"Download {remote} → {kwargs['local_path']}",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        remote = kwargs["remote_path"]
        local = Path(kwargs["local_path"])
        nac_ip = validate_ip(kwargs["nac_ip"])
        source_ip = validate_ip(kwargs["source_ip"])
        port = validate_port(int(kwargs.get("port", 9001)))
        iface = kwargs.get("interface", "unifi0")

        journal.status = ActionStatus.RUNNING
        start = time.time()
        try:
            with TemporaryPortRule(self._runner, iface, source_ip, port) as fw:
                self._add_substep(journal, "open_transfer_port", "done",
                                  added=list(fw.added), already_open=sorted(fw.preexisting))
                step = self._add_substep(journal, "download")
                progress = NetcatTransfer(self._runner).receive_file(
                    remote, local, nac_ip, port, progress_cb=kwargs.get("progress_cb"))
                self._complete_substep(step, "done")
            journal.after_state = {
                "local_path": str(local),
                "size": progress.total_bytes,
                "sha256": progress.local_hash,
                "verified": progress.verified,
                "rate_bps": round(progress.rate_bps),
            }
            journal.status = ActionStatus.VERIFIED
        except (TransferError, RuntimeError, OSError) as e:
            journal.status = ActionStatus.FAILED
            journal.error = str(e)
        journal.duration = time.time() - start
        return journal


@register
class TransferDropbear(Action):
    id = "transfer_dropbear"
    name = "Transfer & set up Dropbear SSH"
    description = "Transfer dropbearmulti binary, create symlinks, ready for SSH start"
    category = "transfer"
    danger = DangerLevel.LOW
    reversibility = Reversibility.PARTIAL
    params = [
        ActionParam("local_path", "Windows path to dropbearmulti binary"),
        ActionParam("nac_ip", "NAC IP address"),
        ActionParam("port", "Transfer port", type="int", required=False, default=9001),
        ActionParam("source_ip", "Windows host IP"),
        ActionParam("interface", "NAC interface", required=False, default="unifi0"),
        ActionParam("ssh_dir", "Remote SSH directory", required=False, default="/tmp/ssh"),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        issues = []
        lp = kwargs.get("local_path", "")
        if lp and not Path(lp).exists():
            issues.append(f"File not found: {lp}")
        if not kwargs.get("nac_ip"):
            issues.append("NAC IP required")
        return issues

    def plan(self, **kwargs: Any) -> ActionPlan:
        local_path = Path(kwargs["local_path"])
        ssh_dir = kwargs.get("ssh_dir", "/tmp/ssh")
        port = int(kwargs.get("port", 9001))
        fw_open, fw_close = TemporaryPortRule.plan_commands(
            kwargs.get("interface", "unifi0"), kwargs.get("source_ip", "?"), port)
        return ActionPlan(
            nac_commands=[
                f"mkdir -p {ssh_dir}",
                *fw_open,
                f"busybox nc -l -p {port} > {ssh_dir}/dropbearmulti",
                *fw_close,
                f"chmod 755 {ssh_dir}/dropbearmulti",
                f"cd {ssh_dir} && ln -sf dropbearmulti dropbear",
                f"cd {ssh_dir} && ln -sf dropbearmulti dropbearkey",
                f"cd {ssh_dir} && ln -sf dropbearmulti scp",
                f"cd {ssh_dir} && ln -sf dropbearmulti dbclient",
            ],
            host_commands=[f"TCP stream {local_path} → {port}"],
            description=(f"Deploy dropbearmulti ({local_file_size(local_path)} bytes) to {ssh_dir}; "
                         "skipped if the same binary is already there"),
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        local_path = Path(kwargs["local_path"])
        nac_ip = validate_ip(kwargs["nac_ip"])
        port = validate_port(int(kwargs.get("port", 9001)))
        source_ip = validate_ip(kwargs["source_ip"])
        iface = kwargs.get("interface", "unifi0")
        ssh_dir = kwargs.get("ssh_dir", "/tmp/ssh")

        journal.status = ActionStatus.RUNNING
        start = time.time()
        fw = TemporaryPortRule(self._runner, iface, source_ip, port)

        from nac_manager.transfers.netcat import NetcatTransfer, DropbearTransfer
        db = DropbearTransfer(self._runner, NetcatTransfer(self._runner))

        # Nothing to copy if the NAC already has this exact binary (/tmp
        # survives until reboot, so this is the usual case on a re-run).
        step = self._add_substep(journal, "check_existing_binary")
        if db.already_deployed(local_path, ssh_dir):
            self._complete_substep(step, "done", note="same binary already on the NAC")
            db.link_applets(ssh_dir)
            journal.after_state = {"ssh_dir": ssh_dir, "copy": "skipped, same binary already on the NAC"}
            journal.resources = {"ssh_dir": ssh_dir}
            journal.status = ActionStatus.VERIFIED
            journal.duration = time.time() - start
            return journal
        self._complete_substep(step, "done")

        try:
            # Open the transfer port only for the duration of the copy
            step = self._add_substep(journal, "open_transfer_port")
            fw.__enter__()
            self._complete_substep(step, "done", added=list(fw.added), already_open=sorted(fw.preexisting))

            # Transfer
            step = self._add_substep(journal, "transfer_binary")
            progress = db.deploy_dropbearmulti(
                local_path=local_path,
                nac_ip=nac_ip,
                port=port,
                ssh_dir=ssh_dir,
            )
            self._complete_substep(step, "done")

            journal.after_state = {
                "ssh_dir": ssh_dir,
                "size": progress.total_bytes,
                "verified": progress.verified,
            }
            journal.resources = {"ssh_dir": ssh_dir}
            journal.status = ActionStatus.VERIFIED

        except Exception as e:
            journal.status = ActionStatus.FAILED
            journal.error = str(e)
        finally:
            if fw.added:
                step = self._add_substep(journal, "close_transfer_port")
                fw.__exit__(None, None, None)
                self._complete_substep(step, "done")
            journal.duration = time.time() - start

        return journal
