"""Services management tab: start/stop managed processes."""

from __future__ import annotations

from rich.markup import escape
from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Button, Input, Label, RichLog, Static
from textual import work

from nac_manager.tui.worker_errors import WorkerErrorMixin
from nac_manager.app import NACManager


class ServicesScreen(WorkerErrorMixin, VerticalScroll):
    def __init__(self, manager: NACManager) -> None:
        super().__init__()
        self.manager = manager

    def compose(self) -> ComposeResult:
        yield Static("Managed Services", classes="section-title")

        with Horizontal():
            yield Button("Start Netcat Shell", id="btn-svc-nc", variant="warning")
            yield Label("Port:")
            yield Input(value="23", id="svc-nc-port")

        with Horizontal():
            yield Button("Start Dropbear SSH", id="btn-svc-dropbear", variant="primary")
            yield Label("Port:")
            yield Input(value="2222", id="svc-ssh-port")

        with Horizontal():
            yield Button("Start FTP (experimental)", id="btn-svc-ftp", variant="default")
            yield Label("Port:")
            yield Input(value="2121", id="svc-ftp-port")

        yield Static("Stop Service", classes="section-title")
        with Horizontal():
            yield Label("PID:")
            yield Input(placeholder="Process ID to stop", id="svc-stop-pid")
            yield Label("Expected name:")
            yield Input(placeholder="e.g. dropbear, nc", id="svc-stop-name")
            yield Button("Stop", id="btn-svc-stop", variant="error")

        yield Static("", id="svc-status")

        yield Static("Service Log", classes="section-title")
        yield RichLog(id="svc-log", wrap=True, markup=True, max_lines=300)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-svc-nc":
            self._start_nc_shell()
        elif event.button.id == "btn-svc-dropbear":
            self._start_dropbear()
        elif event.button.id == "btn-svc-ftp":
            self._start_ftp()
        elif event.button.id == "btn-svc-stop":
            self._stop_service()

    @work(thread=True, exit_on_error=False)
    def _start_nc_shell(self) -> None:
        svc_log = self.query_one("#svc-log", RichLog)
        if not self.manager.connected:
            self.app.call_from_thread(svc_log.write, "[red]Not connected[/]")
            return

        port = self.query_one("#svc-nc-port", Input).value.strip()
        self.app.call_from_thread(svc_log.write, f"[bold]Starting netcat shell on port {port}...[/]")

        entry = self.manager.run_action("svc_nc_shell", port=port)
        if entry.status.value in ("verified", "partially_applied"):
            pid = entry.resources.get("pid", "?")
            self.app.call_from_thread(svc_log.write,
                f"[green]Netcat shell started: PID={pid}, port={port}[/]"
            )
            self.app.call_from_thread(svc_log.write,
                "[yellow]WARNING: Raw TCP shell with NO authentication[/]"
            )
        else:
            self.app.call_from_thread(svc_log.write, f"[red]Failed: {escape(str(entry.error))}[/]")

    @work(thread=True, exit_on_error=False)
    def _start_dropbear(self) -> None:
        svc_log = self.query_one("#svc-log", RichLog)
        if not self.manager.connected:
            self.app.call_from_thread(svc_log.write, "[red]Not connected[/]")
            return

        port = self.query_one("#svc-ssh-port", Input).value.strip()
        self.app.call_from_thread(svc_log.write, f"[bold]Starting Dropbear SSH on port {port}...[/]")

        entry = self.manager.run_action("svc_dropbear", port=port)
        if entry.status.value in ("verified", "partially_applied"):
            pid = entry.resources.get("pid", "?")
            self.app.call_from_thread(svc_log.write,
                f"[green]Dropbear SSH started: PID={pid}, port={port}[/]"
            )
            self.app.call_from_thread(svc_log.write,
                "[dim]Connect: ssh -p {port} -o StrictHostKeyChecking=no root@<NAC_IP>[/]"
            )
        else:
            self.app.call_from_thread(svc_log.write, f"[red]Failed: {escape(str(entry.error))}[/]")

    @work(thread=True, exit_on_error=False)
    def _start_ftp(self) -> None:
        svc_log = self.query_one("#svc-log", RichLog)
        if not self.manager.connected:
            self.app.call_from_thread(svc_log.write, "[red]Not connected[/]")
            return

        port = self.query_one("#svc-ftp-port", Input).value.strip()
        self.app.call_from_thread(svc_log.write, f"[bold]Starting FTP server on port {port}...[/]")
        self.app.call_from_thread(svc_log.write, "[yellow]EXPERIMENTAL: PASV may not work (0.0.0.0 advertise)[/]")

        entry = self.manager.run_action("svc_ftp", port=port)
        if entry.status.value == "verified":
            pid = entry.resources.get("pid", "?")
            self.app.call_from_thread(svc_log.write,
                f"[green]FTP started: PID={pid}, port={port}[/]"
            )
        else:
            self.app.call_from_thread(svc_log.write, f"[red]Failed: {escape(str(entry.error))}[/]")

    @work(thread=True, exit_on_error=False)
    def _stop_service(self) -> None:
        svc_log = self.query_one("#svc-log", RichLog)
        if not self.manager.connected:
            self.app.call_from_thread(svc_log.write, "[red]Not connected[/]")
            return

        pid = self.query_one("#svc-stop-pid", Input).value.strip()
        name = self.query_one("#svc-stop-name", Input).value.strip()
        if not pid:
            self.app.call_from_thread(svc_log.write, "[yellow]Enter a PID[/]")
            return

        entry = self.manager.run_action("svc_stop", pid=pid, expected_name=name)
        if entry.status.value == "verified":
            self.app.call_from_thread(svc_log.write, f"[green]Process {pid} stopped[/]")
        else:
            self.app.call_from_thread(svc_log.write, f"[red]Stop failed: {escape(str(entry.error))}[/]")
