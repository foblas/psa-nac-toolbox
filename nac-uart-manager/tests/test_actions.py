"""Tests for the action registry and action framework."""

from __future__ import annotations

from nac_manager.actions.registry import list_actions, get_action, _REGISTRY
from nac_manager.shell.command_runner import CommandRunner
from nac_manager.transports.serial_uart import MockTransport

# Import to register actions
import nac_manager.actions.device_info  # noqa
import nac_manager.actions.firewall  # noqa
import nac_manager.actions.services  # noqa
import nac_manager.actions.transfers  # noqa
import nac_manager.actions.files  # noqa


class TestActionRegistry:
    def test_actions_registered(self):
        actions = list_actions()
        ids = [a["id"] for a in actions]
        assert "diagnostics" in ids
        assert "fw_list" in ids
        assert "fw_add_port" in ids
        assert "fw_remove_port" in ids
        assert "svc_nc_shell" in ids
        assert "svc_dropbear" in ids
        assert "transfer_file" in ids
        assert "file_ls" in ids
        assert "file_mkdir" in ids

    def test_get_action(self):
        transport = MockTransport()
        transport.open()
        runner = CommandRunner(transport)
        action = get_action("diagnostics", runner)
        assert action.name == "Run diagnostics"

    def test_get_unknown_action(self):
        transport = MockTransport()
        transport.open()
        runner = CommandRunner(transport)
        try:
            get_action("nonexistent", runner)
            assert False, "Should raise"
        except KeyError:
            pass

    def test_action_plan(self):
        transport = MockTransport()
        transport.open()
        runner = CommandRunner(transport)
        action = get_action("fw_add_port", runner)
        plan = action.plan(port=9001, source_ip="192.168.100.3", interface="unifi0")
        assert len(plan.nac_commands) == 2
        assert "9001" in plan.nac_commands[0]
        assert "192.168.100.3" in plan.nac_commands[0]
        assert len(plan.undo_commands) == 2

    def test_action_check_invalid_port(self):
        transport = MockTransport()
        transport.open()
        runner = CommandRunner(transport)
        action = get_action("fw_add_port", runner)
        issues = action.check(port=99999, source_ip="192.168.100.3")
        assert len(issues) > 0

    def test_action_check_invalid_ip(self):
        transport = MockTransport()
        transport.open()
        runner = CommandRunner(transport)
        action = get_action("fw_add_port", runner)
        issues = action.check(port=9001, source_ip="not_an_ip")
        assert len(issues) > 0

    def test_categories(self):
        from nac_manager.actions.registry import get_categories
        cats = get_categories()
        assert "diagnostics" in cats
        assert "firewall" in cats
        assert "services" in cats
        assert "transfer" in cats
        assert "files" in cats
