"""Dual-panel file manager: NAC (remote via UART) and local Windows."""

from __future__ import annotations

import os
import re
import stat
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal

from rich.markup import escape
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.events import Key
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Input, Label, RichLog, Static
from textual import work

from nac_manager.tui.worker_errors import WorkerErrorMixin
from nac_manager.app import NACManager
from nac_manager.shell.quoting import shell_quote
from nac_manager.tasks import context_defaults


@dataclass
class FileEntry:
    name: str
    is_dir: bool
    size: int = 0
    permissions: str = ""
    modified: str = ""
    owner: str = ""
    raw_line: str = ""

    @property
    def display_size(self) -> str:
        if self.is_dir:
            return "<DIR>"
        if self.size < 1024:
            return f"{self.size}"
        elif self.size < 1024 * 1024:
            return f"{self.size / 1024:.1f}K"
        elif self.size < 1024 * 1024 * 1024:
            return f"{self.size / (1024 * 1024):.1f}M"
        else:
            return f"{self.size / (1024 * 1024 * 1024):.1f}G"


_PERMS_RE = re.compile(r"^[-dlcbps][-rwxsStT]{9}[.+@]?$")

# Directories first, then everything else; each group in ls order. Runs in a
# subshell so the cd doesn't change the interactive shell's directory.
NAC_LIST_CMD = "(cd {path} && {{ ls -la | grep '^d'; ls -la | grep -v '^d'; true; }})"


def parse_ls_line(line: str) -> FileEntry | None:
    """Parse a single line of `ls -la` output into a FileEntry."""
    line = line.strip()
    if not line or line.startswith("total "):
        return None
    parts = line.split(None, 8)
    if not _PERMS_RE.match(parts[0]):
        return None  # error message or other non-listing output
    if len(parts) < 9:
        if len(parts) >= 2:
            return FileEntry(
                name=parts[-1],
                is_dir=parts[0].startswith("d"),
                permissions=parts[0],
                raw_line=line,
            )
        return None

    perms = parts[0]
    owner = parts[2]
    try:
        size = int(parts[4])
    except (ValueError, IndexError):
        size = 0
    date_str = f"{parts[5]} {parts[6]} {parts[7]}"
    name = parts[8]

    # Handle symlinks: "name -> target"
    if " -> " in name:
        name = name.split(" -> ")[0]

    is_dir = perms.startswith("d")

    return FileEntry(
        name=name,
        is_dir=is_dir,
        size=size,
        permissions=perms,
        modified=date_str,
        owner=owner,
        raw_line=line,
    )


def local_list_dir(path: str) -> list[FileEntry]:
    """List a local Windows directory, returning FileEntry objects."""
    entries: list[FileEntry] = []
    try:
        p = Path(path)
        for item in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
            try:
                st = item.stat()
                mod_time = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d")
                entries.append(FileEntry(
                    name=item.name,
                    is_dir=item.is_dir(),
                    size=st.st_size if not item.is_dir() else 0,
                    permissions="drwxr-xr-x" if item.is_dir() else "-rw-r--r--",
                    modified=mod_time,
                    owner="",
                ))
            except (PermissionError, OSError):
                entries.append(FileEntry(
                    name=item.name,
                    is_dir=False,
                    permissions="?---------",
                ))
    except (PermissionError, OSError):
        pass
    return entries


class FileViewerScreen(WorkerErrorMixin, ModalScreen):
    """Full-screen file viewer overlay. Press Esc to close."""

    BINDINGS = [
        Binding("escape", "close_viewer", "Close", show=True),
    ]

    CSS = """
    FileViewerScreen {
        align: center middle;
    }
    #viewer-container {
        width: 100%;
        height: 100%;
        background: $surface;
        border: solid $primary;
    }
    #viewer-title {
        text-style: bold;
        color: $accent;
        background: $surface-darken-1;
        padding: 0 1;
        height: 1;
    }
    #viewer-content {
        height: 1fr;
    }
    #viewer-footer {
        height: 1;
        background: $surface-darken-1;
        color: $text-muted;
        padding: 0 1;
    }
    """

    def __init__(self, title: str, content: str) -> None:
        super().__init__()
        self._title = title
        self._content = content

    def compose(self) -> ComposeResult:
        with Vertical(id="viewer-container"):
            yield Static(self._title, id="viewer-title")
            yield RichLog(id="viewer-content", wrap=True, markup=True)
            yield Static("Esc: Close  |  Up/Down: Scroll", id="viewer-footer")

    def on_mount(self) -> None:
        log = self.query_one("#viewer-content", RichLog)
        for i, line in enumerate(self._content.split("\n")):
            log.write(f"{i + 1:4d} │ {escape(str(line))}")

    def action_close_viewer(self) -> None:
        self.dismiss()


