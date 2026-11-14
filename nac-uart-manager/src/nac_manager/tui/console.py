"""Interactive serial console tab with history."""

from __future__ import annotations

from rich.markup import escape
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.widgets import Input, RichLog, Static
from textual import work

from nac_manager.tui.worker_errors import WorkerErrorMixin
from nac_manager.app import NACManager


class ConsoleScreen(WorkerErrorMixin, Vertical):
    def __init__(self, manager: NACManager) -> None:
        super().__init__()
        self.manager = manager
        self._history: list[str] = []
        self._history_idx = -1

    def compose(self) -> ComposeResult:
        yield Static(
            "Interactive UART console — commands typed here are sent directly. "
            "Programmatic commands from other tabs are not mixed in.",
            classes="section-title",
        )
        yield RichLog(id="console-output", wrap=True, markup=True, max_lines=2000)
        yield Input(placeholder="Type command and press Enter (Ctrl+C to interrupt)", id="console-input")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "console-input":
            return
        cmd = event.value.strip()
        event.input.value = ""
        if not cmd:
            return

        self._history.append(cmd)
        self._history_idx = -1

        log = self.query_one("#console-output", RichLog)
        log.write(f"[bold cyan]$ {cmd}[/]")

        if not self.manager.connected or not self.manager.runner:
            log.write("[red]Not connected[/]")
            return

        self._run_console_cmd(cmd)

    @work(thread=True, exit_on_error=False)
    def _run_console_cmd(self, cmd: str) -> None:
        log = self.query_one("#console-output", RichLog)
        runner = self.manager.runner
        if not runner:
            return

        r = runner.run(cmd, timeout=self.manager.config.timeouts.command_default)
        output = r.stdout if r.stdout else "(no output)"
        if r.timed_out:
            self.app.call_from_thread(log.write, f"[yellow]{escape(str(output))}\n[Timed out][/]")
        elif r.exit_code != 0:
            self.app.call_from_thread(log.write, f"[red]{escape(str(output))}\n[Exit code: {r.exit_code}][/]")
        else:
            self.app.call_from_thread(log.write, escape(output))

    def on_key(self, event) -> None:
        inp = self.query_one("#console-input", Input)
        if not inp.has_focus:
            return
        if event.key == "up" and self._history:
            if self._history_idx == -1:
                self._history_idx = len(self._history) - 1
            elif self._history_idx > 0:
                self._history_idx -= 1
            inp.value = self._history[self._history_idx]
            event.prevent_default()
        elif event.key == "down" and self._history:
            if self._history_idx >= 0:
                self._history_idx += 1
                if self._history_idx >= len(self._history):
                    self._history_idx = -1
                    inp.value = ""
                else:
                    inp.value = self._history[self._history_idx]
            event.prevent_default()
