"""Permanent SSH: install / remove (see nac_manager.permanent_ssh)."""

from __future__ import annotations

import time
from typing import Any

from nac_manager.actions.base import Action, ActionParam, ActionPlan
from nac_manager.actions.registry import register
from nac_manager.models import ActionStatus, CommandResult, DangerLevel, JournalEntry, Reversibility
from nac_manager import remote_files
from nac_manager.permanent_ssh import (
    NAC,
    ROOT_STILL_RW,
    install_unit_command,
    keep_old_runner_command,
    remove_hook_command,
    remove_ssh_commands,
    root_rc,
    ssh_conf,
    storage_command,
)
from nac_manager.shell.quoting import shell_quote, validate_port

_IFACE_OK = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-+")


def _run_all(runner: Any, commands: list[str], timeout: float = 30.0) -> CommandResult:
    """Run *commands* in order; one result with all their output."""
    outs, rc = [], 0
    for cmd in commands:
        r = runner.run(cmd, timeout=timeout)
        outs.append(r.stdout)
        rc = rc or (r.exit_code if r.exit_code is not None else 1)
    return CommandResult("; ".join(c[:40] for c in commands), rc, "\n".join(outs))


def _fail(journal: JournalEntry, start: float, error: str) -> JournalEntry:
    journal.status = ActionStatus.FAILED
    journal.error = error
    journal.duration = time.time() - start
    return journal


@register
class SshStorage(Action):
    """First step of Enable SSH access: where /tmp/ssh lives."""

    id = "ssh_storage"
    name = "Choose the SSH folder"
    description = "Use /tmp/ssh for this boot only, or link it to /Data/mnt-wt/ssh (kept after reboot)"
    category = "services"
    danger = DangerLevel.LOW
    reversibility = Reversibility.PARTIAL
    prefer_uart = True
    params = [ActionParam("permanent", "Keep after reboot", type="bool", required=False, default=False)]

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        if kwargs.get("permanent"):
            return ActionPlan(
                nac_commands=[f"mkdir -p {NAC.persist}",
                              f"move an existing {NAC.link} into it, then ln -s {NAC.persist} {NAC.link}"],
                description=f"Keep the SSH files in {NAC.persist} (writable flash, survives reboots)",
            )
        return ActionPlan(nac_commands=[f"check that permanent SSH isn't installed ({NAC.link} "
                                        f"not linked to {NAC.persist})"],
                          description=f"SSH files in {NAC.link} (gone after a reboot)")

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        permanent = bool(kwargs.get("permanent"))
        r = self._runner.run(storage_command(permanent), timeout=30.0)
        journal.commands.append({"command": r.command, "exit_code": r.exit_code})
        if "STORAGE=installed" in r.stdout:
            return _fail(journal, start,
                         "Permanent SSH is installed (it starts at every boot). Tick 'Keep after "
                         "reboot' to update it, or run Remove permanent SSH first.")
        if "STORAGE=" not in r.stdout:
            return _fail(journal, start, f"Could not set up {NAC.link}: {r.stdout}")
        journal.after_state = {"ssh_dir": NAC.persist if permanent else NAC.link}
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal


