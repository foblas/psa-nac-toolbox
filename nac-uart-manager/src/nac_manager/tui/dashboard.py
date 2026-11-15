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
from nac_manager.settings import get_last_port, get_last_ssh, set_last_port, set_last_ssh
from nac_manager.shell.quoting import validate_ip, validate_port
from nac_manager.transports.serial_uart import list_serial_ports


class DashboardScreen(WorkerErrorMixin, VerticalScroll):
    DEFAULT_CSS = """
    #ssh-port-input { width: 12; }
    .conn-label { width: 8; }
    """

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
        last_host, last_ssh_port = get_last_ssh()
        net = self.manager.config.network
        with Horizontal():
            yield Label("UART", classes="conn-label")
            yield Select(options, **select_kwargs)
            yield Input(placeholder="Baud rate", value=str(self.manager.config.serial.baud), id="baud-input")
            yield Button("Connect", id="btn-connect", variant="primary")
            yield Button("Refresh Ports", id="btn-refresh-ports")
        with Horizontal():
            yield Label("SSH", classes="conn-label")
            yield Input(placeholder="NAC IP address", value=last_host or net.nac_ip, id="ssh-host-input")
            yield Input(placeholder="Port", value=str(last_ssh_port or net.ssh_port), id="ssh-port-input")
            yield Button("Connect SSH", id="btn-connect-ssh", variant="primary")
            yield Button("Disconnect", id="btn-disconnect", variant="error", disabled=True)

        yield Static("", id="connection-status")
        yield Static("", id="channel-status")
        yield Static("", id="pssh-status")

        yield Static("Device Information", classes="section-title")
        yield Static("Not connected", id="info-content")

        yield Static("Activity Log", classes="section-title")
        yield RichLog(id="activity-log", wrap=True, markup=True, max_lines=500)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id in ("btn-connect", "btn-connect-ssh"):
            # Prevent a second connect while this one is still in progress
            self._update_buttons(True)
            self.query_one("#btn-disconnect", Button).disabled = True
            self._do_connect(ssh=event.button.id == "btn-connect-ssh")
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
    def _do_connect(self, ssh: bool = False) -> None:
        try:
            self._connect_and_discover(ssh)
        finally:
            self.app.call_from_thread(self._update_buttons, self.manager.connected)

    def _connect_uart(self) -> str | None:
        """Open the serial console; the connection's label, or None."""
        select = self.query_one("#port-select", Select)
        baud_input = self.query_one("#baud-input", Input)
        port = str(select.value) if select.value and select.value != Select.BLANK else ""
        if not port:
            self.add_log("Select a COM port first", "warning")
            return None
        try:
            self.manager.config.serial.baud = int(baud_input.value)
        except ValueError:
            self.add_log("Invalid baud rate", "error")
            return None
        self._status(f"Connecting to {port}...")
        if not self.manager.connect(port):
            self.add_log(f"Could not connect to {port}", "error")
            return None
        set_last_port(port)
        return port

    def _connect_ssh(self) -> str | None:
        host = self.query_one("#ssh-host-input", Input).value.strip()
        port_text = self.query_one("#ssh-port-input", Input).value.strip()
        try:
            host = validate_ip(host)
            port = validate_port(int(port_text))
        except ValueError:
            self.add_log("Enter the NAC's IP address and the SSH port", "warning")
            return None
        self._status(f"Connecting to {host}:{port} over SSH...")
        if not self.manager.connect_ssh(host, port):
            self.add_log(f"Could not connect over SSH to {host}:{port}. Is Dropbear running, "
                         "and the port open in the NAC's firewall?", "error")
            return None
        set_last_ssh(host, port)
        return f"SSH {host}:{port}"

    def _status(self, text: str) -> None:
        self.app.call_from_thread(self.query_one("#connection-status", Static).update, escape(text))

    def _connect_and_discover(self, ssh: bool = False) -> None:
        try:
            label = self._connect_ssh() if ssh else self._connect_uart()
        except Exception as e:
            self.add_log(f"Connection error: {e}", "error")
            label = None
        if not label:
            self._status("Connection failed")
            return

        self._status(f"Connected: {label}")
        self.app.sub_title = f"Connected: {label}"
        self.app.call_from_thread(self.set_channel, self.manager.channel_description())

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

    def update_permanent_ssh(self) -> None:
        """Show whether permanent SSH is installed on the NAC (main thread)."""
        st = self.manager.permanent_ssh
        text = "" if st is None else f"Permanent SSH: {st.describe()}"
        color = "green" if st and st.installed and st.hook else ("yellow" if st and st.installed else "")
        widget = self.query_one("#pssh-status", Static)
        widget.update(f"[{color}]{escape(text)}[/]" if color else escape(text))

    def set_channel(self, description: str) -> None:
        """Show where commands go: SSH or the UART (main thread)."""
        self.query_one("#channel-status", Static).update(escape(f"Commands via {description}"))
        if self.manager.connected:
            via = "SSH" if self.manager.channel == "ssh" else "UART"
            self.app.sub_title = f"Connected: {self.manager.connection_label()} · commands via {via}"

    def _do_disconnect(self) -> None:
        self.manager.disconnect()
        self.set_disconnected()

    def set_disconnected(self) -> None:
        """Reset the connection UI to the disconnected state (main thread)."""
        status = self.query_one("#connection-status", Static)
        status.update("Disconnected")
        self.query_one("#channel-status", Static).update("")
        self.query_one("#pssh-status", Static).update("")
        self._update_buttons(False)
        self.app.sub_title = "Disconnected"
        info = self.query_one("#info-content", Static)
        info.update("Not connected")

    def _update_buttons(self, connected: bool) -> None:
        self.query_one("#btn-connect", Button).disabled = connected
        self.query_one("#btn-connect-ssh", Button).disabled = connected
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
