"""Core application controller — business logic independent of TUI."""

from __future__ import annotations

import json
import logging
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from nac_manager.actions.base import Action, ActionPlan
from nac_manager.actions.registry import get_action, get_action_class, list_actions
from nac_manager.config import AppConfig
from nac_manager.journal.storage import JournalStorage
from nac_manager.models import (
    ActionStatus,
    DeviceInfo,
    JournalEntry,
    ManagedFirewallRule,
    ManagedProcess,
)
from nac_manager.shell.command_runner import CommandRunner
from nac_manager.shell.discovery import DeviceDiscovery
from nac_manager.shell.hybrid_runner import SSH, HybridRunner
from nac_manager.transports.base import Transport
from nac_manager.transports.serial_uart import SerialTransport

# Import action modules so they register themselves
import nac_manager.actions.device_info  # noqa: F401
import nac_manager.actions.firewall  # noqa: F401
import nac_manager.actions.services  # noqa: F401
import nac_manager.actions.transfers  # noqa: F401
import nac_manager.actions.files  # noqa: F401
import nac_manager.actions.screenshot  # noqa: F401
import nac_manager.actions.backup  # noqa: F401
import nac_manager.actions.ssh_permanent  # noqa: F401

log = logging.getLogger(__name__)


def _journalable(value: Any) -> bool:
    try:
        json.dumps(value)
        return True
    except (TypeError, ValueError):
        return False


