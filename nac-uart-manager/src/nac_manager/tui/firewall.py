"""Firewall management tab."""

from __future__ import annotations

from rich.markup import escape
from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Button, Input, Label, RichLog, Static
from textual import work

from nac_manager.tui.worker_errors import WorkerErrorMixin
from nac_manager.app import NACManager


class FirewallScreen(WorkerErrorMixin, VerticalScroll):
    def __init__(self, manager: NACManager) -> None:
        super().__init__()
        self.manager = manager

    def compose(self) -> ComposeResult:
        yield Static("Firewall Management", classes="section-title")

        with Horizontal():
            yield Button("Refresh Rules", id="btn-fw-refresh", variant="primary")
            yield Button("Save Snapshot", id="btn-fw-snapshot", variant="default")

        yield RichLog(id="fw-rules", wrap=True, markup=True, max_lines=200)

        yield Static("Add / Remove Port Rule", classes="section-title")
        with Horizontal():
            yield Label("Port:")
            yield Input(placeholder="e.g. 9001", id="fw-port")
            yield Label("Source IP:")
            yield Input(placeholder="PC IP address", id="fw-source-ip")
            yield Label("Interface:")
            yield Input(value="unifi0", id="fw-interface")

        with Horizontal():
            yield Button("Add Rule", id="btn-fw-add", variant="primary")
            yield Button("Remove Rule", id="btn-fw-remove", variant="warning")

        yield Static("", id="fw-status")
        yield RichLog(id="fw-log", wrap=True, markup=True, max_lines=200)

    def on_mount(self) -> None:
        info = self.manager.device_info
        if info:
            for iface, ip in info.ip_addresses.items():
                if iface != "lo":
                    break

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-fw-refresh":
            self._refresh_rules()
        elif event.button.id == "btn-fw-snapshot":
            self._save_snapshot()
        elif event.button.id == "btn-fw-add":
            self._add_rule()
        elif event.button.id == "btn-fw-remove":
            self._remove_rule()

    @work(thread=True, exit_on_error=False)
    def _refresh_rules(self) -> None:
        rules_log = self.query_one("#fw-rules", RichLog)
        if not self.manager.connected:
            self.app.call_from_thread(rules_log.write, "[red]Not connected[/]")
            return

        entry = self.manager.run_action("fw_list")
        if entry.after_state:
            self.app.call_from_thread(rules_log.clear)
            for chain in ("INPUT", "OUTPUT"):
                text = entry.after_state.get(chain, "")
                self.app.call_from_thread(rules_log.write, f"[bold]{chain}:[/]")
                self.app.call_from_thread(rules_log.write, escape(text))

    @work(thread=True, exit_on_error=False)
    def _save_snapshot(self) -> None:
        fw_log = self.query_one("#fw-log", RichLog)
        if not self.manager.connected:
            self.app.call_from_thread(fw_log.write, "[red]Not connected[/]")
            return
        entry = self.manager.run_action("fw_snapshot")
        if entry.status.value == "verified":
            self.app.call_from_thread(fw_log.write, f"[green]Snapshot saved (journal ID: {entry.id})[/]")
        else:
            self.app.call_from_thread(fw_log.write, f"[red]Snapshot failed: {escape(str(entry.error))}[/]")

    @work(thread=True, exit_on_error=False)
    def _add_rule(self) -> None:
        fw_log = self.query_one("#fw-log", RichLog)
        if not self.manager.connected:
            self.app.call_from_thread(fw_log.write, "[red]Not connected[/]")
            return

        port = self.query_one("#fw-port", Input).value.strip()
        source_ip = self.query_one("#fw-source-ip", Input).value.strip()
        interface = self.query_one("#fw-interface", Input).value.strip()

        if not port or not source_ip:
            self.app.call_from_thread(fw_log.write, "[yellow]Fill in port and source IP[/]")
            return

        entry = self.manager.run_action("fw_add_port", port=port, source_ip=source_ip, interface=interface)
        if entry.status.value == "verified":
            self.app.call_from_thread(fw_log.write, f"[green]Rule added for port {port} (journal: {entry.id})[/]")
        else:
            self.app.call_from_thread(fw_log.write, f"[red]Failed: {escape(str(entry.error))}[/]")

    @work(thread=True, exit_on_error=False)
    def _remove_rule(self) -> None:
        fw_log = self.query_one("#fw-log", RichLog)
        if not self.manager.connected:
            self.app.call_from_thread(fw_log.write, "[red]Not connected[/]")
            return

        port = self.query_one("#fw-port", Input).value.strip()
        source_ip = self.query_one("#fw-source-ip", Input).value.strip()
        interface = self.query_one("#fw-interface", Input).value.strip()

        if not port or not source_ip:
            self.app.call_from_thread(fw_log.write, "[yellow]Fill in port and source IP[/]")
            return

        entry = self.manager.run_action("fw_remove_port", port=port, source_ip=source_ip, interface=interface)
        if entry.status.value in ("verified", "partially_applied"):
            self.app.call_from_thread(fw_log.write, f"[green]Rule removed for port {port}[/]")
        else:
            self.app.call_from_thread(fw_log.write, f"[red]Failed: {escape(str(entry.error))}[/]")
