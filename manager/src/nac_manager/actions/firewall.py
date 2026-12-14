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
from nac_manager.shell.command_runner import CommandRunner
from nac_manager.shell.quoting import validate_ip, validate_port


# --- Port rule helpers -------------------------------------------------------
# A "port rule" is the INPUT+OUTPUT pair that lets one PC talk to one TCP
# port on the NAC. iptables prints rules in canonical form
# (`-A INPUT -s 1.2.3.4/32 -i unifi0 -p tcp -m tcp --dport 22 -j ACCEPT`),
# so rules are compared by their fields, never by the text we inserted.

def port_rule_specs(iface: str, ip: str, port: int) -> dict[str, str]:
    """iptables rule specs (without -I/-D/chain) keyed by chain."""
    return {
        "INPUT": f"-i {iface} -s {ip} -p tcp --dport {port} -j ACCEPT",
        "OUTPUT": f"-o {iface} -d {ip} -p tcp --sport {port} -j ACCEPT",
    }


def _rule_fields(line: str) -> dict[str, str]:
    tokens = line.split()
    fields: dict[str, str] = {}
    for i, tok in enumerate(tokens[:-1]):
        if tok.startswith("-") and not tokens[i + 1].startswith("-"):
            fields.setdefault(tok, tokens[i + 1])
    return fields


def port_rule_matches(line: str, chain: str, iface: str, ip: str, port: int) -> bool:
    f = _rule_fields(line)
    inbound = chain == "INPUT"
    want = {
        "-A": chain,
        "-i" if inbound else "-o": iface,
        "-p": "tcp",
        "--dport" if inbound else "--sport": str(port),
        "-j": "ACCEPT",
    }
    addr = f.get("-s" if inbound else "-d", "")
    return all(f.get(k) == v for k, v in want.items()) and addr in (ip, f"{ip}/32")


def present_port_rules(runner: CommandRunner, iface: str, ip: str, port: int) -> set[str]:
    """Chains ("INPUT"/"OUTPUT") that already contain the port rule."""
    present = set()
    for chain in ("INPUT", "OUTPUT"):
        r = runner.run(f"iptables -S {chain}", timeout=5.0)
        if any(port_rule_matches(line, chain, iface, ip, port) for line in r.stdout.splitlines()):
            present.add(chain)
    return present


class TemporaryPortRule:
    """Open a port rule for the duration of a `with` block.

    Only chains that don't already allow the port are touched, and exactly
    those are removed again on exit, so a rule the user added beforehand is
    never deleted and a half-added pair is never left behind.
    """

    def __init__(self, runner: CommandRunner, iface: str, ip: str, port: int) -> None:
        self._runner = runner
        self._specs = port_rule_specs(iface, ip, port)
        self._args = (iface, ip, port)
        self.added: list[str] = []
        self.preexisting: set[str] = set()

    def __enter__(self) -> "TemporaryPortRule":
        self.preexisting = present_port_rules(self._runner, *self._args)
        for chain, spec in self._specs.items():
            if chain in self.preexisting:
                continue
            r = self._runner.run(f"iptables -I {chain} 1 {spec}", timeout=5.0)
            if not r.success:
                self.__exit__(None, None, None)
                raise RuntimeError(f"Could not open temporary {chain} rule: {r.stdout}")
            self.added.append(chain)
        return self

    def __exit__(self, *exc: Any) -> None:
        for chain in reversed(self.added):
            self._runner.run(f"iptables -D {chain} {self._specs[chain]}", timeout=5.0)
        self.added.clear()

    @staticmethod
    def plan_commands(iface: str, ip: str, port: int) -> tuple[list[str], list[str]]:
        """(open, close) commands for showing in a plan."""
        specs = port_rule_specs(iface, ip, port)
        opened = [f"iptables -I {c} 1 {s}   (during copy only)" for c, s in specs.items()]
        closed = [f"iptables -D {c} {s}   (closed after copy)" for c, s in specs.items()]
        return opened, closed


