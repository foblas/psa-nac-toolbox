"""Main Textual TUI application."""

from __future__ import annotations

import threading
from pathlib import Path

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import Footer, Header, TabbedContent, TabPane
from textual.worker import Worker
from serial import SerialException

from nac_manager import RELEASE
from nac_manager.app import NACManager
from nac_manager.config import AppConfig
from nac_manager.tui.dashboard import DashboardScreen
from nac_manager.tui.console import ConsoleScreen
from nac_manager.tui.tasks import TasksScreen
from nac_manager.tui.monitor import MonitorScreen
from nac_manager.tui.transfers import TransfersScreen
from nac_manager.tui.firewall import FirewallScreen
from nac_manager.tui.services import ServicesScreen
from nac_manager.tui.journal import JournalScreen
from nac_manager.tui.file_manager import FileManagerScreen
from nac_manager.tui.browser_config import BrowserConfigScreen
from nac_manager.tui.can import VucScreen
from nac_manager.tui.elm327 import Elm327Screen


class NACManagerApp(App):
    """NAC UART Manager TUI."""

    TITLE = f"NAC UART Manager {RELEASE}".strip()
    CSS = """
    Screen {
        background: $surface;
    }
    TabbedContent {
        height: 1fr;
    }
    #status-bar {
        height: 1;
        background: $accent;
        color: $text;
        padding: 0 1;
    }
    .section-title {
        text-style: bold;
        color: $accent;
        margin: 1 0 0 0;
    }
    .info-label {
        color: $text-muted;
        width: 20;
    }
    .info-value {
        color: $text;
    }
    .warning-text {
        color: $warning;
    }
    .error-text {
        color: $error;
    }
    .success-text {
        color: $success;
    }
    .log-entry {
        margin: 0;
        padding: 0 1;
    }
    DataTable {
        height: 1fr;
        min-height: 5;
    }
    RichLog {
        height: 1fr;
        min-height: 5;
    }
    TabPane {
        height: 1fr;
        overflow-y: auto;
    }
    TabPane > VerticalScroll,
    TabPane > Vertical {
        height: auto;
        min-height: 100%;
    }
    DashboardScreen, ConsoleScreen, TasksScreen, TransfersScreen,
    FirewallScreen, ServicesScreen, JournalScreen, FileManagerScreen, BrowserConfigScreen, VucScreen {
        height: 1fr;
    }
    /* a Vertical: beat the TabPane > Vertical rule, so its buttons stay on screen */
    TabPane > BrowserConfigScreen, TabPane > VucScreen, TabPane > Elm327Screen {
        height: 1fr;
    }
    #elm-body { height: 1fr; }
    /* Browser tab: app rules beat DEFAULT_CSS, so the sizes the generic
       Horizontal / RichLog rules would set are given here */
    #brw-top { height: 3; }
    #brw-body { height: 1fr; }
    #brw-log { height: 7; min-height: 4; }
    /* VUC tab (CAN and Channels views) */
    #can-controls { height: 3; }
    #vuc-views { height: 1fr; }
    #can-table, #ch-table, #cmp-table { height: 1fr; }
    #can-log, #ch-log, #cmp-log { height: 12; min-height: 5; border: solid $primary-darken-2; }
    .keys-hint { color: $text-muted; margin: 1 0; }
    .keys-title { text-style: bold; margin-top: 1; }
    .keys-row { height: auto; }
    .keys-row Button { min-width: 10; margin-right: 1; }
    #keys-status { margin-top: 1; }
    ProgressBar {
        height: 1;
    }
    Horizontal {
        height: auto;
        align: left middle;
    }
    Horizontal > Label {
        width: auto;
        padding: 0 1;
        height: 3;
        content-align: left middle;
    }
    Horizontal > Input {
        width: 1fr;
    }
    Horizontal > Button {
        width: auto;
    }
    Horizontal > Select {
        width: 1fr;
    }
    /* Tasks tab form: one line per field, so every option fits on screen.
       More specific than the generic Horizontal rules above. */
    #task-form {
        height: auto;
    }
    .form-row {
        height: auto;
        margin-bottom: 1;
    }
    /* The width is set per form (tui/tasks.py: the longest label); a longer
       label wraps onto more lines rather than being cut off. */
    .form-row > Label {
        width: 36;
        height: auto;
        padding: 0 1 0 0;
        color: $text-muted;
    }
    .form-row > Input {
        width: 1fr;
        height: 1;
        border: none;
        padding: 0 1;
        background: $boost;
    }
    .form-row > Input:focus {
        background: $primary 30%;
    }
    .form-row > Checkbox {
        width: 5;
        height: 1;
        border: none;
        padding: 0;
        background: transparent;
    }
    .form-row > .form-error {
        width: auto;
        color: $error;
        padding: 0 0 0 1;
    }
    #fm-panels {
        height: 1fr;
        min-height: 15;
    }
    #fm-panels > FilePanel {
        width: 1fr;
        border: solid $primary;
        height: 1fr;
    }
    .panel-title {
        text-style: bold;
        color: $accent;
        text-align: center;
        background: $surface-darken-1;
        padding: 0 1;
    }
    .path-bar {
        height: 3;
    }
    .path-bar > Input {
        width: 1fr;
    }
    .path-bar > Button {
        width: auto;
    }
    #fm-buttons {
        height: auto;
        dock: bottom;
        background: $surface-darken-1;
        padding: 0 1;
    }
    #fm-log {
        height: auto;
        min-height: 5;
        max-height: 12;
    }
    """

    BINDINGS = [
        Binding("f1", "switch_tab('dashboard')", "Dashboard", priority=True),
        Binding("f2", "switch_tab('console')", "Console", priority=True),
        Binding("f3", "switch_tab('tasks')", "Tasks", priority=True),
        Binding("f4", "switch_tab('transfers')", "Transfers", priority=True),
        Binding("f5", "switch_tab('firewall')", "Firewall", priority=True),
        Binding("f6", "switch_tab('services')", "Services", priority=True),
        Binding("f7", "switch_tab('journal')", "Journal", priority=True),
        Binding("f8", "switch_tab('file_manager')", "Files", priority=True),
        Binding("f9", "switch_tab('monitor')", "Monitor", priority=True),
        Binding("f10", "switch_tab('browser')", "Browser", priority=True),
        Binding("f11", "switch_tab('vuc')", "VUC", priority=True),
        Binding("f12", "switch_tab('elm327')", "ELM327", priority=True),
        Binding("ctrl+q", "quit", "Quit"),
        Binding("ctrl+r", "refresh", "Refresh"),
    ]

    def __init__(self, config: AppConfig) -> None:
        super().__init__()
        self.manager = NACManager(config)
        self.manager.open_journal()
        self.manager.set_log_callback(self._on_manager_log)
        self.manager.set_channel_callback(self._on_channel_change)
        self.manager.set_state_callback(self._on_state_change)

    def compose(self) -> ComposeResult:
        yield Header()
        with TabbedContent(initial="dashboard"):
            with TabPane("Dashboard", id="dashboard"):
                yield DashboardScreen(self.manager)
            with TabPane("Console", id="console"):
                yield ConsoleScreen(self.manager)
            with TabPane("Tasks", id="tasks"):
                yield TasksScreen(self.manager)
            with TabPane("Monitor", id="monitor"):
                yield MonitorScreen(self.manager)
            with TabPane("Transfers", id="transfers"):
                yield TransfersScreen(self.manager)
            with TabPane("Firewall", id="firewall"):
                yield FirewallScreen(self.manager)
            with TabPane("Services", id="services"):
                yield ServicesScreen(self.manager)
            with TabPane("Journal", id="journal"):
                yield JournalScreen(self.manager)
            with TabPane("Files", id="file_manager"):
                yield FileManagerScreen(self.manager)
            with TabPane("Browser", id="browser"):
                yield BrowserConfigScreen(self.manager)
            with TabPane("VUC", id="vuc"):
                yield VucScreen(self.manager)
            with TabPane("ELM327", id="elm327"):
                yield Elm327Screen(self.manager)
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = "Disconnected"

    def on_tabbed_content_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        if event.pane.id == "file_manager":
            self.query_one(FileManagerScreen).focus_active_panel()

    def on_unmount(self) -> None:
        self.manager.disconnect()
        self.manager.close_journal()

    def _on_channel_change(self, description: str) -> None:
        def show() -> None:
            try:
                self.query_one(DashboardScreen).set_channel(description)
            except Exception:
                pass
        if threading.get_ident() == self._thread_id:
            show()
        else:
            self.call_from_thread(show)

    def _on_state_change(self) -> None:
        def show() -> None:
            if not self.manager.connected:  # e.g. after Reboot the NAC over SSH
                try:
                    self.query_one(DashboardScreen).set_disconnected()
                except Exception:
                    pass
            for screen_type, method in ((DashboardScreen, "update_permanent_ssh"),
                                        (TasksScreen, "refresh_availability")):
                try:
                    getattr(self.query_one(screen_type), method)()
                except Exception:
                    pass
        if threading.get_ident() == self._thread_id:
            show()
        else:
            self.call_from_thread(show)

    def _on_manager_log(self, msg: str, level: str) -> None:
        # Forward to dashboard log
        try:
            dashboard = self.query_one(DashboardScreen)
            dashboard.add_log(msg, level)
        except Exception:
            pass

    def report_worker_error(self, worker: Worker) -> None:
        """Report a failed background worker instead of crashing the app."""
        error = worker.error
        if isinstance(error, (ConnectionError, SerialException, OSError)):
            msg = f"{worker.name}: connection to the NAC lost ({error}). Reconnect from the Dashboard."
            if self.manager.connected:
                self.manager.disconnect()
            try:
                self.query_one(DashboardScreen).set_disconnected()
            except Exception:
                pass
        else:
            msg = f"{worker.name} failed: {type(error).__name__}: {error}"
        self._on_manager_log(msg, "error")
        self.notify(msg, severity="error")

    def action_switch_tab(self, tab_id: str) -> None:
        # Drop focus first: if a field in the current tab keeps it, Textual
        # moves focus to a neighbour in that tab, which switches back to it.
        self.set_focus(None)
        tc = self.query_one(TabbedContent)
        tc.active = tab_id

    def action_refresh(self) -> None:
        try:
            dashboard = self.query_one(DashboardScreen)
            dashboard.refresh_info()
        except Exception:
            pass
