"""Dashboard tab: connection status, device info, log."""

from __future__ import annotations

import threading

from rich.markup import escape
from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Button, Input, Label, RichLog, Select, Static
from textual import work

from nac_manager.tui.worker_errors import WorkerErrorMixin
from nac_manager.app import NACManager
from nac_manager.settings import get_last_port, set_last_port
from nac_manager.transports.serial_uart import list_serial_ports


class DashboardScreen(WorkerErrorMixin, VerticalScroll):
    def __init__(self, manager: NACManager) -> None:
        super().__init__()
        self.manager = manager

    def compose(self) -> ComposeResult:
        yield Static("Connection", classes="section-title")
        ports = list_serial_ports()
        options = [(f"{p['device']} — {p['description']}", p["device"]) for p in ports] or [("No ports found", "")]
        last_port = get_last_port()
        available_devices = [p["device"] for p in ports]
        select_kwargs: dict = {"id": "port-select", "prompt": "Select COM port"}
        if last_port in available_devices:
            select_kwargs["value"] = last_port
        with Horizontal():
            yield Select(options, **select_kwargs)
            yield Input(placeholder="Baud rate", value=str(self.manager.config.serial.baud), id="baud-input")
            yield Button("Connect", id="btn-connect", variant="primary")
            yield Button("Disconnect", id="btn-disconnect", variant="error", disabled=True)
            yield Button("Refresh Ports", id="btn-refresh-ports")

        yield Static("", id="connection-status")
        yield Static("", id="channel-status")

        yield Static("Device Information", classes="section-title")
        yield Static("Not connected", id="info-content")

        yield Static("Activity Log", classes="section-title")
        yield RichLog(id="activity-log", wrap=True, markup=True, max_lines=500)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-connect":
            # Prevent a second connect while this one is still in progress
            event.button.disabled = True
            self._do_connect()
        elif event.button.id == "btn-disconnect":
            self._do_disconnect()
        elif event.button.id == "btn-refresh-ports":
            self._refresh_ports()

    def _refresh_ports(self) -> None:
        ports = list_serial_ports()
        select = self.query_one("#port-select", Select)
        select.set_options(
            [(f"{p['device']} — {p['description']}", p["device"]) for p in ports] or [("No ports found", "")]
        )

    @work(thread=True, exit_on_error=False)
    def _do_connect(self) -> None:
        try:
            self._connect_and_discover()
        finally:
            if not self.manager.connected:
                self.app.call_from_thread(self._update_buttons, False)

    def _connect_and_discover(self) -> None:
        select = self.query_one("#port-select", Select)
        baud_input = self.query_one("#baud-input", Input)
        port = str(select.value) if select.value and select.value != Select.BLANK else ""
        if not port:
            self.add_log("Select a COM port first", "warning")
            return

        try:
            self.manager.config.serial.baud = int(baud_input.value)
        except ValueError:
            self.add_log("Invalid baud rate", "error")
            return

        status = self.query_one("#connection-status", Static)
        self.app.call_from_thread(status.update, f"Connecting to {port}...")

        try:
            ok = self.manager.connect(port)
        except Exception as e:
            self.app.call_from_thread(status.update, "Connection failed")
            self.add_log(f"Connection error: {e}", "error")
            return

        if not ok:
            self.app.call_from_thread(status.update, "Connection failed")
            self.add_log(f"Could not connect to {port}", "error")
            return

        self.app.call_from_thread(status.update, f"Connected: {port}")
        self.app.call_from_thread(self._update_buttons, True)
        self.app.sub_title = f"Connected: {port}"
        self.app.call_from_thread(self.set_channel, self.manager.channel_description())
        set_last_port(port)

        try:
            info = self.manager.discover_device()
            if info:
                self.app.call_from_thread(self._update_device_info)
        except Exception as e:
            self.add_log(f"Discovery failed: {e}", "error")

        try:
            unfinished = self.manager.get_unfinished_entries()
            if unfinished:
                self.add_log(f"{len(unfinished)} unfinished journal entries from previous session", "warning")
        except Exception as e:
            self.add_log(f"Journal check failed: {e}", "error")

    def set_channel(self, description: str) -> None:
        """Show where commands go: SSH or the UART (main thread)."""
        self.query_one("#channel-status", Static).update(escape(f"Commands via {description}"))
        if self.manager.connected:
            via = "SSH" if self.manager.channel == "ssh" else "UART"
            self.app.sub_title = f"Connected: {self.manager.config.serial.port} · commands via {via}"

    def _do_disconnect(self) -> None:
        self.manager.disconnect()
        self.set_disconnected()

    def set_disconnected(self) -> None:
        """Reset the connection UI to the disconnected state (main thread)."""
        status = self.query_one("#connection-status", Static)
        status.update("Disconnected")
        self.query_one("#channel-status", Static).update("")
        self._update_buttons(False)
        self.app.sub_title = "Disconnected"
        info = self.query_one("#info-content", Static)
        info.update("Not connected")

    def _update_buttons(self, connected: bool) -> None:
        self.query_one("#btn-connect", Button).disabled = connected
        self.query_one("#btn-disconnect", Button).disabled = not connected

    def _update_device_info(self) -> None:
        info = self.manager.device_info
        if not info:
            return
        ip_str = ", ".join(f"{k}={v}" for k, v in info.ip_addresses.items() if k != "lo")
        free_mb = info.tmp_free_bytes / (1024 * 1024)
        total_mb = info.tmp_total_bytes / (1024 * 1024)
        osr = info.os_release
        text = (
            f"System:      {osr.get('NAME') or '?'}\n"
            f"Firmware:    {osr.get('VERSION_ID') or '?'}\n"
            f"Build:       {osr.get('BUILD_ID') or '?'}\n"
            f"Hostname:    {info.hostname}\n"
            f"Kernel:      {info.kernel}\n"
            f"Arch:        {info.arch}\n"
            f"Root:        {'Yes' if info.root_user else 'No'}\n"
            f"BusyBox:     {info.busybox_version} ({len(info.busybox_applets)} applets)\n"
            f"IPs:         {ip_str or 'none'}\n"
            f"/tmp free:   {free_mb:.0f} / {total_mb:.0f} MB\n"
            f"PTY:         {'Yes' if info.pty_support else 'No'}\n"
            f"Hash cmds:   {', '.join(info.hash_commands) or 'none'}\n"
            f"FW policies: INPUT={info.fw_input_policy}, OUTPUT={info.fw_output_policy}\n"
        )
        content = self.query_one("#info-content", Static)
        content.update(escape(text))

    def add_log(self, msg: str, level: str = "info") -> None:
        try:
            log_widget = self.query_one("#activity-log", RichLog)
            style = {"error": "red", "warning": "yellow", "info": "white"}.get(level, "white")
            import datetime
            ts = datetime.datetime.now().strftime("%H:%M:%S")
            line = f"[{style}][{ts}] {escape(msg)}[/]"
            if threading.get_ident() == self.app._thread_id:
                log_widget.write(line)
            else:
                self.app.call_from_thread(log_widget.write, line)
        except Exception:
            pass

    def refresh_info(self) -> None:
        if self.manager.connected:
            self._do_discover()

    @work(thread=True, exit_on_error=False)
    def _do_discover(self) -> None:
        self.manager.discover_device()
        self.app.call_from_thread(self._update_device_info)
