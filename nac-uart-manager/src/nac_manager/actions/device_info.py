"""Diagnostic / read-only device inspection actions."""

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


@register
class RunDiagnostics(Action):
    id = "diagnostics"
    name = "Run diagnostics"
    description = "Collect comprehensive device information (read-only)"
    category = "diagnostics"
    danger = DangerLevel.SAFE
    reversibility = Reversibility.IRREVERSIBLE  # nothing to undo
    params = []

    _COMMANDS = [
        ("uname", "uname -a"),
        ("cpu", "cat /proc/cpuinfo 2>/dev/null | head -20"),
        ("identity", "id"),
        ("ip_addr", "ip addr 2>/dev/null || ifconfig -a"),
        ("netstat", "netstat -lnt 2>/dev/null || busybox netstat -lnt 2>/dev/null"),
        ("busybox", "busybox --help 2>&1 | head -1"),
        ("applets", "busybox --list 2>/dev/null"),
        ("df", "df -h /tmp"),
        ("mounts", "mount"),
        ("iptables_input", "iptables -L INPUT -n -v 2>/dev/null"),
        ("iptables_output", "iptables -L OUTPUT -n -v 2>/dev/null"),
        ("iptables_save", "iptables -S 2>/dev/null"),
        ("ps", "ps 2>/dev/null || busybox ps"),
        ("pty", "ls -la /dev/ptmx /dev/pts/ 2>/dev/null"),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        return ActionPlan(
            nac_commands=[cmd for _, cmd in self._COMMANDS],
            description="Run read-only diagnostic commands and capture output",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        journal.status = ActionStatus.RUNNING
        results: dict[str, Any] = {}
        start = time.time()
        for label, cmd in self._COMMANDS:
            step = self._add_substep(journal, label)
            r = self._runner.run(cmd, timeout=10.0)
            results[label] = {
                "command": cmd,
                "exit_code": r.exit_code,
                "output": r.stdout,
            }
            journal.commands.append({"command": cmd, "exit_code": r.exit_code})
            self._complete_substep(step, "done" if r.success else "error")

        journal.after_state = results
        journal.duration = time.time() - start
        journal.status = ActionStatus.VERIFIED
        return journal


@register
class RunSingleCommand(Action):
    id = "run_command"
    name = "Run custom command"
    description = "Execute an arbitrary shell command (read-only recommended)"
    category = "diagnostics"
    danger = DangerLevel.LOW
    reversibility = Reversibility.UNKNOWN
    params = [
        ActionParam("command", "Shell command to execute"),
        ActionParam("timeout", "Timeout in seconds", type="float", required=False, default=10.0),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        cmd = kwargs.get("command", "")
        if not cmd:
            return ["No command specified"]
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        cmd = kwargs["command"]
        return ActionPlan(
            nac_commands=[cmd],
            description=f"Execute: {cmd}",
            warnings=["Custom command — review before running"],
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        cmd = kwargs["command"]
        timeout = float(kwargs.get("timeout", 10.0))
        journal.status = ActionStatus.RUNNING
        start = time.time()
        r = self._runner.run(cmd, timeout=timeout)
        journal.commands.append({"command": cmd, "exit_code": r.exit_code})
        journal.after_state = {"output": r.stdout, "exit_code": r.exit_code}
        journal.duration = time.time() - start
        journal.status = ActionStatus.VERIFIED if r.success else ActionStatus.FAILED
        if not r.success:
            journal.error = r.stdout
        return journal


@register
class CheckReachability(Action):
    id = "check_reachability"
    name = "Check network reachability"
    description = "Ping a host from the NAC to verify network connectivity"
    category = "diagnostics"
    danger = DangerLevel.SAFE
    reversibility = Reversibility.IRREVERSIBLE
    params = [
        ActionParam("host", "IP address to ping"),
        ActionParam("count", "Number of pings", type="int", required=False, default=3),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        host = kwargs.get("host", "")
        if not host:
            return ["No host specified"]
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        host = kwargs["host"]
        count = int(kwargs.get("count", 3))
        return ActionPlan(
            nac_commands=[f"ping -c {count} {host}"],
            description=f"Ping {host} ({count} packets)",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        from nac_manager.shell.quoting import validate_ip
        host = validate_ip(kwargs["host"])
        count = int(kwargs.get("count", 3))
        journal.status = ActionStatus.RUNNING
        start = time.time()
        r = self._runner.run(f"ping -c {count} {host}", timeout=count * 3 + 5)
        journal.commands.append({"command": r.command, "exit_code": r.exit_code})
        journal.after_state = {"output": r.stdout, "reachable": r.success}
        journal.duration = time.time() - start
        journal.status = ActionStatus.VERIFIED if r.success else ActionStatus.FAILED
        if not r.success:
            journal.error = f"Host {host} unreachable"
        return journal