class PanelTable(DataTable):
    """DataTable that sends Home/End to the parent panel for vertical navigation."""

    def on_key(self, event: Key) -> None:
        if event.key in ("home", "end"):
            event.prevent_default()
            event.stop()
            if event.key == "home":
                self.move_cursor(row=0)
            else:
                self.move_cursor(row=self.row_count - 1)


class FilePanel(Vertical):
    """One side of the file manager — either NAC or Local."""

    BINDINGS = [
        Binding("enter", "open_selected", "Open", show=False),
        Binding("backspace", "go_up", "Go up", show=False),
    ]

    def __init__(
        self,
        panel_id: str,
        title: str,
        initial_path: str,
        side: Literal["nac", "local"],
        manager: NACManager,
    ) -> None:
        super().__init__(id=f"panel-{panel_id}")
        self.panel_id = panel_id
        self.panel_title = title
        self.current_path = initial_path
        self.side = side
        self.manager = manager
        self.entries: list[FileEntry] = []
        self._is_active = False
        self._listing_gen = 0  # bumped on every refresh; stale listings abort

    def compose(self) -> ComposeResult:
        yield Static(self.panel_title, classes="panel-title", id=f"title-{self.panel_id}")
        with Horizontal(classes="path-bar"):
            yield Input(value=self.current_path, id=f"path-{self.panel_id}")
            yield Button("Go", id=f"btn-go-{self.panel_id}", variant="primary")
        yield PanelTable(id=f"table-{self.panel_id}", cursor_type="row")

    def on_mount(self) -> None:
        table = self.query_one(f"#table-{self.panel_id}", PanelTable)
        table.add_column("Name", width=22)
        table.add_column("Size", width=6)
        table.add_column("Perms", width=10)
        table.add_column("Modified", width=10)
        self.refresh_listing()

    # --- Listing -------------------------------------------------------------
    # All table/entries mutations happen on the UI thread. Workers deliver
    # entries in batches tagged with the generation they were started for;
    # batches from a superseded listing are dropped (and the NAC listing is
    # interrupted so the serial line frees up quickly).

    def refresh_listing(self) -> None:
        self._listing_gen += 1
        gen = self._listing_gen
        table = self.query_one(f"#table-{self.panel_id}", DataTable)
        table.clear()
        self.current_path = self.query_one(f"#path-{self.panel_id}", Input).value.strip()

        if self.side == "nac" and not self.manager.runner:
            self.entries = [FileEntry(name="(not connected)", is_dir=False)]
            table.add_row("(not connected)", "", "", "")
            self._set_title()
            return

        self.entries = [FileEntry(name="..", is_dir=True)]
        table.add_row("..", "<UP>", "", "")
        table.loading = True
        self._set_title("loading…")
        if self.side == "local":
            self._list_local(gen, self.current_path)
        else:
            self._list_nac(gen, self.current_path)

    def _set_title(self, suffix: str = "") -> None:
        title = self.query_one(f"#title-{self.panel_id}", Static)
        title.update(f"{self.panel_title} — {escape(suffix)}" if suffix else self.panel_title)

    def _append_entries(self, gen: int, batch: list[FileEntry]) -> None:
        if gen != self._listing_gen:
            return
        table = self.query_one(f"#table-{self.panel_id}", DataTable)
        table.loading = False
        self.entries.extend(batch)
        table.add_rows(
            (f"/{e.name}" if e.is_dir else f" {e.name}", e.display_size, e.permissions[:10], e.modified)
            for e in batch
        )
        self._set_title(f"loading… {len(self.entries) - 1} entries")

    def _finish_listing(self, gen: int, error: str = "") -> None:
        if gen != self._listing_gen:
            return
        table = self.query_one(f"#table-{self.panel_id}", DataTable)
        table.loading = False
        if error:
            self.entries.append(FileEntry(name=f"(error: {error[:60]})", is_dir=False))
            table.add_row("(error)", "", "", "")
            self._set_title(f"error: {error[:60]}")
        else:
            self._set_title(f"{len(self.entries) - 1} entries")

    @work(thread=True, exit_on_error=False, group="listing-local")
    def _list_local(self, gen: int, path: str) -> None:
        entries = local_list_dir(path)
        self.app.call_from_thread(self._append_entries, gen, entries)
        self.app.call_from_thread(self._finish_listing, gen)

    @work(thread=True, exit_on_error=False, group="listing-nac")
    def _list_nac(self, gen: int, path: str) -> None:
        runner = self.manager.runner
        if not runner:
            self.app.call_from_thread(self._finish_listing, gen, "not connected")
            return
        other_output: list[str] = []

        def on_lines(lines: list[str]) -> bool:
            if gen != self._listing_gen:
                return False  # user navigated away: interrupt this listing
            batch = []
            for line in lines:
                entry = parse_ls_line(line)
                if entry is None:
                    if line.strip() and not line.startswith("total "):
                        other_output.append(line.strip())
                elif entry.name not in (".", ".."):
                    batch.append(entry)
            if batch:
                self.app.call_from_thread(self._append_entries, gen, batch)
            return True

        r = runner.run_streaming(NAC_LIST_CMD.format(path=shell_quote(path)), on_lines, idle_timeout=5.0)
        if gen != self._listing_gen:
            return
        if r.timed_out:
            error = "timed out"
        elif not r.success:
            error = other_output[-1] if other_output else f"exit code {r.exit_code}"
        else:
            error = ""
        self.app.call_from_thread(self._finish_listing, gen, error)

    def get_selected_entry(self) -> FileEntry | None:
        table = self.query_one(f"#table-{self.panel_id}", DataTable)
        if table.cursor_row < 0 or table.cursor_row >= len(self.entries):
            return None
        return self.entries[table.cursor_row]

    def navigate_to(self, path: str) -> None:
        self.current_path = path
        path_input = self.query_one(f"#path-{self.panel_id}", Input)
        path_input.value = path
        self.refresh_listing()

    def enter_selected(self) -> None:
        entry = self.get_selected_entry()
        if not entry:
            return
        if entry.name == "..":
            self._go_parent()
        elif entry.is_dir:
            if self.side == "local":
                new_path = str(Path(self.current_path) / entry.name)
            else:
                new_path = self.current_path.rstrip("/") + "/" + entry.name
            self.navigate_to(new_path)

    def _go_parent(self) -> None:
        if self.side == "local":
            parent = str(Path(self.current_path).parent)
        else:
            parts = self.current_path.rstrip("/").rsplit("/", 1)
            parent = parts[0] if len(parts) > 1 and parts[0] else "/"
        self.navigate_to(parent)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        self.enter_selected()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == f"btn-go-{self.panel_id}":
            path_input = self.query_one(f"#path-{self.panel_id}", Input)
            self.navigate_to(path_input.value.strip())

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == f"path-{self.panel_id}":
            self.navigate_to(event.value.strip())

    def focus_table(self) -> None:
        table = self.query_one(f"#table-{self.panel_id}", PanelTable)
        table.focus()


