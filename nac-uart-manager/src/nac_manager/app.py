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
from nac_manager.relay_log import RelayLog
from nac_manager.permanent_ssh import PermanentSshStatus, parse_status, status_command
from nac_manager.transports.base import Transport
from nac_manager.transports.serial_uart import SerialTransport
from nac_manager.transports.bare_shell import BareShellTransport
from nac_manager.transports.tcp_shell import TcpShellTransport, parse_shell_address
from nac_manager.transports.ws_shell import WsShellTransport, parse_relay_url

# Import action modules so they register themselves
import nac_manager.actions.device_info  # noqa: F401
import nac_manager.actions.firewall  # noqa: F401
import nac_manager.actions.services  # noqa: F401
import nac_manager.actions.transfers  # noqa: F401
import nac_manager.actions.files  # noqa: F401
import nac_manager.actions.screenshot  # noqa: F401
import nac_manager.actions.liveview  # noqa: F401
import nac_manager.actions.backup  # noqa: F401
import nac_manager.actions.ssh_permanent  # noqa: F401
import nac_manager.actions.topswipe  # noqa: F401
import nac_manager.actions.aanav  # noqa: F401
import nac_manager.actions.aawifi  # noqa: F401
import nac_manager.actions.aafs  # noqa: F401
import nac_manager.actions.appserver  # noqa: F401
import nac_manager.actions.usbupdate  # noqa: F401
import nac_manager.actions.browser  # noqa: F401
import nac_manager.actions.cluster_test  # noqa: F401
import nac_manager.actions.brw_config  # noqa: F401
import nac_manager.actions.reboot  # noqa: F401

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
        self._on_state: Callable[[], None] | None = None
        self._permanent_ssh: PermanentSshStatus | None = None

    @property
    def connected(self) -> bool:
        """Connected over the UART, a relay or a TCP shell, or over SSH alone (connect_ssh)."""
        if self._transport is not None:
            return self._transport.is_open()
        return self._runner is not None and self._runner.channel == SSH

    @property
    def ssh_only(self) -> bool:
        return self._runner is not None and self._runner.uart is None

    def connection_label(self) -> str:
        if self.ssh_only and self._runner:
            return f"SSH {self._runner.ssh_target}"
        if isinstance(self._transport, BareShellTransport):
            return self._transport.url
        return self.config.serial.port

    @property
    def permanent_ssh(self) -> PermanentSshStatus | None:
        """Permanent SSH on the NAC (None: not checked yet / not connected)."""
        return self._permanent_ssh

    def task_state(self) -> dict[str, Any]:
        """What Task.unavailable() looks at."""
        st = self._permanent_ssh
        return {"permanent_ssh": bool(st and st.installed)}

    @property
    def runner(self) -> HybridRunner | None:
        """Runs commands over SSH when Dropbear answers, else over the UART."""
        return self._runner

    @property
    def channel(self) -> str:
        """Where commands go: "ssh", "uart", or "" when not connected."""
        return self._runner.channel if self._runner else ""

    @property
    def channel_name(self) -> str:
        """The channel as shown to the user: "SSH", "UART", "relay" or "TCP shell"."""
        if self.channel == SSH:
            return "SSH"
        return self._transport.name if self._transport else "UART"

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

    def set_state_callback(self, cb: Callable[[], None]) -> None:
        """*cb()* is called when the NAC's known state changes (permanent SSH)."""
        self._on_state = cb

    def refresh_permanent_ssh(self) -> PermanentSshStatus | None:
        if not self._runner:
            self._permanent_ssh = None
        else:
            try:
                r = self._runner.run(status_command(), timeout=10.0)
                self._permanent_ssh = parse_status(r.stdout) if r.exit_code is not None else None
            except (ConnectionError, OSError, ValueError) as e:
                self._log(f"Could not check permanent SSH: {e}", "warning")
                self._permanent_ssh = None
        if self._on_state:
            self._on_state()
        return self._permanent_ssh

    def set_channel_callback(self, cb: Callable[[str], None]) -> None:
        """*cb(description)* is called when commands switch between SSH and UART."""
        self._on_channel = cb

    def _channel_changed(self, channel: str, reason: str) -> None:
        if channel == SSH:
            self._log(f"Commands now go over SSH ({reason})")
        else:
            self._log(f"Commands go over the {self.channel_name}" + (f" (SSH: {reason})" if reason else ""),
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
        if self.ssh_only:  # connected to an address the user chose: keep it
            return self._runner.probe()
        net = self.config.network
        host = ""
        if net.use_ssh:
            from nac_manager.tasks import nac_address
            host = net.nac_ip or nac_address(self._device_info)[1]
        self._runner.configure_ssh(host, int(net.ssh_port))
        return bool(host) and self._runner.probe()

    def set_use_ssh(self, on: bool) -> None:
        """Send commands over SSH when it answers, or always over the UART /
        relay. Takes effect now; a connection over SSH alone stays on SSH."""
        self.config.network.use_ssh = on
        if not self._runner:
            return
        if self.ssh_only:
            if not on:
                self._log("This connection is SSH only: it stays on SSH.", "warning")
        elif not self.setup_ssh() and on:
            self._log(f"SSH doesn't answer, commands stay on the {self.channel_name}", "warning")

    def _log(self, msg: str, level: str = "info") -> None:
        log.log(getattr(logging, level.upper(), logging.INFO), msg)
        if isinstance(self._transport, BareShellTransport):
            self._transport.note(f"manager: {msg}")
        if self._on_log:
            self._on_log(msg, level)

    def open_journal(self) -> None:
        self._journal.open()

    def close_journal(self) -> None:
        self._journal.close()

    def connect(self, port: str | None = None, transport: Transport | None = None) -> bool:
        """Connect to the NAC's console: the UART, or *transport*."""
        self.disconnect()  # also what is left of a connection that was lost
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
            if isinstance(self._transport, BareShellTransport):
                self._log(f"{self._transport.title} opened: {self._transport.url}")
            else:
                self._log(f"Serial port opened: {self.config.serial.port}")

            # Sync prompt
            if self._runner.sync_prompt(timeout=5.0):
                self._log("Shell synchronized")
                return True
            elif isinstance(self._transport, BareShellTransport):
                self._log(f"Connected to {self._transport.url}, but no shell on the NAC answers. "
                          + self._transport.no_shell_hint, "error")
                self.disconnect()
                return False
            else:
                self._log("Shell sync failed — try pressing Enter", "warning")
                return True  # Still connected, just not synced
        except Exception as e:
            self._log(f"Connection failed: {e}", "error")
            self._transport.close()
            self._transport = None
            self._runner = None
            return False

    def connect_relay(self, url: str) -> bool:
        """Connect to a shell on the NAC through a WebSocket relay
        (e.g. ws://192.168.4.1/ws/shell). ValueError: not a usable address."""
        parse_relay_url(url)  # a wrong address leaves no empty log
        relay_log = RelayLog(self.config.relay.log_dir) if self.config.relay.log_dir else None
        if relay_log:
            self._log(f"Relay traffic log: {relay_log.path.resolve()}")
        return self.connect(transport=WsShellTransport(url, on_lost=self._shell_lost, log=relay_log))

    def connect_tcp_shell(self, address: str) -> bool:
        """Connect straight to a bare shell the NAC serves on a TCP port
        (e.g. 192.168.4.2:31337). ValueError: not a usable address."""
        parse_shell_address(address)
        shell_log = RelayLog(self.config.relay.log_dir, prefix="tcp") if self.config.relay.log_dir else None
        if shell_log:
            self._log(f"TCP shell traffic log: {shell_log.path.resolve()}")
        return self.connect(transport=TcpShellTransport(address, on_lost=self._shell_lost, log=shell_log))

    def _shell_lost(self, reason: str) -> None:
        name = self._transport.name if self._transport else "shell"
        self._log(f"The {name} connection was lost: {reason}", "warning")
        if self._on_state:
            self._on_state()

    def connect_ssh(self, host: str, port: int) -> bool:
        """Connect over SSH alone (Dropbear must be running), without the UART.
        Everything runs over SSH then; there is no fallback."""
        self.disconnect()
        runner = HybridRunner(None, on_change=self._channel_changed)
        runner.configure_ssh(host, int(port))
        if not runner.probe():
            self._log(f"SSH connection to {host}:{port} failed: {runner.last_error or 'no answer'}", "error")
            runner.close()
            return False
        self._runner = runner
        return True

    def disconnect(self) -> None:
        was = self.connected
        if self._runner:
            self._runner.close()
        self._runner = None
        self._permanent_ssh = None
        if self._transport:
            self._transport.close()
            self._transport = None
        if was:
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
        self.refresh_permanent_ssh()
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
        """Once Dropbear is started (or its firewall rule changes), try SSH again.
        After a reboot: SSH only, disconnect (the session is gone); with the
        UART, stay on it (the console prints the boot)."""
        if action.id == "nac_reboot" and entry.status == ActionStatus.VERIFIED and self._runner:
            if self.ssh_only:
                self.disconnect()
                self._log("The NAC is rebooting: disconnected. Connect again in about a minute.", "warning")
            else:
                self._permanent_ssh = None
                self._log(f"The NAC is rebooting: commands go over the {self.channel_name} until SSH is back.", "warning")
            if self._on_state:
                self._on_state()
            return
        if not self._runner or not action.prefer_uart:
            return
        if action.id == "svc_dropbear" and entry.resources.get("port"):
            self.config.network.ssh_port = int(entry.resources["port"])
        self.setup_ssh()
        if action.id.startswith("ssh_permanent") or action.id == "ssh_storage":
            self.refresh_permanent_ssh()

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
        if entry.action_name.startswith("ssh_permanent"):
            self.refresh_permanent_ssh()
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
