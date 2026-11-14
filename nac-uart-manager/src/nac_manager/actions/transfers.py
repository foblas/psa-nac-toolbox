"""File transfer actions integrating UART orchestration with TCP send."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from nac_manager.actions.base import Action, ActionParam, ActionPlan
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

        cmds = [f"mkdir -p {remote_dir}"]
        if manage_fw:
            cmds.append(f"iptables -I INPUT 1 -i {iface} -s {src} -p tcp --dport {port} -j ACCEPT")
            cmds.append(f"iptables -I OUTPUT 1 -o {iface} -d {src} -p tcp --sport {port} -j ACCEPT")
        cmds.append(f"busybox nc -l -p {port} > {remote_dir}/{remote_name}.part &")
        cmds.append(f"[Windows TCP send → {port}]")
        cmds.append(f"mv {remote_dir}/{remote_name}.part {remote_dir}/{remote_name}")

        undo = []
        if manage_fw:
            undo.append(f"iptables -D INPUT -i {iface} -s {src} -p tcp --dport {port} -j ACCEPT")
            undo.append(f"iptables -D OUTPUT -o {iface} -d {src} -p tcp --sport {port} -j ACCEPT")
        undo.append(f"rm {remote_dir}/{remote_name}")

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
        fw_added = False
        input_spec = f"-i {iface} -s {source_ip} -p tcp --dport {port} -j ACCEPT"
        output_spec = f"-o {iface} -d {source_ip} -p tcp --sport {port} -j ACCEPT"

        try:
            # Add firewall rules
            if manage_fw:
                step = self._add_substep(journal, "add_firewall_rules")
                r1 = self._runner.run(f"iptables -I INPUT 1 {input_spec}", timeout=5.0)
                r2 = self._runner.run(f"iptables -I OUTPUT 1 {output_spec}", timeout=5.0)
                journal.commands.extend([
                    {"command": r1.command, "exit_code": r1.exit_code},
                    {"command": r2.command, "exit_code": r2.exit_code},
                ])
                fw_added = r1.success and r2.success
                self._complete_substep(step, "done" if fw_added else "warning")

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
                "fw_added": fw_added,
                "input_spec": input_spec if fw_added else "",
                "output_spec": output_spec if fw_added else "",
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
            # Always clean up firewall rules
            if manage_fw and fw_added:
                step = self._add_substep(journal, "remove_firewall_rules")
                self._runner.run(f"iptables -D INPUT {input_spec}", timeout=5.0)
                self._runner.run(f"iptables -D OUTPUT {output_spec}", timeout=5.0)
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
        return ActionPlan(
            nac_commands=[
                f"mkdir -p {ssh_dir}",
                f"busybox nc -l -p PORT > {ssh_dir}/dropbearmulti",
                f"chmod 755 {ssh_dir}/dropbearmulti",
                f"cd {ssh_dir} && ln -sf dropbearmulti dropbear",
                f"cd {ssh_dir} && ln -sf dropbearmulti dropbearkey",
                f"cd {ssh_dir} && ln -sf dropbearmulti scp",
                f"cd {ssh_dir} && ln -sf dropbearmulti dbclient",
            ],
            host_commands=[f"TCP stream {local_path}"],
            description=f"Deploy dropbearmulti ({local_file_size(local_path)} bytes) to {ssh_dir}",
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
        input_spec = f"-i {iface} -s {source_ip} -p tcp --dport {port} -j ACCEPT"
        output_spec = f"-o {iface} -d {source_ip} -p tcp --sport {port} -j ACCEPT"
        fw_added = False

        try:
            # Add firewall rules
            step = self._add_substep(journal, "add_firewall")
            r1 = self._runner.run(f"iptables -I INPUT 1 {input_spec}", timeout=5.0)
            r2 = self._runner.run(f"iptables -I OUTPUT 1 {output_spec}", timeout=5.0)
            fw_added = r1.success and r2.success
            self._complete_substep(step, "done" if fw_added else "warning")

            # Transfer
            step = self._add_substep(journal, "transfer_binary")
            from nac_manager.transfers.netcat import NetcatTransfer, DropbearTransfer
            nc = NetcatTransfer(self._runner)
            db = DropbearTransfer(self._runner, nc)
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
            if fw_added:
                self._runner.run(f"iptables -D INPUT {input_spec}", timeout=5.0)
                self._runner.run(f"iptables -D OUTPUT {output_spec}", timeout=5.0)
            journal.duration = time.time() - start

        return journal
