"""Browser tab: edit the settings of the NAC's browser (Connected Apps),
its settings.ini on /Data.

A form per section (checkboxes, numbers, drop-downs, tick lists, with the
factory file's comments as help), or the whole file as text. Saving shows
the changed lines first, then stops the browser, writes the file and starts
the browser again. See nac_manager.brw_config.
"""

from __future__ import annotations

from dataclasses import dataclass

from rich.markup import escape
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (Button, Checkbox, Input, Label, OptionList, RichLog, Select,
                             SelectionList, Static, TextArea)
from textual.widgets.option_list import Option

from nac_manager import brw_config as bc
from nac_manager.app import NACManager
from nac_manager.models import ActionStatus
from nac_manager.tui.worker_errors import WorkerErrorMixin

_OK = (ActionStatus.VERIFIED, ActionStatus.PARTIALLY_APPLIED)


@dataclass
class _File:
    read: bc.ReadResult
    base: bc.IniDoc   # as on the NAC
    doc: bc.IniDoc    # with the edits


class SaveScreen(ModalScreen[bool]):
    """The changed lines; Save (True) or Cancel."""
    DEFAULT_CSS = """
    SaveScreen { align: center middle; }
    #save-box { width: 110; height: 80%; padding: 1 2; border: thick $warning; background: $surface; }
    #save-diff { height: 1fr; border: solid $primary-darken-2; }
    #save-buttons { height: auto; margin-top: 1; }
    #save-buttons Button { margin-right: 2; }
    """

    def __init__(self, title: str, lines: list[str]) -> None:
        super().__init__()
        self._title, self._lines = title, lines

    def compose(self) -> ComposeResult:
        with Vertical(id="save-box"):
            yield Static(self._title)
            yield RichLog(id="save-diff", wrap=False, markup=False)
            with Horizontal(id="save-buttons"):
                yield Button("Save and restart the browser", id="save-yes", variant="warning")
                yield Button("Cancel", id="save-no")

    def on_mount(self) -> None:
        log = self.query_one("#save-diff", RichLog)
        for line in self._lines:
            style = ("green" if line.startswith("+") and not line.startswith("+++") else
                     "red" if line.startswith("-") and not line.startswith("---") else
                     "cyan" if line.startswith("@@") else "dim")
            log.write(Text(line, style=style))
        self.query_one("#save-no", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "save-yes")

    def key_escape(self) -> None:
        self.dismiss(False)


class AskScreen(ModalScreen[bool]):
    DEFAULT_CSS = """
    AskScreen { align: center middle; }
    #ask-box { width: 80; height: auto; padding: 1 2; border: thick $warning; background: $surface; }
    #ask-buttons { height: auto; margin-top: 1; }
    #ask-buttons Button { margin-right: 2; }
    """

    def __init__(self, message: str, yes: str) -> None:
        super().__init__()
        self._message, self._yes = message, yes

    def compose(self) -> ComposeResult:
        with Vertical(id="ask-box"):
            yield Static(self._message)
            with Horizontal(id="ask-buttons"):
                yield Button(self._yes, id="ask-yes", variant="warning")
                yield Button("Cancel", id="ask-no")

    def on_mount(self) -> None:
        self.query_one("#ask-no", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "ask-yes")

    def key_escape(self) -> None:
        self.dismiss(False)