class FileManagerScreen(WorkerErrorMixin, VerticalScroll):
    """Dual-panel file manager screen — MC-style."""

    BINDINGS = [
        Binding("tab", "switch_panel", "Switch Panel", show=True),
        Binding("f5", "copy_file", "Copy", show=True),
        Binding("f7", "make_dir", "MkDir", show=True),
        Binding("f8", "delete_file", "Delete", show=True),
        Binding("f3", "view_file", "View", show=True),
    ]

    def __init__(self, manager: NACManager) -> None:
        super().__init__()
        self.manager = manager
        self._active_panel: Literal["nac", "local"] = "nac"

    def compose(self) -> ComposeResult:
        with Horizontal(id="fm-panels"):
            yield FilePanel(
                panel_id="nac",
                title="NAC (Remote)",
                initial_path="/",
                side="nac",
                manager=self.manager,
            )
            yield FilePanel(
                panel_id="local",
                title="Local (Windows)",
                initial_path=str(Path.home()),
                side="local",
                manager=self.manager,
            )

        with Horizontal(id="fm-buttons"):
            yield Button("F3 View", id="btn-fm-view")
            yield Button("F5 Copy →", id="btn-fm-copy", variant="primary")
            yield Button("F7 MkDir", id="btn-fm-mkdir")
            yield Button("F8 Delete", id="btn-fm-delete", variant="error")
            yield Button("Refresh", id="btn-fm-refresh", variant="default")

        yield Static("", id="fm-status")
        yield RichLog(id="fm-log", wrap=True, markup=True, max_lines=200)

    def focus_active_panel(self) -> None:
        """Focus the active panel's table. Call only when the Files tab is
        shown: focusing a widget makes TabbedContent switch to its tab."""
        self._get_active_panel().focus_table()

    def _get_active_panel(self) -> FilePanel:
        return self.query_one(f"#panel-{self._active_panel}", FilePanel)

    def _get_other_panel(self) -> FilePanel:
        other = "local" if self._active_panel == "nac" else "nac"
        return self.query_one(f"#panel-{other}", FilePanel)

    def action_switch_panel(self) -> None:
        self._active_panel = "local" if self._active_panel == "nac" else "nac"
        status = self.query_one("#fm-status", Static)
        status.update(f"Active: {self._active_panel.upper()} panel")
        copy_btn = self.query_one("#btn-fm-copy", Button)
        if self._active_panel == "nac":
            copy_btn.label = "F5 Copy →"
        else:
            copy_btn.label = "F5 Copy ←"
        self._get_active_panel().focus_table()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-fm-view":
            self.action_view_file()
        elif event.button.id == "btn-fm-copy":
            self.action_copy_file()
        elif event.button.id == "btn-fm-mkdir":
            self.action_make_dir()
        elif event.button.id == "btn-fm-delete":
            self.action_delete_file()
        elif event.button.id == "btn-fm-refresh":
            self.query_one("#panel-nac", FilePanel).refresh_listing()
            self.query_one("#panel-local", FilePanel).refresh_listing()

    def action_view_file(self) -> None:
        panel = self._get_active_panel()
        entry = panel.get_selected_entry()
        if not entry or entry.is_dir or entry.name == "..":
            return
        if panel.side == "local":
            self._view_local_file(panel.current_path, entry.name)
        else:
            self._view_nac_file(panel.current_path, entry.name)

    def _view_local_file(self, directory: str, name: str) -> None:
        full_path = Path(directory) / name
        try:
            content = full_path.read_text(encoding="utf-8", errors="replace")
        except Exception as e:
            content = f"(Cannot read file: {e})"
        self.app.push_screen(FileViewerScreen(str(full_path), content))

    @work(thread=True, exit_on_error=False)
    def _view_nac_file(self, directory: str, name: str) -> None:
        full_path = directory.rstrip("/") + "/" + name

        if not self.manager.runner:
            self.app.call_from_thread(
                self.app.push_screen,
                FileViewerScreen(full_path, "(Not connected to NAC)"),
            )
            return

        r = self.manager.runner.run(f"head -n 500 {shell_quote(full_path)}", timeout=15.0)
        if r.success:
            content = r.stdout
        else:
            r2 = self.manager.runner.run(
                f"hexdump -C {shell_quote(full_path)} | head -n 40", timeout=10.0,
            )
            if r2.success:
                content = "(binary file — hex dump)\n\n" + r2.stdout
            else:
                content = f"(Cannot read: {escape(str(r.stdout))})"

        self.app.call_from_thread(
            self.app.push_screen,
            FileViewerScreen(full_path, content),
        )

    def action_copy_file(self) -> None:
        """Copy file from active panel's side to the other side."""
        panel = self._get_active_panel()
        entry = panel.get_selected_entry()
        if not entry or entry.is_dir or entry.name in ("..", "(not connected)"):
            return
        other = self._get_other_panel()

        if panel.side == "local" and other.side == "nac":
            self._copy_local_to_nac(panel.current_path, entry.name, other.current_path)
        elif panel.side == "nac" and other.side == "local":
            self._copy_nac_to_local(panel.current_path, entry.name, other.current_path)

    @work(thread=True, exit_on_error=False)
    def _copy_local_to_nac(self, local_dir: str, name: str, remote_dir: str) -> None:
        """Transfer a local file to NAC via netcat."""
        log_widget = self.query_one("#fm-log", RichLog)
        status = self.query_one("#fm-status", Static)

        if not self.manager.connected:
            self.app.call_from_thread(log_widget.write, "[red]Not connected to NAC[/]")
            return

        local_path = Path(local_dir) / name
        ctx = context_defaults(self.manager.device_info)
        self.app.call_from_thread(status.update, f"Copying {name} → NAC:{remote_dir}...")
        self.app.call_from_thread(log_widget.write,
            f"[bold]Copying {name} ({local_path.stat().st_size:,} bytes) → NAC:{remote_dir}[/]")

        try:
            entry = self.manager.run_action("transfer_file", **{
                "local_path": str(local_path),
                "remote_dir": remote_dir,
                "remote_name": name,
                "nac_ip": ctx["nac_ip"],
                "source_ip": ctx["source_ip"],
                "port": "9001",
                "interface": ctx["interface"],
                "manage_firewall": True,
            })
            if entry.status.value == "verified":
                self.app.call_from_thread(log_widget.write, f"[green]Transfer complete: {name}[/]")
                self.app.call_from_thread(status.update, f"Copied {name} ✓")
                # Refresh NAC panel
                nac_panel = self.query_one("#panel-nac", FilePanel)
                self.app.call_from_thread(nac_panel.refresh_listing)
            else:
                self.app.call_from_thread(log_widget.write, f"[red]Transfer failed: {escape(str(entry.error))}[/]")
                self.app.call_from_thread(status.update, f"Copy failed: {escape(str(entry.error))}")
        except Exception as e:
            self.app.call_from_thread(log_widget.write, f"[red]Error: {e}[/]")
            self.app.call_from_thread(status.update, f"Error: {e}")

    @work(thread=True, exit_on_error=False)
    def _copy_nac_to_local(self, remote_dir: str, name: str, local_dir: str) -> None:
        """Download a file from the NAC: over the network (nc) when possible,
        otherwise over the serial line (much slower)."""
        log_widget = self.query_one("#fm-log", RichLog)
        status = self.query_one("#fm-status", Static)
        say = lambda m: self.app.call_from_thread(log_widget.write, m)  # noqa: E731
        show = lambda m: self.app.call_from_thread(status.update, m)  # noqa: E731

        if not self.manager.runner:
            say("[red]Not connected to NAC[/]")
            return

        remote_path = remote_dir.rstrip("/") + "/" + name
        local_path = Path(local_dir) / name
        say(f"[bold]Downloading {escape(remote_path)} → {escape(str(local_path))}[/]")

        ctx = context_defaults(self.manager.device_info)
        if ctx["nac_ip"] and ctx["source_ip"]:
            def on_progress(p) -> None:
                show(f"Downloading {name}: {p.percent:.0f}% ({p.sent_bytes:,}/{p.total_bytes:,})")

            entry = self.manager.run_action(
                "download_file", remote_path=remote_path, local_path=str(local_path),
                nac_ip=ctx["nac_ip"], source_ip=ctx["source_ip"], interface=ctx["interface"],
                port=9001, progress_cb=on_progress,
            )
            if entry.status.value == "verified":
                st = entry.after_state
                say(f"[green]Downloaded {st['size']:,} bytes over the network "
                    f"({st['rate_bps'] / 1024:,.0f} KB/s, SHA-256 {'verified' if st['verified'] else 'not checked'})[/]")
                self._download_done(name)
                return
            say(f"[yellow]Network download failed: {escape(str(entry.error))}; "
                f"falling back to the serial line (slow)[/]")
        else:
            say("[yellow]NAC or PC IP unknown; downloading over the serial line (slow)[/]")
        self._download_over_uart(remote_path, local_path, name)

    def _download_done(self, name: str) -> None:
        self.app.call_from_thread(self.query_one("#fm-status", Static).update, f"Downloaded {name} ✓")
        local_panel = self.query_one("#panel-local", FilePanel)
        self.app.call_from_thread(local_panel.refresh_listing)

    def _download_over_uart(self, remote_path: str, local_path: Path, name: str) -> None:
        import base64
        log_widget = self.query_one("#fm-log", RichLog)
        status = self.query_one("#fm-status", Static)
        say = lambda m: self.app.call_from_thread(log_widget.write, m)  # noqa: E731
        runner = self.manager.runner
        quoted = shell_quote(remote_path)

        r = runner.run(f"wc -c < {quoted}", timeout=5.0)
        try:
            file_size = int(r.stdout.strip())
        except ValueError:
            say("[red]Cannot stat remote file[/]")
            return

        block = 4096
        blocks_per_chunk = 12  # 48 KB per round trip
        collected = bytearray()
        offset_blocks = 0
        while len(collected) < file_size:
            r = runner.run(
                f"dd if={quoted} bs={block} skip={offset_blocks} count={blocks_per_chunk} 2>/dev/null | base64",
                timeout=60.0,
            )
            try:
                chunk = base64.b64decode(r.stdout.strip()) if r.success else b""
            except ValueError:
                chunk = b""
            if not chunk:
                say(f"[red]Serial download failed at {len(collected):,} bytes[/]")
                self.app.call_from_thread(status.update, "Download failed")
                return
            collected.extend(chunk)
            offset_blocks += blocks_per_chunk
            pct = len(collected) * 100 // file_size if file_size else 100
            self.app.call_from_thread(status.update,
                f"Downloading {name} (serial): {pct}% ({len(collected):,}/{file_size:,})")

        local_path.write_bytes(collected)
        say(f"[green]Downloaded {len(collected):,} bytes over the serial line[/]")
        self._download_done(name)


    @work(thread=True, exit_on_error=False)
    def action_make_dir(self) -> None:
        panel = self._get_active_panel()
        log_widget = self.query_one("#fm-log", RichLog)

        # Use the path input as directory name prompt
        # For now, create a "new_dir" and let user rename
        if panel.side == "local":
            new_path = Path(panel.current_path) / "new_folder"
            try:
                new_path.mkdir(exist_ok=True)
                self.app.call_from_thread(log_widget.write,
                    f"[green]Created: {new_path}[/]")
                self.app.call_from_thread(panel.refresh_listing)
            except Exception as e:
                self.app.call_from_thread(log_widget.write, f"[red]Error: {e}[/]")
        else:
            if not self.manager.runner:
                self.app.call_from_thread(log_widget.write, "[red]Not connected[/]")
                return
            new_path = panel.current_path.rstrip("/") + "/new_folder"
            r = self.manager.runner.run(f"mkdir -p {shell_quote(new_path)}", timeout=5.0)
            if r.success:
                self.app.call_from_thread(log_widget.write,
                    f"[green]Created: {new_path}[/]")
                self.app.call_from_thread(panel.refresh_listing)
            else:
                self.app.call_from_thread(log_widget.write,
                    f"[red]Failed: {escape(str(r.stdout))}[/]")

    @work(thread=True, exit_on_error=False)
    def action_delete_file(self) -> None:
        panel = self._get_active_panel()
        entry = panel.get_selected_entry()
        log_widget = self.query_one("#fm-log", RichLog)

        if not entry or entry.name in ("..", "(not connected)"):
            return

        if panel.side == "local":
            full_path = Path(panel.current_path) / entry.name
            try:
                if entry.is_dir:
                    import shutil
                    shutil.rmtree(full_path)
                else:
                    full_path.unlink()
                self.app.call_from_thread(log_widget.write,
                    f"[yellow]Deleted: {full_path}[/]")
                self.app.call_from_thread(panel.refresh_listing)
            except Exception as e:
                self.app.call_from_thread(log_widget.write, f"[red]Error: {e}[/]")
        else:
            if not self.manager.runner:
                self.app.call_from_thread(log_widget.write, "[red]Not connected[/]")
                return
            full_path = panel.current_path.rstrip("/") + "/" + entry.name
            # Safety check
            if full_path in ("/", "/bin", "/etc", "/lib", "/sbin", "/usr", "/var", "/dev", "/proc", "/sys"):
                self.app.call_from_thread(log_widget.write,
                    f"[red]Refusing to delete critical path: {full_path}[/]")
                return
            if entry.is_dir:
                r = self.manager.runner.run(f"rm -rf {shell_quote(full_path)}", timeout=10.0)
            else:
                r = self.manager.runner.run(f"rm {shell_quote(full_path)}", timeout=5.0)
            if r.success:
                self.app.call_from_thread(log_widget.write,
                    f"[yellow]Deleted: {full_path}[/]")
                self.app.call_from_thread(panel.refresh_listing)
            else:
                self.app.call_from_thread(log_widget.write,
                    f"[red]Failed: {escape(str(r.stdout))}[/]")
