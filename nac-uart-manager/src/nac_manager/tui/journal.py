"""Journal tab: view, undo, export operation history."""

from __future__ import annotations

import json

from rich.markup import escape
from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Button, DataTable, Input, RichLog, Static
from textual import work

from nac_manager.tui.worker_errors import WorkerErrorMixin
from nac_manager.app import NACManager


class JournalScreen(WorkerErrorMixin, VerticalScroll):
    def __init__(self, manager: NACManager) -> None:
        super().__init__()
        self.manager = manager

    def compose(self) -> ComposeResult:
        yield Static("Operation Journal", classes="section-title")

        with Horizontal():
            yield Button("Refresh", id="btn-journal-refresh", variant="primary")
            yield Button("Export JSON", id="btn-journal-export")
            yield Input(placeholder="Filter by action name", id="journal-filter")

        yield DataTable(id="journal-table", cursor_type="row")

        yield Static("Entry Details", classes="section-title")
        yield RichLog(id="journal-detail", wrap=True, markup=True, max_lines=500)

        with Horizontal():
            yield Button("Undo Selected", id="btn-journal-undo", variant="warning")
            yield Button("View Commands", id="btn-journal-commands")

    def on_mount(self) -> None:
        table = self.query_one("#journal-table", DataTable)
        table.add_columns("ID", "Time", "Action", "Status", "Duration", "Reversibility")
        self._refresh_table()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-journal-refresh":
            self._refresh_table()
        elif event.button.id == "btn-journal-export":
            self._export_journal()
        elif event.button.id == "btn-journal-undo":
            self._undo_selected()
        elif event.button.id == "btn-journal-commands":
            self._show_commands()

    def _refresh_table(self) -> None:
        table = self.query_one("#journal-table", DataTable)
        filter_text = self.query_one("#journal-filter", Input).value.strip()
        table.clear()
        try:
            entries = self.manager.journal.list_entries(
                limit=200,
                action_name=filter_text if filter_text else None,
            )
        except RuntimeError:
            return
        import datetime
        for e in entries:
            ts = datetime.datetime.fromtimestamp(e.timestamp).strftime("%Y-%m-%d %H:%M:%S")
            table.add_row(
                e.id, ts, e.action_name, e.status.value,
                f"{e.duration:.1f}s", e.reversibility.value,
            )

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        table = self.query_one("#journal-table", DataTable)
        row = table.get_row(event.row_key)
        entry_id = str(row[0])
        entry = self.manager.journal.get(entry_id)
        if not entry:
            return

        detail = self.query_one("#journal-detail", RichLog)
        detail.clear()
        detail.write(f"[bold]ID:[/] {entry.id}")
        detail.write(f"[bold]Action:[/] {entry.action_name}")
        detail.write(f"[bold]Status:[/] {entry.status.value}")
        detail.write(f"[bold]Parameters:[/] {json.dumps(entry.parameters, indent=2)}")
        if entry.error:
            detail.write(f"[red]Error:[/] {escape(str(entry.error))}")
        if entry.undo_plan:
            detail.write(f"[bold]Undo plan:[/] {escape(str(entry.undo_plan))}")
        if entry.resources:
            detail.write(f"[bold]Resources:[/] {json.dumps(entry.resources, indent=2)}")
        if entry.before_state:
            detail.write(f"[bold]Before state:[/] {json.dumps(entry.before_state, indent=2)[:500]}")
        if entry.after_state:
            detail.write(f"[bold]After state:[/]")
            for k, v in entry.after_state.items():
                text = str(v)[:300]
                detail.write(f"  {k}: {escape(str(text))}")
        if entry.substeps:
            detail.write(f"[bold]Substeps:[/]")
            for s in entry.substeps:
                detail.write(f"  {s.get('name', '?')}: {s.get('status', '?')}")

    @work(thread=True, exit_on_error=False)
    def _undo_selected(self) -> None:
        detail = self.query_one("#journal-detail", RichLog)
        table = self.query_one("#journal-table", DataTable)
        if table.cursor_row < 0:
            self.app.call_from_thread(detail.write, "[yellow]Select a journal entry first[/]")
            return

        row = table.get_row_at(table.cursor_row)
        entry_id = str(row[0])

        if not self.manager.connected:
            self.app.call_from_thread(detail.write, "[red]Not connected[/]")
            return

        self.app.call_from_thread(detail.write, f"[bold]Undoing {entry_id}...[/]")
        result = self.manager.undo_action(entry_id)
        if result:
            color = "green" if result.status.value == "undone" else "red"
            self.app.call_from_thread(detail.write, f"[{color}]Undo result: {result.status.value}[/]")
            if result.error:
                self.app.call_from_thread(detail.write, f"[red]{escape(str(result.error))}[/]")
        self.app.call_from_thread(self._refresh_table)

    def _show_commands(self) -> None:
        detail = self.query_one("#journal-detail", RichLog)
        table = self.query_one("#journal-table", DataTable)
        if table.cursor_row < 0:
            detail.write("[yellow]Select a journal entry first[/]")
            return

        row = table.get_row_at(table.cursor_row)
        entry_id = str(row[0])
        entry = self.manager.journal.get(entry_id)
        if not entry:
            return

        detail.clear()
        detail.write(f"[bold]Commands for {entry_id}:[/]")
        for cmd in entry.commands:
            detail.write(f"  $ {cmd.get('command', '?')}")
            detail.write(f"    exit: {cmd.get('exit_code', '?')}")

    def _export_journal(self) -> None:
        detail = self.query_one("#journal-detail", RichLog)
        data = self.manager.journal.export_json()
        export_path = "nac_journal_export.json"
        with open(export_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, default=str)
        detail.write(f"[green]Exported {len(data)} entries to {export_path}[/]")

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "journal-filter":
            self._refresh_table()