@register
class InstallPermanentSsh(Action):
    id = "ssh_permanent_install"
    name = "Start SSH at every boot"
    description = ("Boot hook (one systemd unit on the root filesystem) plus a start-up script on "
                   "/Data/mnt-wt that opens the SSH port and starts Dropbear at every boot")
    category = "services"
    danger = DangerLevel.HIGH
    reversibility = Reversibility.FULLY
    prefer_uart = True
    params = [
        ActionParam("port", "SSH port", type="int", required=False, default=2222),
        ActionParam("interface", "Only on interface (empty = any)", required=False, default=""),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        iface = kwargs.get("interface") or ""
        if not set(iface) <= _IFACE_OK:
            return [f"Invalid interface name: {iface!r}"]
        try:
            validate_port(int(kwargs.get("port", 2222)))
        except ValueError as e:
            return [str(e)]
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        port = int(kwargs.get("port", 2222))
        iface = kwargs.get("interface") or ""
        return ActionPlan(
            nac_commands=[
                f"{NAC.runner}: runs {NAC.start_d}/*.sh at boot",
                f"{NAC.unit} + link in lazy.target.wants (root fs remounted rw for this, "
                "only if not already installed)",
                f"{NAC.dropin}: {NAC.link} -> {NAC.persist}, /tmp/scp, host key, "
                f"iptables -I INPUT/OUTPUT port {port}{f' on {iface}' if iface else ''}, start dropbear",
                f"sh {NAC.dropin}  (now: open the port)",
            ],
            undo_commands=["stop dropbear, close the port, delete the start-up script and "
                           f"{NAC.persist} (the boot hook stays)"],
            warnings=[
                f"Root SSH with a BLANK PASSWORD on port {port}, open to any address"
                + (f" on {iface}" if iface else " on every interface") + ", at every boot",
                "Changes the read-only root filesystem once (the boot hook)",
            ],
            description="Start Dropbear at every boot",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        port = validate_port(int(kwargs.get("port", 2222)))
        iface = kwargs.get("interface") or ""
        journal.status = ActionStatus.RUNNING

        step = self._add_substep(journal, "check_files")
        r = self._runner.run(f"[ \"$(readlink {NAC.link})\" = {NAC.persist} ] && "
                             f"[ -x {NAC.persist}/dropbearmulti ] && echo ok", timeout=5.0)
        if "ok" not in r.stdout:
            self._complete_substep(step, "error")
            return _fail(journal, start, f"Dropbear isn't in {NAC.persist} (run Enable SSH access with "
                                         "'Keep after reboot')")
        self._complete_substep(step, "done")

        # Files from nac_files/, copied unchanged (and SHA-256 checked)
        copies: list[remote_files.CopyResult] = []

        def put(path: str, data: bytes, mode: str) -> None:
            res = remote_files.copy(self._runner, path, data, mode, uploader=self.uploader)
            journal.commands.append({"command": f"copy {path} ({res.route})", "exit_code": 0})
            copies.append(res)

        step = self._add_substep(journal, "boot_hook")
        try:
            r = self._runner.run(keep_old_runner_command(), timeout=10.0)
            if not r.success:
                raise remote_files.CopyError(r.stdout or "mkdir failed")
            put(NAC.runner, remote_files.read(NAC.runner), "755")
            put(NAC.staged_unit, remote_files.read(NAC.unit), "644")
        except remote_files.CopyError as e:
            self._complete_substep(step, "error")
            return _fail(journal, start, f"Boot hook: {e}")
        r = self._runner.run(install_unit_command(), timeout=60.0)
        journal.commands.append({"command": "install nac-custom.service", "exit_code": r.exit_code})
        changed = "HOOK_UNIT=changed" in r.stdout
        if "HOOK_UNIT=" not in r.stdout or (changed and root_rc(r.stdout) != 0):
            self._complete_substep(step, "error")
            return _fail(journal, start, f"Could not write the boot hook to the root filesystem: {r.stdout}")
        still_rw = ROOT_STILL_RW in r.stdout
        self._complete_substep(step, "done", unit="installed" if changed else "already installed",
                               root_still_rw=still_rw)

        step = self._add_substep(journal, "startup_script")
        try:
            put(NAC.dropin, remote_files.read(NAC.dropin), "755")
            put(NAC.conf, ssh_conf(port, iface), "644")
        except remote_files.CopyError as e:
            self._complete_substep(step, "error")
            return _fail(journal, start, str(e))
        self._complete_substep(step, "done", routes=sorted({c.route for c in copies}))

        # Run it now: the same script as at boot (dropbear is already running
        # from the previous step, so this opens the port and checks the rest)
        step = self._add_substep(journal, "run_now")
        r = self._runner.run(f"sh {shell_quote(NAC.dropin)}", timeout=30.0)
        journal.commands.append({"command": f"sh {NAC.dropin}", "exit_code": r.exit_code})
        if not r.success:
            self._complete_substep(step, "error")
            return _fail(journal, start, f"{NAC.dropin} failed: {r.stdout}")
        self._complete_substep(step, "done", output=r.stdout[-300:])

        journal.resources = {"port": port, "interface": iface, "dropin": NAC.dropin,
                             "persist": NAC.persist}
        journal.after_state = {
            "starts at boot": NAC.dropin,
            "files": NAC.persist,
            "open to": f"any address{f' on {iface}' if iface else ''}, port {port}",
            "boot hook": "installed" if changed else "already installed",
        }
        backups = [c.backup for c in copies if c.backup and not c.path.endswith((".new", "ssh.conf"))]
        if backups:
            journal.after_state["replaced (old copies kept)"] = ", ".join(backups)
        if still_rw:
            journal.after_state["note"] = "/ is still read-write until the next reboot"
        journal.undo_plan = "Remove permanent SSH (boot hook kept)"
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal

    def undo(self, journal: JournalEntry) -> JournalEntry:
        r = _run_all(self._runner, remove_ssh_commands())
        journal.status = ActionStatus.UNDONE if "REMOVED" in r.stdout else ActionStatus.UNDO_FAILED
        if journal.status == ActionStatus.UNDO_FAILED:
            journal.error = r.stdout
        return journal


@register
class RemovePermanentSsh(Action):
    id = "ssh_permanent_remove"
    name = "Remove permanent SSH"
    description = (f"Stop Dropbear, close the SSH port, delete {NAC.dropin} and {NAC.persist}; "
                   "optionally remove the boot hook from the root filesystem")
    category = "services"
    danger = DangerLevel.MEDIUM
    reversibility = Reversibility.IRREVERSIBLE
    prefer_uart = True
    params = [
        ActionParam("remove_hook", "Also remove the boot hook (nac-custom.service) from the root fs",
                    type="bool", required=False, default=False),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        cmds = [
            "kill dropbear (open SSH sessions stay until they end)",
            "iptables -D the INPUT/OUTPUT rules of the start-up script",
            f"rm {NAC.dropin}; rm -rf {NAC.persist}; rm {NAC.link} /tmp/scp (links)",
        ]
        if kwargs.get("remove_hook"):
            cmds.append(f"root fs rw: rm {NAC.unit} {NAC.wants}; rm -rf {NAC.custom} if no other "
                        "start-up scripts are left")
        return ActionPlan(
            nac_commands=cmds,
            warnings=["SSH stops now; Enable SSH access sets it up again"],
            description="Remove permanent SSH",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        step = self._add_substep(journal, "remove_ssh")
        r = _run_all(self._runner, remove_ssh_commands())
        journal.commands.append({"command": "remove permanent SSH", "exit_code": r.exit_code})
        if "REMOVED" not in r.stdout:
            self._complete_substep(step, "error")
            return _fail(journal, start, f"Removal failed: {r.stdout}")
        state = {line.split("=", 1)[0].lower(): line.split("=", 1)[1]
                 for line in r.stdout.splitlines() if line.startswith(("STOPPED=", "CLOSED="))}
        self._complete_substep(step, "done", **state)
        journal.after_state = {"server stopped": state.get("stopped", "wasn't running"),
                               "port closed": state.get("closed", "no start-up script found"),
                               "files": f"{NAC.persist} deleted"}

        if kwargs.get("remove_hook"):
            step = self._add_substep(journal, "remove_hook")
            r = self._runner.run(remove_hook_command(), timeout=60.0)
            journal.commands.append({"command": "remove boot hook", "exit_code": r.exit_code})
            if root_rc(r.stdout) != 0:
                self._complete_substep(step, "error")
                return _fail(journal, start, f"Could not remove the boot hook: {r.stdout}")
            left = "HOOK_SCRIPTS_LEFT" in r.stdout
            self._complete_substep(step, "done")
            journal.after_state["boot hook"] = "removed" + (
                f" ({NAC.start_d} still has other scripts, kept)" if left else "")
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal
