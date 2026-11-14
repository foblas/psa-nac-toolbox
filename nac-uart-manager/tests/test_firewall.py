"""Tests for firewall actions."""

from __future__ import annotations

import re
import threading
import time

from nac_manager.actions.registry import get_action
from nac_manager.models import ActionStatus, JournalEntry
from nac_manager.shell.command_runner import CommandRunner
from nac_manager.transports.serial_uart import MockTransport


def _make_responder(transport: MockTransport, responses: dict[str, tuple[str, int]]):
    """Create a responder thread that matches commands and returns canned output.

    responses: mapping of substring to (output, exit_code)
    """
    def respond():
        while transport.is_open():
            time.sleep(0.02)
            if not transport.written:
                continue
            written = b"".join(transport.written).decode(errors="replace")
            transport.written.clear()

            start_m = re.search(r"__NACSTART_%s__\\n' ([a-f0-9]+)", written)
            end_m = re.search(r"__NACEND_%s___%d\\n' ([a-f0-9]+)", written)
            if start_m and end_m:
                nonce_s = start_m.group(1)
                nonce_e = end_m.group(1)

                output = "OK"
                exit_code = 0
                for substr, (out, ec) in responses.items():
                    if substr in written:
                        output = out
                        exit_code = ec
                        break

                response = (
                    f"__NACSTART_{nonce_s}__\n"
                    f"{output}\n"
                    f"__NACEND_{nonce_e}___{exit_code}\n"
                )
                transport.inject(response.encode())
    return respond


class TestFirewallActions:
    def test_add_port_rule_plan(self):
        transport = MockTransport()
        transport.open()
        runner = CommandRunner(transport)
        action = get_action("fw_add_port", runner)
        plan = action.plan(port=9001, source_ip="192.168.100.3", interface="unifi0")
        assert "iptables -I INPUT 1" in plan.nac_commands[0]
        assert "--dport 9001" in plan.nac_commands[0]
        assert "iptables -I OUTPUT 1" in plan.nac_commands[1]
        assert "--sport 9001" in plan.nac_commands[1]

    def test_remove_port_rule_plan(self):
        transport = MockTransport()
        transport.open()
        runner = CommandRunner(transport)
        action = get_action("fw_remove_port", runner)
        plan = action.plan(port=2222, source_ip="10.0.0.1", interface="eth0")
        assert "iptables -D INPUT" in plan.nac_commands[0]
        assert "iptables -D OUTPUT" in plan.nac_commands[1]
        # Undo should re-add
        assert "iptables -I INPUT 1" in plan.undo_commands[0]

    def test_snapshot_plan(self):
        transport = MockTransport()
        transport.open()
        runner = CommandRunner(transport)
        action = get_action("fw_snapshot", runner)
        plan = action.plan()
        assert any("iptables" in c for c in plan.nac_commands)


class TestFirewallValidation:
    def test_rejects_invalid_port(self):
        transport = MockTransport()
        transport.open()
        runner = CommandRunner(transport)
        action = get_action("fw_add_port", runner)
        issues = action.check(port=0, source_ip="192.168.1.1")
        assert any("port" in i.lower() for i in issues)

    def test_rejects_invalid_ip(self):
        transport = MockTransport()
        transport.open()
        runner = CommandRunner(transport)
        action = get_action("fw_add_port", runner)
        issues = action.check(port=9001, source_ip="999.999.999.999")
        assert any("ip" in i.lower() for i in issues)

    def test_accepts_valid_params(self):
        transport = MockTransport()
        transport.open()
        runner = CommandRunner(transport)
        action = get_action("fw_add_port", runner)
        issues = action.check(port=9001, source_ip="192.168.100.3")
        assert len(issues) == 0
