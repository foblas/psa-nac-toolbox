"""Firewall management actions with exact undo support."""

from __future__ import annotations

import time
from typing import Any

from nac_manager.actions.base import Action, ActionParam, ActionPlan
from nac_manager.actions.registry import register
from nac_manager.models import (
    ActionStatus,
    DangerLevel,
    JournalEntry,
    Reversibility,
)
from nac_manager.shell.quoting import validate_ip, validate_port


@register
class ListFirewallRules(Action):
    id = "fw_list"
    name = "List firewall rules"
    description = "Show current iptables INPUT/OUTPUT chains and policies"
    category = "firewall"
    danger = DangerLevel.SAFE
    reversibility = Reversibility.IRREVERSIBLE
    params = []

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        return ActionPlan(
            nac_commands=[
                "iptables -L INPUT -n -v --line-numbers",
                "iptables -L OUTPUT -n -v --line-numbers",
            ],
            description="List current firewall rules",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        journal.status = ActionStatus.RUNNING
        start = time.time()
        results = {}
        for chain in ("INPUT", "OUTPUT"):
            r = self._runner.run(f"iptables -L {chain} -n -v --line-numbers", timeout=5.0)
            results[chain] = r.stdout
            journal.commands.append({"command": r.command, "exit_code": r.exit_code})
        r = self._runner.run("iptables -S", timeout=5.0)
        results["save"] = r.stdout
        journal.commands.append({"command": r.command, "exit_code": r.exit_code})
        journal.after_state = results
        journal.duration = time.time() - start
        journal.status = ActionStatus.VERIFIED
        return journal


@register
class AddPortRule(Action):
    id = "fw_add_port"
    name = "Add firewall port rule"
    description = "Add INPUT+OUTPUT rules for a specific TCP port (inserted at position 1)"
    category = "firewall"
    danger = DangerLevel.MEDIUM
    reversibility = Reversibility.FULLY
    params = [
        ActionParam("port", "TCP port number", type="int"),
        ActionParam("source_ip", "Source IP (PC) to allow"),
        ActionParam("interface", "NAC network interface", required=False, default="unifi0"),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        issues = []
        try:
            validate_port(int(kwargs.get("port", 0)))
        except (ValueError, TypeError):
            issues.append(f"Invalid port: {kwargs.get('port')}")
        try:
            validate_ip(kwargs.get("source_ip", ""))
        except ValueError:
            issues.append(f"Invalid IP: {kwargs.get('source_ip')}")
        return issues

    def plan(self, **kwargs: Any) -> ActionPlan:
        port = int(kwargs["port"])
        src = kwargs["source_ip"]
        iface = kwargs.get("interface", "unifi0")
        input_rule = f"-i {iface} -s {src} -p tcp --dport {port} -j ACCEPT"
        output_rule = f"-o {iface} -d {src} -p tcp --sport {port} -j ACCEPT"
        return ActionPlan(
            nac_commands=[
                f"iptables -I INPUT 1 {input_rule}",
                f"iptables -I OUTPUT 1 {output_rule}",
            ],
            undo_commands=[
                f"iptables -D INPUT {input_rule}",
                f"iptables -D OUTPUT {output_rule}",
            ],
            description=f"Allow TCP port {port} from {src} on {iface}",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        port = validate_port(int(kwargs["port"]))
        src = validate_ip(kwargs["source_ip"])
        iface = kwargs.get("interface", "unifi0")
        input_spec = f"-i {iface} -s {src} -p tcp --dport {port} -j ACCEPT"
        output_spec = f"-o {iface} -d {src} -p tcp --sport {port} -j ACCEPT"

        journal.status = ActionStatus.RUNNING
        start = time.time()

        # Check for duplicates first
        step = self._add_substep(journal, "check_duplicates")
        r = self._runner.run("iptables -S INPUT", timeout=5.0)
        if input_spec.replace("-i ", "-A INPUT -i ") in r.stdout or f"-A INPUT {input_spec}" in r.stdout:
            self._complete_substep(step, "warning", note="Rule may already exist")
            journal.status = ActionStatus.FAILED
            journal.error = "Duplicate rule detected — not adding"
            journal.duration = time.time() - start
            return journal
        self._complete_substep(step, "done")

        # Add INPUT rule
        step = self._add_substep(journal, "add_input_rule")
        r = self._runner.run(f"iptables -I INPUT 1 {input_spec}", timeout=5.0)
        journal.commands.append({"command": r.command, "exit_code": r.exit_code})
        if not r.success:
            self._complete_substep(step, "error")
            journal.status = ActionStatus.FAILED
            journal.error = f"Failed to add INPUT rule: {r.stdout}"
            journal.duration = time.time() - start
            return journal
        self._complete_substep(step, "done")

        # Add OUTPUT rule
        step = self._add_substep(journal, "add_output_rule")
        r = self._runner.run(f"iptables -I OUTPUT 1 {output_spec}", timeout=5.0)
        journal.commands.append({"command": r.command, "exit_code": r.exit_code})
        if not r.success:
            self._complete_substep(step, "error")
            # Rollback INPUT rule
            self._runner.run(f"iptables -D INPUT {input_spec}", timeout=5.0)
            journal.status = ActionStatus.FAILED
            journal.error = f"Failed to add OUTPUT rule (INPUT rolled back): {r.stdout}"
            journal.duration = time.time() - start
            return journal
        self._complete_substep(step, "done")

        journal.resources = {
            "input_spec": input_spec,
            "output_spec": output_spec,
            "port": port,
            "source_ip": src,
            "interface": iface,
        }
        journal.undo_plan = f"iptables -D INPUT {input_spec} && iptables -D OUTPUT {output_spec}"
        journal.reversibility = Reversibility.FULLY
        journal.duration = time.time() - start
        journal.status = ActionStatus.VERIFIED
        return journal

    def verify(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        input_spec = journal.resources.get("input_spec", "")
        r = self._runner.run("iptables -S INPUT", timeout=5.0)
        if input_spec and input_spec not in r.stdout:
            journal.status = ActionStatus.FAILED
            journal.error = "Verification failed: INPUT rule not found after add"
        return journal

    def undo(self, journal: JournalEntry) -> JournalEntry:
        input_spec = journal.resources.get("input_spec", "")
        output_spec = journal.resources.get("output_spec", "")
        if not input_spec or not output_spec:
            journal.status = ActionStatus.UNDO_FAILED
            journal.error = "Missing rule specifications for undo"
            return journal

        # Verify rules still exist before removing
        r = self._runner.run("iptables -S INPUT", timeout=5.0)
        if input_spec not in r.stdout and f"-A INPUT {input_spec}" not in r.stdout:
            journal.status = ActionStatus.UNDO_FAILED
            journal.error = "INPUT rule no longer present — cannot undo"
            return journal

        r1 = self._runner.run(f"iptables -D INPUT {input_spec}", timeout=5.0)
        r2 = self._runner.run(f"iptables -D OUTPUT {output_spec}", timeout=5.0)
        if r1.success and r2.success:
            journal.status = ActionStatus.UNDONE
        elif r1.success:
            journal.status = ActionStatus.UNDO_FAILED
            journal.error = "INPUT rule removed but OUTPUT failed"
        else:
            journal.status = ActionStatus.UNDO_FAILED
            journal.error = f"Failed to remove rules: {r1.stdout} / {r2.stdout}"
        return journal


@register
class RemovePortRule(Action):
    id = "fw_remove_port"
    name = "Remove firewall port rule"
    description = "Remove specific INPUT+OUTPUT rules for a TCP port"
    category = "firewall"
    danger = DangerLevel.MEDIUM
    reversibility = Reversibility.FULLY
    params = [
        ActionParam("port", "TCP port number", type="int"),
        ActionParam("source_ip", "Source IP to remove"),
        ActionParam("interface", "NAC network interface", required=False, default="unifi0"),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        issues = []
        try:
            validate_port(int(kwargs.get("port", 0)))
        except (ValueError, TypeError):
            issues.append(f"Invalid port: {kwargs.get('port')}")
        return issues

    def plan(self, **kwargs: Any) -> ActionPlan:
        port = int(kwargs["port"])
        src = kwargs["source_ip"]
        iface = kwargs.get("interface", "unifi0")
        input_spec = f"-i {iface} -s {src} -p tcp --dport {port} -j ACCEPT"
        output_spec = f"-o {iface} -d {src} -p tcp --sport {port} -j ACCEPT"
        return ActionPlan(
            nac_commands=[
                f"iptables -D INPUT {input_spec}",
                f"iptables -D OUTPUT {output_spec}",
            ],
            undo_commands=[
                f"iptables -I INPUT 1 {input_spec}",
                f"iptables -I OUTPUT 1 {output_spec}",
            ],
            description=f"Remove TCP port {port} rule for {src}",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        port = validate_port(int(kwargs["port"]))
        src = validate_ip(kwargs["source_ip"])
        iface = kwargs.get("interface", "unifi0")
        input_spec = f"-i {iface} -s {src} -p tcp --dport {port} -j ACCEPT"
        output_spec = f"-o {iface} -d {src} -p tcp --sport {port} -j ACCEPT"

        journal.status = ActionStatus.RUNNING
        start = time.time()
        r1 = self._runner.run(f"iptables -D INPUT {input_spec}", timeout=5.0)
        r2 = self._runner.run(f"iptables -D OUTPUT {output_spec}", timeout=5.0)
        journal.commands.append({"command": r1.command, "exit_code": r1.exit_code})
        journal.commands.append({"command": r2.command, "exit_code": r2.exit_code})

        journal.resources = {
            "input_spec": input_spec,
            "output_spec": output_spec,
            "port": port,
            "source_ip": src,
            "interface": iface,
        }
        journal.undo_plan = f"iptables -I INPUT 1 {input_spec} && iptables -I OUTPUT 1 {output_spec}"
        journal.reversibility = Reversibility.FULLY
        journal.duration = time.time() - start
        journal.status = ActionStatus.VERIFIED if (r1.success and r2.success) else ActionStatus.PARTIALLY_APPLIED
        return journal

    def undo(self, journal: JournalEntry) -> JournalEntry:
        input_spec = journal.resources.get("input_spec", "")
        output_spec = journal.resources.get("output_spec", "")
        if not input_spec:
            journal.status = ActionStatus.UNDO_FAILED
            return journal
        r1 = self._runner.run(f"iptables -I INPUT 1 {input_spec}", timeout=5.0)
        r2 = self._runner.run(f"iptables -I OUTPUT 1 {output_spec}", timeout=5.0)
        journal.status = ActionStatus.UNDONE if (r1.success and r2.success) else ActionStatus.UNDO_FAILED
        return journal


@register
class SaveFirewallSnapshot(Action):
    id = "fw_snapshot"
    name = "Save firewall snapshot"
    description = "Capture full iptables ruleset to host journal for later restoration"
    category = "firewall"
    danger = DangerLevel.SAFE
    reversibility = Reversibility.IRREVERSIBLE
    params = []

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        return ActionPlan(
            nac_commands=["iptables-save 2>/dev/null || iptables -S"],
            description="Capture iptables ruleset snapshot to local journal",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        journal.status = ActionStatus.RUNNING
        start = time.time()
        r = self._runner.run("iptables-save 2>/dev/null", timeout=5.0)
        if not r.success or not r.stdout.strip():
            r = self._runner.run("iptables -S", timeout=5.0)
        journal.commands.append({"command": r.command, "exit_code": r.exit_code})
        journal.after_state = {"snapshot": r.stdout, "method": "iptables-save" if "iptables-save" in r.command else "iptables -S"}
        journal.duration = time.time() - start
        journal.status = ActionStatus.VERIFIED if r.success else ActionStatus.FAILED
        return journal