class NACManager:
    """Central controller for all NAC management operations."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._transport: Transport | None = None
        self._runner: HybridRunner | None = None
        self._journal = JournalStorage(config.journal.path)
        self._device_info: DeviceInfo | None = None
        self._session_id = uuid.uuid4().hex[:8]
        self._managed_processes: list[ManagedProcess] = []
        self._managed_rules: list[ManagedFirewallRule] = []
        self._on_log: Callable[[str, str], None] | None = None
        self._on_channel: Callable[[str], None] | None = None

    @property
    def connected(self) -> bool:
        return self._transport is not None and self._transport.is_open()

    @property
    def runner(self) -> HybridRunner | None:
        """Runs commands over SSH when Dropbear answers, else over the UART."""
        return self._runner

    @property
    def channel(self) -> str:
        """Where commands go: "ssh", "uart", or "" when not connected."""
        return self._runner.channel if self._runner else ""

    def channel_description(self) -> str:
        return self._runner.describe() if self._runner else "not connected"

    @property
    def device_info(self) -> DeviceInfo | None:
        return self._device_info

    @property
    def journal(self) -> JournalStorage:
        return self._journal

    @property
    def session_id(self) -> str:
        return self._session_id

    def set_log_callback(self, cb: Callable[[str, str], None]) -> None:
        self._on_log = cb

    def set_channel_callback(self, cb: Callable[[str], None]) -> None:
        """*cb(description)* is called when commands switch between SSH and UART."""
        self._on_channel = cb

    def _channel_changed(self, channel: str, reason: str) -> None:
        if channel == SSH:
            self._log(f"Commands now go over SSH ({reason})")
        else:
            self._log(f"Commands go over the UART (SSH: {reason or 'not available'})",
                      "warning" if reason else "info")
        if self._on_channel:
            self._on_channel(self.channel_description())

    def _runner_for(self, action_cls: type[Action]) -> Any:
        """Actions that change SSH's own path run on the console when there is one."""
        if self._runner and action_cls.prefer_uart and self._runner.uart:
            return self._runner.uart
        return self._runner

    def setup_ssh(self) -> bool:
        """Point the runner at the NAC's SSH server and try it. True if in use."""
        if not self._runner:
            return False
        net = self.config.network
        host = ""
        if net.use_ssh:
            from nac_manager.tasks import nac_address
            host = net.nac_ip or nac_address(self._device_info)[1]
        self._runner.configure_ssh(host, int(net.ssh_port))
        return bool(host) and self._runner.probe()

    def _log(self, msg: str, level: str = "info") -> None:
        log.log(getattr(logging, level.upper(), logging.INFO), msg)
        if self._on_log:
            self._on_log(msg, level)

    def open_journal(self) -> None:
        self._journal.open()

    def close_journal(self) -> None:
        self._journal.close()

    def connect(self, port: str | None = None, transport: Transport | None = None) -> bool:
        """Connect to the NAC UART console."""
        if transport:
            self._transport = transport
        else:
            if port:
                self.config.serial.port = port
            if not self.config.serial.port:
                self._log("No serial port configured", "error")
                return False
            self._transport = SerialTransport(self.config.serial)

        try:
            self._transport.open()
            self._runner = HybridRunner(CommandRunner(self._transport), on_change=self._channel_changed)
            self._log(f"Serial port opened: {self.config.serial.port}")

            # Sync prompt
            if self._runner.sync_prompt(timeout=5.0):
                self._log("Shell synchronized")
                return True
            else:
                self._log("Shell sync failed — try pressing Enter", "warning")
                return True  # Still connected, just not synced
        except Exception as e:
            self._log(f"Connection failed: {e}", "error")
            self._transport = None
            self._runner = None
            return False

    def disconnect(self) -> None:
        if self._runner:
            self._runner.close()
        if self._transport:
            self._transport.close()
            self._transport = None
            self._runner = None
            self._log("Disconnected")

    def discover_device(self) -> DeviceInfo | None:
        if not self._runner:
            self._log("Not connected", "error")
            return None
        self._log("Discovering device...")
        discovery = DeviceDiscovery(self._runner)
        self._device_info = discovery.discover(timeout=self.config.timeouts.discovery)
        self._log(f"Device: {self._device_info.hostname} ({self._device_info.kernel[:60]}...)")
        if self._runner.channel != SSH:
            self.setup_ssh()
        return self._device_info

    def list_available_actions(self) -> list[dict[str, str]]:
        return list_actions()

    def plan_action(self, action_id: str, **kwargs: Any) -> ActionPlan | None:
        if not self._runner:
            return None
        action = get_action(action_id, self._runner_for(get_action_class(action_id)))
        issues = action.check(**kwargs)
        if issues:
            self._log(f"Precondition issues: {', '.join(issues)}", "warning")
        return action.plan(**kwargs)

    def run_action(self, action_id: str, **kwargs: Any) -> JournalEntry:
        if not self._runner and get_action_class(action_id).needs_console:
            raise RuntimeError("Not connected")

        action = get_action(action_id, self._runner_for(get_action_class(action_id)))
        action.uploader = self._runner
        entry = JournalEntry(
            action_name=action_id,
            # callbacks (e.g. progress_cb) and events are passed to the action, not journaled
            parameters={k: v for k, v in kwargs.items() if _journalable(v)},
            device_fingerprint=self._device_info.hostname if self._device_info else "",
            session_id=self._session_id,
            reversibility=action.reversibility,
        )

        # Check preconditions
        issues = action.check(**kwargs)
        if issues:
            entry.status = ActionStatus.FAILED
            entry.error = f"Precondition failed: {'; '.join(issues)}"
            self._journal.save(entry)
            return entry

        self._log(f"Running action: {action.name}")
        entry.status = ActionStatus.RUNNING
        self._journal.save(entry)

        try:
            entry = action.apply(entry, **kwargs)
            if entry.status == ActionStatus.RUNNING:
                entry.status = ActionStatus.VERIFIED

            # Post-verification
            if entry.status == ActionStatus.VERIFIED:
                entry = action.verify(entry, **kwargs)

        except Exception as e:
            entry.status = ActionStatus.FAILED
            entry.error = str(e)
            self._log(f"Action failed: {e}", "error")

        self._journal.save(entry)
        self._log(f"Action {action_id}: {entry.status.value}")
        self._after_action(action, entry)
        return entry

    def _after_action(self, action: Action, entry: JournalEntry) -> None:
        """Once Dropbear is started (or its firewall rule changes), try SSH again."""
        if not self._runner or not action.prefer_uart:
            return
        if action.id == "svc_dropbear" and entry.resources.get("port"):
            self.config.network.ssh_port = int(entry.resources["port"])
        self.setup_ssh()

    def undo_action(self, journal_id: str) -> JournalEntry | None:
        entry = self._journal.get(journal_id)
        if not entry:
            self._log(f"Journal entry {journal_id} not found", "error")
            return None
        if not self._runner:
            self._log("Not connected", "error")
            return None

        action = get_action(entry.action_name, self._runner_for(get_action_class(entry.action_name)))
        self._log(f"Undoing action: {entry.action_name}")
        try:
            entry = action.undo(entry)
        except Exception as e:
            entry.status = ActionStatus.UNDO_FAILED
            entry.error = str(e)

        self._journal.save(entry)
        self._log(f"Undo {entry.action_name}: {entry.status.value}")
        return entry

    def get_unfinished_entries(self) -> list[JournalEntry]:
        return self._journal.get_unfinished()

    def reconcile_unfinished(self) -> list[dict[str, Any]]:
        """Check unfinished journal entries against device state."""
        unfinished = self.get_unfinished_entries()
        results = []
        for entry in unfinished:
            result = {"entry": entry, "status": "unknown", "recommendation": ""}
            if entry.action_name in ("svc_nc_shell", "svc_dropbear", "svc_ftp"):
                pid = entry.resources.get("pid")
                if pid and self._runner:
                    r = self._runner.run(f"test -d /proc/{pid} && echo running", timeout=3.0)
                    if "running" in r.stdout:
                        result["status"] = "still_running"
                        result["recommendation"] = f"Process {pid} still active"
                    else:
                        result["status"] = "gone"
                        result["recommendation"] = "Process no longer exists"
                        entry.status = ActionStatus.MANUAL_RECOVERY
                        self._journal.save(entry)
            results.append(result)
        return results