@register
class ListFirewallRules(Action):
    id = "fw_list"
    name = "List firewall rules"
    description = "Show current iptables INPUT/OUTPUT chains and policies"
    category = "firewall"
    danger = DangerLevel.SAFE
    reversibility = Reversibility.READ_ONLY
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
    prefer_uart = True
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
        specs = port_rule_specs(iface, src, port)

        journal.status = ActionStatus.RUNNING
        start = time.time()

        # Only add what is missing; an already-allowed port is not an error,
        # and a pre-existing rule is never recorded as ours (so undo won't
        # remove it).
        step = self._add_substep(journal, "check_existing")
        present = present_port_rules(self._runner, iface, src, port)
        self._complete_substep(step, "done", already_present=sorted(present))

        added: list[str] = []
        for chain, spec in specs.items():
            if chain in present:
                continue
            step = self._add_substep(journal, f"add_{chain.lower()}_rule")
            r = self._runner.run(f"iptables -I {chain} 1 {spec}", timeout=5.0)
            journal.commands.append({"command": r.command, "exit_code": r.exit_code})
            if not r.success:
                self._complete_substep(step, "error")
                for c in added:  # roll back the half-added pair
                    self._runner.run(f"iptables -D {c} {specs[c]}", timeout=5.0)
                journal.status = ActionStatus.FAILED
                journal.error = f"Failed to add {chain} rule: {r.stdout}" + (" (rolled back)" if added else "")
                journal.duration = time.time() - start
                return journal
            self._complete_substep(step, "done")
            added.append(chain)

        journal.resources = {
            "added_chains": added,
            "specs": specs,
            "port": port,
            "source_ip": src,
            "interface": iface,
        }
        if added:
            journal.undo_plan = " && ".join(f"iptables -D {c} {specs[c]}" for c in added)
            journal.reversibility = Reversibility.FULLY
        else:
            journal.after_state = {"note": "Port was already allowed; nothing added"}
            journal.reversibility = Reversibility.READ_ONLY
        journal.duration = time.time() - start
        journal.status = ActionStatus.VERIFIED
        return journal

    def verify(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        res = journal.resources
        present = present_port_rules(self._runner, res["interface"], res["source_ip"], res["port"])
        missing = {"INPUT", "OUTPUT"} - present
        if missing:
            journal.status = ActionStatus.FAILED
            journal.error = f"Verification failed: {', '.join(sorted(missing))} rule not found after add"
        return journal

    def undo(self, journal: JournalEntry) -> JournalEntry:
        res = journal.resources
        added = res.get("added_chains")
        if added is None:  # entry written by an older version
            journal.status = ActionStatus.UNDO_FAILED
            journal.error = "Entry predates exact undo support; remove the rule from the Firewall tab"
            return journal
        if not added:
            journal.status = ActionStatus.UNDONE  # nothing was added
            return journal
        present = present_port_rules(self._runner, res["interface"], res["source_ip"], res["port"])
        errors = []
        for chain in added:
            if chain not in present:
                continue  # already gone
            r = self._runner.run(f"iptables -D {chain} {res['specs'][chain]}", timeout=5.0)
            if not r.success:
                errors.append(f"{chain}: {r.stdout}")
        journal.status = ActionStatus.UNDO_FAILED if errors else ActionStatus.UNDONE
        journal.error = "; ".join(errors)
        return journal


@register
class RemovePortRule(Action):
    id = "fw_remove_port"
    prefer_uart = True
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
        specs = port_rule_specs(iface, src, port)

        journal.status = ActionStatus.RUNNING
        start = time.time()
        present = present_port_rules(self._runner, iface, src, port)
        removed: list[str] = []
        errors: list[str] = []
        for chain in ("INPUT", "OUTPUT"):
            if chain not in present:
                continue
            r = self._runner.run(f"iptables -D {chain} {specs[chain]}", timeout=5.0)
            journal.commands.append({"command": r.command, "exit_code": r.exit_code})
            if r.success:
                removed.append(chain)
            else:
                errors.append(f"{chain}: {r.stdout}")

        journal.resources = {
            "removed_chains": removed,
            "specs": specs,
            "port": port,
            "source_ip": src,
            "interface": iface,
        }
        journal.undo_plan = " && ".join(f"iptables -I {c} 1 {specs[c]}" for c in removed)
        journal.reversibility = Reversibility.FULLY if removed else Reversibility.READ_ONLY
        journal.duration = time.time() - start
        if errors:
            journal.status = ActionStatus.PARTIALLY_APPLIED
            journal.error = "; ".join(errors)
        else:
            journal.status = ActionStatus.VERIFIED
            if not present:
                journal.after_state = {"note": "No matching rule was present; nothing removed"}
        return journal

    def undo(self, journal: JournalEntry) -> JournalEntry:
        res = journal.resources
        removed = res.get("removed_chains")
        if removed is None:
            journal.status = ActionStatus.UNDO_FAILED
            journal.error = "Entry predates exact undo support; re-add the rule from the Firewall tab"
            return journal
        errors = []
        for chain in removed:
            r = self._runner.run(f"iptables -I {chain} 1 {res['specs'][chain]}", timeout=5.0)
            if not r.success:
                errors.append(f"{chain}: {r.stdout}")
        journal.status = ActionStatus.UNDO_FAILED if errors else ActionStatus.UNDONE
        journal.error = "; ".join(errors)
        return journal


@register
class SaveFirewallSnapshot(Action):
    id = "fw_snapshot"
    name = "Save firewall snapshot"
    description = "Capture full iptables ruleset to host journal for later restoration"
    category = "firewall"
    danger = DangerLevel.SAFE
    reversibility = Reversibility.READ_ONLY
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