class BrowserConfigScreen(WorkerErrorMixin, Vertical):
    DEFAULT_CSS = """
    BrowserConfigScreen { height: 1fr; }
    #brw-file { width: auto; padding: 0 1; height: 3; content-align: left middle; text-style: bold; }
    #brw-status { width: 1fr; padding: 0 1; height: 3; content-align: left middle; }
    #brw-sections { width: 30; height: 1fr; border: none; border-right: solid $primary-darken-2; }
    #brw-form { width: 1fr; height: 1fr; padding: 0 1; }
    #brw-raw { width: 1fr; height: 1fr; display: none; }
    .brw-field { height: auto; margin-bottom: 1; }
    .brw-field > Select { width: 100%; }
    .brw-field > Input { height: 1; border: none; padding: 0 1; background: $boost; }
    .brw-field > Input:focus { background: $primary 30%; }
    .brw-field > SelectionList { height: auto; max-height: 16; border: none; }
    .brw-help { color: $text-muted; padding: 0 0 0 2; }
    .brw-bad { color: $error; padding: 0 0 0 2; display: none; }
    .brw-title { text-style: bold; color: $accent; margin-bottom: 1; }
    #brw-buttons { height: auto; }
    #brw-buttons > Button { margin-right: 1; }
    #brw-log { border: solid $primary-darken-2; }
    """

    def __init__(self, manager: NACManager) -> None:
        super().__init__()
        self.manager = manager
        self._file: _File | None = None
        self._section = bc.COMMON_TITLE
        self._gen = 0
        self._widgets: dict[str, bc.Entry] = {}  # widget id -> entry
        self._raw = False
        self._busy = False

    # --- layout ----------------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Horizontal(id="brw-top"):
            yield Static("Connected Apps: settings.ini", id="brw-file")
            yield Button("Read from NAC", id="btn-brw-read", variant="primary")
            yield Static("Not read yet", id="brw-status")
        with Horizontal(id="brw-body"):
            yield OptionList(id="brw-sections")
            yield VerticalScroll(id="brw-form")
            yield TextArea("", id="brw-raw", soft_wrap=False, show_line_numbers=True)
        with Horizontal(id="brw-buttons"):
            yield Button("Raw text", id="btn-brw-raw")
            yield Button("Review & save", id="btn-brw-save", variant="warning")
            yield Button("Undo my edits", id="btn-brw-revert")
            yield Button("Restore original", id="btn-brw-restore", variant="error")
            yield Button("Restart browser", id="btn-brw-restart")
        yield RichLog(id="brw-log", wrap=True, markup=True, max_lines=200)

    def on_mount(self) -> None:
        self._refresh_buttons()
        self._log(f"[dim]{escape(bc.SETTINGS)}: the settings the browser goes by. Help texts come "
                  f"from the factory file, {escape(bc.FACTORY)}.[/]")

    def on_show(self) -> None:
        if self._file is None and self.manager.connected and not self._busy:
            self._read()

    # --- helpers ----------------------------------------------------------------

    def _log(self, msg: str) -> None:
        self.query_one("#brw-log", RichLog).write(msg)

    def _edited_text(self) -> str:
        f = self._file
        if f is None:
            return ""
        return self.query_one("#brw-raw", TextArea).text if self._raw else f.doc.text

    def _refresh_buttons(self) -> None:
        f = self._file
        can_edit = f is not None and f.read.intact and not self._busy
        self.query_one("#btn-brw-save", Button).disabled = not can_edit
        self.query_one("#btn-brw-revert", Button).disabled = not can_edit
        self.query_one("#btn-brw-raw", Button).disabled = f is None
        self.query_one("#btn-brw-raw", Button).label = "Form" if self._raw else "Raw text"
        self.query_one("#btn-brw-restore", Button).disabled = not (can_edit and f.read.has_orig)
        self.query_one("#btn-brw-read", Button).disabled = self._busy
        self.query_one("#btn-brw-restart", Button).disabled = self._busy

    def _show_status(self) -> None:
        f = self._file
        st = self.query_one("#brw-status", Static)
        if f is None:
            st.update("Not read yet")
            return
        parts = [Text("browser running" if f.read.running else "browser not running",
                      style="green" if f.read.running else "yellow")]
        parts.append(Text("; changed by this tool (original kept)" if f.read.has_orig
                          else "; not changed by this tool", style="dim"))
        if bc.diff(f.base.text, self._edited_text()):
            parts.append(Text("; unsaved edits", style="bold yellow"))
        if not f.read.intact:
            parts.append(Text(f"; {f.read.error}", style="red"))
        st.update(Text.assemble(*parts))

    # --- sections and form -------------------------------------------------------

    def _fill_sections(self) -> None:
        f = self._file
        ol = self.query_one("#brw-sections", OptionList)
        ol.clear_options()
        if f is None:
            return
        names = [bc.COMMON_TITLE] + f.doc.sections()
        for s in names:
            changed = any(self._changed(e) for e in f.doc.in_section(s))
            ol.add_option(Option(Text(s + (" *" if changed else ""),
                                      style="bold yellow" if changed else ""), id=s))
        if self._section not in names:
            self._section = bc.COMMON_TITLE
        ol.highlighted = names.index(self._section)

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option_list.id == "brw-sections" and event.option.id and event.option.id != self._section:
            self._section = event.option.id
            self.call_after_refresh(self._build_form)

    def _changed(self, e: bc.Entry) -> bool:
        f = self._file
        b = f.base.get(*e.id) if f else None
        return b is not None and b.value != e.value

    def _label(self, e: bc.Entry) -> Text:
        name = e.key if self._section != bc.COMMON_TITLE else f"{e.key}  [{e.section}]"
        if self._changed(e):
            f = self._file
            was = f.base.get(*e.id).value if f else ""
            return Text.assemble((name, "bold yellow"), (f"   (was: {was or 'empty'})", "yellow"))
        return Text(name, style="bold")

    async def _build_form(self) -> None:
        form = self.query_one("#brw-form", VerticalScroll)
        await form.remove_children()
        self._gen += 1
        self._widgets = {}
        f = self._file
        if f is None:
            await form.mount(Static("Connect to the NAC and press Read from NAC."))
            return
        if not f.read.intact:
            await form.mount(Static(Text(f.read.error, style="red")))
        rows: list = [Static(self._section, classes="brw-title")]
        for i, e in enumerate(f.doc.in_section(self._section)):
            wid = f"brw-{self._gen}-{i}"
            self._widgets[wid] = e
            rows.append(self._field(wid, e, f.doc))
        await form.mount(*rows)
        form.scroll_home(animate=False)

    def _field(self, wid: str, e: bc.Entry, doc: bc.IniDoc) -> Vertical:
        parts: list = [Label(self._label(e), id=f"{wid}-label")]
        if e.kind == "bool":
            parts = [Horizontal(Checkbox(value=e.value == "true", id=wid),
                                Label(self._label(e), id=f"{wid}-label"), classes="form-row")]
        elif e.kind == "choice":
            opts = [(f"{v}  {lab}", v) for v, lab in e.choices]
            parts.append(Select(opts, value=e.value, allow_blank=False, id=wid))
        elif e.kind in ("set", "plugins"):
            current = bc.list_value(e)
            known = [c for c, _ in e.choices] if e.kind == "set" else doc.plugin_sections()
            items = current + [k for k in known if k not in current]
            parts.append(SelectionList[str](*[(k, k, k in current) for k in items], id=wid))
        else:
            parts.append(Input(value=e.value, id=wid,
                               placeholder="(empty)" if e.kind == "text" else e.kind))
        parts.append(Static("", classes="brw-bad", id=f"{wid}-bad"))
        if e.help:
            parts.append(Static(e.help, classes="brw-help"))
        return Vertical(*parts, classes="brw-field")

    def _apply(self, wid: str | None, value: str) -> None:
        f = self._file
        if wid is None or wid not in self._widgets or f is None:
            return
        e = self._widgets[wid]
        bad = self.query_one(f"#{wid}-bad", Static)
        problem = bc.check_value(e, value)
        bad.update(problem)
        bad.display = bool(problem)
        if problem:
            return
        if f.doc.set(e.section, e.key, value):
            self.query_one(f"#{wid}-label", Label).update(self._label(e))
            self._show_status()
            self._mark_section()

    def _mark_section(self) -> None:
        f = self._file
        ol = self.query_one("#brw-sections", OptionList)
        if f is None:
            return
        for i in range(ol.option_count):
            opt = ol.get_option_at_index(i)
            if opt.id:
                changed = any(self._changed(e) for e in f.doc.in_section(opt.id))
                ol.replace_option_prompt_at_index(
                    i, Text(opt.id + (" *" if changed else ""), style="bold yellow" if changed else ""))

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if event.checkbox.id and event.checkbox.id.startswith("brw-"):
            self._apply(event.checkbox.id, "true" if event.value else "false")

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id and event.input.id.startswith("brw-"):
            self._apply(event.input.id, event.value.strip())

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id and event.select.id.startswith("brw-") and isinstance(event.value, str):
            self._apply(event.select.id, event.value)

    def on_selection_list_selected_changed(self, event: SelectionList.SelectedChanged) -> None:
        sl = event.selection_list
        if not (sl.id and sl.id in self._widgets):
            return
        e = self._widgets[sl.id]
        chosen = set(sl.selected)
        old = bc.list_value(e)
        listed = [str(sl.get_option_at_index(i).value) for i in range(sl.option_count)]
        items = [x for x in old if x in chosen] + [x for x in listed if x in chosen and x not in old]
        self._apply(sl.id, bc.join_list(e, items))

    def _show_file(self) -> None:
        self._fill_sections()
        self.run_worker(self._build_form(), exclusive=True, group="brw-form")
        self._show_status()
        self._refresh_buttons()

    # --- raw text --------------------------------------------------------------------

    def _enter_raw(self) -> None:
        f = self._file
        if f is None:
            return
        ta = self.query_one("#brw-raw", TextArea)
        ta.load_text(f.doc.text)
        ta.display = True
        self.query_one("#brw-form").display = False
        self._raw = True
        ta.focus()

    def _leave_raw(self) -> None:
        """Back to the form: the text as edited becomes the document."""
        f = self._file
        if not self._raw:
            return
        self._raw = False
        self.query_one("#brw-raw", TextArea).display = False
        self.query_one("#brw-form").display = True
        if f is not None:
            f.doc = bc.IniDoc(self.query_one("#brw-raw", TextArea).text, f.base.help_from)

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        self._show_status()

    # --- buttons ---------------------------------------------------------------------

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-brw-read":
            self._ask_unsaved("Read settings.ini again? Your unsaved edits are lost.", "Read", self._read)
        elif bid == "btn-brw-raw":
            if self._raw:
                self._leave_raw()
                self._show_file()
            else:
                self._enter_raw()
            self._refresh_buttons()
        elif bid == "btn-brw-revert":
            f = self._file
            if f:
                self._leave_raw()
                f.doc = bc.IniDoc(f.base.text, f.base.help_from)
                self._show_file()
        elif bid == "btn-brw-save":
            self._review()
        elif bid == "btn-brw-restore":
            self.app.push_screen(AskScreen(
                f"Put back settings.ini as it was before this tool first changed it "
                f"({bc.NAME}.orig)? The browser is restarted; the page open now is gone.", "Restore"),
                lambda ok: self._restore() if ok else None)
        elif bid == "btn-brw-restart":
            self.app.push_screen(AskScreen(
                "Restart Connected Apps and its browser engine? The page that is open now is gone "
                "afterwards.", "Restart"), lambda ok: self._restart() if ok else None)

    def _ask_unsaved(self, message: str, yes: str, then) -> None:
        f = self._file
        if f is not None and bc.diff(f.base.text, self._edited_text()):
            self.app.push_screen(AskScreen(message, yes), lambda ok: then() if ok else None)
        else:
            then()

    def _review(self) -> None:
        f = self._file
        if f is None:
            return
        text = self._edited_text()
        lines = bc.diff(f.base.text, text)
        if not lines:
            self.app.notify("Nothing changed")
            return
        if problem := bc.check_doc(bc.IniDoc(text)):
            self.app.notify(problem, severity="error", timeout=15)
            return
        changed = sum(1 for x in lines if x.startswith("+") and not x.startswith("+++"))
        title = (f"Save {changed} changed line(s) to {bc.SETTINGS}?\nThe browser is stopped, the file "
                 "written and the browser started again (about 10 s); the page open now is gone."
                 + ("" if f.read.has_orig else f"\nThe file as it is now is kept as {bc.NAME}.orig."))
        self.app.push_screen(SaveScreen(title, lines), lambda ok: self._save(text) if ok else None)

    # --- NAC work (threads) -------------------------------------------------------------

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._refresh_buttons()

    @work(thread=True, exit_on_error=False, group="brw-nac")
    def _read(self) -> None:
        runner = self.manager.runner
        if runner is None or not self.manager.connected:
            self.app.call_from_thread(self._log, "[yellow]Not connected[/]")
            return
        self.app.call_from_thread(self._set_busy, True)
        self.app.call_from_thread(self.query_one("#brw-status", Static).update, "Reading settings.ini...")
        try:
            r = bc.parse_read(runner.run(bc.read_command(), timeout=60.0).stdout)
        finally:
            self.app.call_from_thread(self._set_busy, False)

        def done() -> None:
            if r.error and not r.text:
                self._log(f"[red]{escape(r.error)}[/]")
                self._show_status()
                return
            base = r.doc()
            self._file = _File(r, base, bc.IniDoc(r.text, base.help_from))
            self._log(f"Read settings.ini ({len(r.text)} bytes)"
                      + ("" if r.intact else f" [red]{escape(r.error)}[/]"))
            self._show_file()
        self.app.call_from_thread(done)

    def _report(self, entry, what: str) -> None:
        if entry.status == ActionStatus.VERIFIED:
            msg = f"[green]{what}; the browser is running again[/]"
        elif entry.status in _OK:
            msg = f"[yellow]{escape(entry.error)}[/]"
        else:
            msg = f"[red]{escape(entry.error)}[/]"
        self.app.call_from_thread(self._log, msg)

    @work(thread=True, exit_on_error=False, group="brw-nac")
    def _save(self, text: str) -> None:
        f = self._file
        if f is None:
            return
        self.app.call_from_thread(self._set_busy, True)
        self.app.call_from_thread(self._log, "Saving: stopping the browser, writing, starting it again...")
        try:
            entry = self.manager.run_action("brw_settings_save", content=text, base_sha=f.read.sha)
            self._report(entry, "Saved")
        finally:
            self.app.call_from_thread(self._set_busy, False)
        self.app.call_from_thread(self._after_write)

    def _after_write(self) -> None:
        self._leave_raw()
        self._file = None
        self._read()

    @work(thread=True, exit_on_error=False, group="brw-nac")
    def _restore(self) -> None:
        self.app.call_from_thread(self._set_busy, True)
        self.app.call_from_thread(self._log, "Restoring settings.ini.orig, restarting the browser...")
        try:
            self._report(self.manager.run_action("brw_settings_restore"), "Original restored")
        finally:
            self.app.call_from_thread(self._set_busy, False)
        self.app.call_from_thread(self._after_write)

    @work(thread=True, exit_on_error=False, group="brw-nac")
    def _restart(self) -> None:
        self.app.call_from_thread(self._set_busy, True)
        self.app.call_from_thread(self._log, "Restarting the browser (up to a minute)...")
        try:
            self._report(self.manager.run_action("browser_restart"), "Restarted")
        finally:
            self.app.call_from_thread(self._set_busy, False)
