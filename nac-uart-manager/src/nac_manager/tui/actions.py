"""Actions tab: browse, preview, and run registered actions."""

from __future__ import annotations

from rich.markup import escape
from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Button, DataTable, Input, RichLog, Static
from textual import work

from nac_manager.tui.worker_errors import WorkerErrorMixin
from nac_manager.actions.registry import get_action, list_actions
from nac_manager.app import NACManager


class ActionsScreen(WorkerErrorMixin, VerticalScroll):
    def __init__(self, manager: NACManager) -> None:
        super().__init__()
        self.manager = manager
        self._selected_action: str = ""
        self._action_params: dict = {}

    def compose(self) -> ComposeResult:
        with Horizontal():
            yield Input(placeholder="Search actions...", id="action-search")
            yield Button("Refresh", id="btn-refresh-actions")

        yield DataTable(id="action-table")
        yield Static("Select an action to see details", id="action-detail")

        yield Static("Parameters", classes="section-title")
        yield Input(placeholder="Parameters as key=value, space-separated", id="action-params-input")

        with Horizontal():
            yield Button("Preview Plan", id="btn-preview", variant="default")
            yield Button("Execute", id="btn-execute", variant="primary")

        yield RichLog(id="action-output", wrap=True, markup=True, max_lines=500)

    def on_mount(self) -> None:
        table = self.query_one("#action-table", DataTable)
        table.add_columns("ID", "Name", "Category", "Danger", "Reversibility")
        self._populate_table()

    def _populate_table(self, filter_text: str = "") -> None:
        table = self.query_one("#action-table", DataTable)
        table.clear()
        for a in list_actions():
            if filter_text and filter_text.lower() not in (a["id"] + a["name"] + a["category"]).lower():
                continue
            table.add_row(a["id"], a["name"], a["category"], a["danger"], a["reversibility"])

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "action-search":
            self._populate_table(event.value)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        table = self.query_one("#action-table", DataTable)
        row = table.get_row(event.row_key)
        action_id = str(row[0])
        self._selected_action = action_id
        detail = self.query_one("#action-detail", Static)

        if not self.manager.runner:
            detail.update(f"Selected: {action_id} (connect first to see parameters)")
            return

        action = get_action(action_id, self.manager.runner)
        params_str = "\n".join(
            f"  {p.name}: {p.description} ({p.type}, {'required' if p.required else f'default={p.default}'})"
            for p in action.params
        )
        detail.update(
            f"Action: {action.name}\n"
            f"Description: {action.description}\n"
            f"Danger: {action.danger.value} | Reversibility: {action.reversibility.value}\n"
            f"Parameters:\n{params_str or '  (none)'}"
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-refresh-actions":
            self._populate_table()
        elif event.button.id == "btn-preview":
            self._preview_action()
        elif event.button.id == "btn-execute":
            self._execute_action()

    def _parse_params(self) -> dict:
        text = self.query_one("#action-params-input", Input).value
        params = {}
        if not text.strip():
            return params
        for pair in text.split():
            if "=" in pair:
                k, v = pair.split("=", 1)
                params[k.strip()] = v.strip()
        return params

    def _preview_action(self) -> None:
        output = self.query_one("#action-output", RichLog)
        if not self._selected_action:
            output.write("[yellow]Select an action first[/]")
            return
        if not self.manager.runner:
            output.write("[red]Not connected[/]")
            return
        params = self._parse_params()
        plan = self.manager.plan_action(self._selected_action, **params)
        if plan:
            output.write("[bold]Plan Preview:[/]")
            if plan.description:
                output.write(f"  {plan.description}")
            if plan.nac_commands:
                output.write("[bold]NAC commands:[/]")
                for c in plan.nac_commands:
                    output.write(f"  {c}")
            if plan.host_commands:
                output.write("[bold]Host commands:[/]")
                for c in plan.host_commands:
                    output.write(f"  {c}")
            if plan.undo_commands:
                output.write("[bold]Undo commands:[/]")
                for c in plan.undo_commands:
                    output.write(f"  {c}")
            if plan.warnings:
                for w in plan.warnings:
                    output.write(f"[yellow]⚠ {w}[/]")

    @work(thread=True, exit_on_error=False)
    def _execute_action(self) -> None:
        output = self.query_one("#action-output", RichLog)
        if not self._selected_action:
            self.app.call_from_thread(output.write, "[yellow]Select an action first[/]")
            return
        if not self.manager.connected:
            self.app.call_from_thread(output.write, "[red]Not connected[/]")
            return

        params = self._parse_params()
        self.app.call_from_thread(output.write, f"[bold]Executing: {self._selected_action}...[/]")

        entry = self.manager.run_action(self._selected_action, **params)

        color = "green" if entry.status.value in ("verified",) else "red"
        self.app.call_from_thread(output.write, f"[{color}]Status: {entry.status.value}[/]")
        if entry.error:
            self.app.call_from_thread(output.write, f"[red]Error: {escape(str(entry.error))}[/]")
        if entry.after_state:
            for k, v in entry.after_state.items():
                text = str(v)
                if len(text) > 500:
                    text = text[:500] + "..."
                self.app.call_from_thread(output.write, f"[dim]{k}:[/] {escape(str(text))}")
        self.app.call_from_thread(output.write, f"[dim]Journal ID: {entry.id} | Duration: {entry.duration:.1f}s[/]")
