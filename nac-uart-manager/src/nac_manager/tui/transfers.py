"""File transfer tab: select file, destination, one-click transfer."""

from __future__ import annotations

import os
from pathlib import Path

from rich.markup import escape
from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Button, Input, Label, ProgressBar, RichLog, Static
from textual import work

from nac_manager.tui.worker_errors import WorkerErrorMixin
from nac_manager.app import NACManager
from nac_manager.models import TransferProgress


class TransfersScreen(WorkerErrorMixin, VerticalScroll):
    def __init__(self, manager: NACManager) -> None:
        super().__init__()
        self.manager = manager

    def compose(self) -> ComposeResult:
        yield Static("File Transfer: Windows → NAC", classes="section-title")

        with Horizontal():
            yield Label("Local file:")
            yield Input(placeholder="Windows path to file (e.g. C:\\path\\to\\dropbearmulti)", id="tf-local-path")

        with Horizontal():
            yield Label("Remote dir:")
            yield Input(value="/tmp/ssh", id="tf-remote-dir")
            yield Label("Name override:")
            yield Input(placeholder="(optional)", id="tf-remote-name")

        with Horizontal():
            yield Label("NAC IP:")
            yield Input(placeholder="auto-detected or enter manually", id="tf-nac-ip")
            yield Label("Host IP:")
            yield Input(placeholder="your PC IP", id="tf-host-ip")

        with Horizontal():
            yield Label("Port:")
            yield Input(value="9001", id="tf-port")
            yield Label("Interface:")
            yield Input(value="unifi0", id="tf-interface")

        with Horizontal():
            yield Button("Transfer File", id="btn-transfer", variant="primary")
            yield Button("Transfer Dropbear Suite", id="btn-transfer-dropbear", variant="warning")

        yield Static("", id="tf-status")
        yield ProgressBar(id="tf-progress", show_eta=True, show_percentage=True)

        yield Static("Transfer Log", classes="section-title")
        yield RichLog(id="tf-log", wrap=True, markup=True, max_lines=300)

    def on_mount(self) -> None:
        # Try to auto-detect dropbear path
        candidate = Path(__file__).resolve().parents[4] / "manual_method" / "dropbearmulti"
        if candidate.exists():
            self.query_one("#tf-local-path", Input).value = str(candidate)

    def _fill_ips(self) -> None:
        """Auto-fill IPs from device info if available."""
        info = self.manager.device_info
        if info:
            nac_input = self.query_one("#tf-nac-ip", Input)
            if not nac_input.value:
                for iface, ip in info.ip_addresses.items():
                    if iface != "lo":
                        nac_input.value = ip
                        break

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-transfer":
            self._fill_ips()
            self._do_transfer()
        elif event.button.id == "btn-transfer-dropbear":
            self._fill_ips()
            self._do_transfer_dropbear()

    @work(thread=True, exit_on_error=False)
    def _do_transfer(self) -> None:
        log = self.query_one("#tf-log", RichLog)
        if not self.manager.connected:
            self.app.call_from_thread(log.write, "[red]Not connected[/]")
            return

        local_path = self.query_one("#tf-local-path", Input).value.strip()
        remote_dir = self.query_one("#tf-remote-dir", Input).value.strip()
        remote_name = self.query_one("#tf-remote-name", Input).value.strip()
        nac_ip = self.query_one("#tf-nac-ip", Input).value.strip()
        host_ip = self.query_one("#tf-host-ip", Input).value.strip()
        port = self.query_one("#tf-port", Input).value.strip()
        interface = self.query_one("#tf-interface", Input).value.strip()

        if not local_path or not nac_ip or not host_ip:
            self.app.call_from_thread(log.write, "[red]Fill in local path, NAC IP, and host IP[/]")
            return

        params = {
            "local_path": local_path,
            "remote_dir": remote_dir,
            "nac_ip": nac_ip,
            "source_ip": host_ip,
            "port": port,
            "interface": interface,
            "manage_firewall": True,
        }
        if remote_name:
            params["remote_name"] = remote_name

        self.app.call_from_thread(log.write, f"[bold]Starting transfer: {Path(local_path).name} → {remote_dir}[/]")
        status = self.query_one("#tf-status", Static)
        self.app.call_from_thread(status.update, "Transferring...")

        entry = self.manager.run_action("transfer_file", **params)

        if entry.status.value == "verified":
            after = entry.after_state
            rate = after.get("rate_bps", 0)
            rate_kb = rate / 1024
            self.app.call_from_thread(log.write,
                f"[green]Transfer complete: {after.get('size', 0)} bytes, "
                f"verified={after.get('verified', False)}, "
                f"{rate_kb:.1f} KB/s[/]"
            )
            self.app.call_from_thread(status.update, "Transfer complete ✓")
        else:
            self.app.call_from_thread(log.write, f"[red]Transfer failed: {escape(str(entry.error))}[/]")
            self.app.call_from_thread(status.update, f"Failed: {escape(str(entry.error))}")

    @work(thread=True, exit_on_error=False)
    def _do_transfer_dropbear(self) -> None:
        log = self.query_one("#tf-log", RichLog)
        if not self.manager.connected:
            self.app.call_from_thread(log.write, "[red]Not connected[/]")
            return

        local_path = self.query_one("#tf-local-path", Input).value.strip()
        nac_ip = self.query_one("#tf-nac-ip", Input).value.strip()
        host_ip = self.query_one("#tf-host-ip", Input).value.strip()
        port = self.query_one("#tf-port", Input).value.strip()
        interface = self.query_one("#tf-interface", Input).value.strip()
        ssh_dir = self.query_one("#tf-remote-dir", Input).value.strip() or "/tmp/ssh"

        if not local_path or not nac_ip or not host_ip:
            self.app.call_from_thread(log.write, "[red]Fill in dropbearmulti path, NAC IP, and host IP[/]")
            return

        self.app.call_from_thread(log.write, "[bold]Deploying Dropbear SSH suite...[/]")
        status = self.query_one("#tf-status", Static)
        self.app.call_from_thread(status.update, "Deploying Dropbear...")

        entry = self.manager.run_action("transfer_dropbear", **{
            "local_path": local_path,
            "nac_ip": nac_ip,
            "source_ip": host_ip,
            "port": port,
            "interface": interface,
            "ssh_dir": ssh_dir,
        })

        if entry.status.value == "verified":
            self.app.call_from_thread(log.write, "[green]Dropbear deployed successfully[/]")
            self.app.call_from_thread(log.write, "[dim]Use Services tab to start Dropbear SSH[/]")
            self.app.call_from_thread(status.update, "Dropbear deployed ✓")
        else:
            self.app.call_from_thread(log.write, f"[red]Deployment failed: {escape(str(entry.error))}[/]")
            self.app.call_from_thread(status.update, f"Failed: {escape(str(entry.error))}")
