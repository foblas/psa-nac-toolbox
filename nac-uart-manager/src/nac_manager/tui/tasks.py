"""Tasks tab: curated jobs with a generated form, live plan and results."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from rich.markup import escape
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Label, OptionList, RichLog, Static
from textual.widgets.option_list import Option

from nac_manager.actions.registry import get_action_class
from nac_manager.app import NACManager
from nac_manager.models import ActionStatus, DangerLevel
from nac_manager.tasks import TASKS, Task, coerce_values, context_defaults, get_task
from nac_manager.tui.package_picker import PackagePicker
from nac_manager.tui.worker_errors import WorkerErrorMixin

_DANGER_STYLE = {
    DangerLevel.SAFE: "green",
    DangerLevel.LOW: "cyan",
    DangerLevel.MEDIUM: "yellow",
    DangerLevel.HIGH: "red",
    DangerLevel.CRITICAL: "bold red",
}
_NEEDS_CONFIRM = (DangerLevel.MEDIUM, DangerLevel.HIGH, DangerLevel.CRITICAL)
# Width of the form's label column, in characters: its longest label, within these.
LABEL_MIN, LABEL_MAX = 20, 60
_OK_STATUSES = (ActionStatus.VERIFIED, ActionStatus.PARTIALLY_APPLIED)


class ConfirmScreen(ModalScreen[bool]):
    DEFAULT_CSS = """
    ConfirmScreen { align: center middle; }
    #confirm-box {
        width: 80; height: auto; padding: 1 2;
        border: thick $warning; background: $surface;
    }
    #confirm-buttons { height: auto; margin-top: 1; }
    #confirm-buttons Button { margin-right: 2; }
    """

    def __init__(self, message: str) -> None:
        super().__init__()
        self._message = message

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-box"):
            yield Static(self._message)
            with Horizontal(id="confirm-buttons"):
                yield Button("Run", id="confirm-yes", variant="warning")
                yield Button("Cancel", id="confirm-no")

    def on_mount(self) -> None:
        self.query_one("#confirm-no", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "confirm-yes")

    def key_escape(self) -> None:
        self.dismiss(False)


class TasksScreen(WorkerErrorMixin, Horizontal):
    DEFAULT_CSS = """
    TasksScreen { height: 1fr; }
    #task-list-col { width: 34; height: 1fr; border-right: solid $primary-darken-2; }
    #task-list { height: 1fr; border: none; }
    #task-main { width: 1fr; height: 1fr; padding: 0 1; }
    #task-detail { height: 2fr; scrollbar-size-vertical: 1; }
    #task-title { text-style: bold; color: $accent; }
    #task-desc { margin-bottom: 1; }
    .package-source-label { margin-bottom: 0; }
    .package-browse { width: auto; min-width: 11; margin-left: 1; }
    .package-path-error { height: auto; color: $error; }
    /* Form row styles live in the app CSS: app rules beat DEFAULT_CSS */
    #task-plan { margin-bottom: 1; }
    #task-buttons { height: auto; }
    #task-run-status { padding: 1 2; width: 1fr; }
    #task-output { height: 1fr; min-height: 6; border: solid $primary-darken-2; }
    """

    def __init__(self, manager: NACManager) -> None:
        super().__init__()
        self.manager = manager
        self._current: Task | None = None
        self._raw: dict[str, dict[str, Any]] = {}  # task id -> form values
        self._busy = False
        self._cancel = threading.Event()
        self._form_gen = 0
        # tasks with load_values: id -> the user edited the form since it was filled
        self._edited: dict[str, bool] = {}
        self._loaded: dict[str, bool] = {}  # id -> values were read from the NAC

    # --- Layout ----------------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Vertical(id="task-list-col"):
            yield Static("Tasks", classes="section-title")
            options: list[Option] = []
            category = None
            for t in TASKS:
                if t.category != category:
                    category = t.category
                    options.append(Option(Text(category, style="bold"), disabled=True))
                options.append(Option(self._prompt(t), id=t.id))
            yield OptionList(*options, id="task-list")
        with Vertical(id="task-main"):
            with VerticalScroll(id="task-detail"):
                yield Static("Select a task", id="task-title")
                yield Static("", id="task-desc")
                yield Static("", id="task-values-source")
                yield Vertical(id="task-form")
                yield Static("Plan", classes="section-title")
                yield Static("", id="task-plan")
            with Horizontal(id="task-buttons"):
                yield Button("Run", id="btn-task-run", variant="primary", disabled=True)
                yield Button("Stop", id="btn-task-stop", variant="error", disabled=True)
                yield Static("", id="task-run-status")
            yield RichLog(id="task-output", wrap=True, markup=True, max_lines=2000)

    def _unavailable(self, task: Task) -> str:
        return task.unavailable(self.manager.task_state())

    def _prompt(self, task: Task) -> Text | str:
        if self._unavailable(task):
            return Text(f"  {task.name} (n/a)", style="dim")
        return f"  {task.name}"

    def refresh_availability(self) -> None:
        """The NAC's state changed (e.g. permanent SSH): update the list and form."""
        option_list = self.query_one("#task-list", OptionList)
        for t in TASKS:
            option_list.replace_option_prompt(t.id, self._prompt(t))
        task = self._current
        if task and task.load_values and not self._loaded.get(task.id):
            self._start_loading(task)  # e.g. just connected: try again
        self._update_plan()

    def on_mount(self) -> None:
        option_list = self.query_one("#task-list", OptionList)
        first = next(i for i, o in enumerate(option_list.options) if not o.disabled)
        option_list.highlighted = first

    # --- Selecting a task and building its form ------------------------------

    async def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option.id:
            await self._show_task(get_task(event.option.id))

    async def _show_task(self, task: Task) -> None:
        self._current = task
        self._form_gen += 1
        danger = task.danger()
        badge = "read-only" if task.read_only else f"risk: {danger.value}"
        self.query_one("#task-title", Static).update(
            f"{escape(task.name)}  [{_DANGER_STYLE[danger]}]({badge})[/]"
        )
        self.query_one("#task-desc", Static).update(escape(task.description))

        saved = self._raw.setdefault(task.id, {})
        ctx = context_defaults(self.manager.device_info)
        rows = []
        texts = {p.name: p.description + (" *" if p.required and p.type != "bool" else "") for p in task.params}
        # One label column per form, as wide as its longest label (within limits);
        # a longer label wraps instead of being cut off.
        width = min(max((len(t) for t in texts.values()), default=0) + 2, LABEL_MAX)
        width = max(width, LABEL_MIN)
        for p in task.params:
            wid = f"tp-{self._form_gen}-{p.name}"
            if p.type == "bool":
                value = saved.get(p.name, p.default)
                field = Checkbox("", value=bool(value), id=wid)
            else:
                value = saved.get(p.name) or ctx.get(p.name) or ("" if p.default is None else str(p.default))
                field = Input(value=str(value), placeholder=p.description, id=wid)
            # escape(): descriptions like "[bridge] host" are text, not Rich markup
            label = Label(escape(texts[p.name]), classes="form-label")
            label.styles.width = width
            field.param_name = p.name  # type: ignore[attr-defined]
            saved[p.name] = value
            if p.type == "package_path":
                browse = Button("Browse…", id=f"browse-{wid}", classes="package-browse")
                rows.append(Horizontal(label, classes="form-row package-source-label"))
                rows.append(Horizontal(field, browse, classes="form-row"))
                error = Static("", classes="package-path-error", id=f"te-{wid}")
                error.styles.margin = (0, 0, 1, 1)
                error.display = False
                rows.append(error)
            else:
                rows.append(Horizontal(label, field, Static("", classes="form-error", id=f"te-{wid}"),
                                       classes="form-row"))
        form = self.query_one("#task-form", Vertical)
        await form.remove_children()
        if rows:
            await form.mount_all(rows)
        else:
            await form.mount(Static("[dim]No parameters.[/]"))
        self.query_one("#task-values-source", Static).update("")
        if task.load_values:
            self._start_loading(task)
        self._update_plan()

    # --- Current values from the NAC (Task.load_values) ---------------------------

    def _start_loading(self, task: Task) -> None:
        source = self.query_one("#task-values-source", Static)
        if self._edited.get(task.id):
            source.update("[dim]Values: your edits (not re-read from the NAC)[/]")
            return
        runner = self.manager.runner
        if runner is None or not self.manager.connected:
            source.update("[yellow]Values: defaults. Not connected, so the NAC's settings "
                          "couldn't be read.[/]")
            return
        source.update("[dim]Reading the current values from the NAC…[/]")
        self._load_values(task, self._form_gen, runner)

    @work(thread=True, exit_on_error=False, group="task-load")
    def _load_values(self, task: Task, gen: int, runner: Any) -> None:
        try:
            values, note = task.load_values(runner)  # type: ignore[misc]
            ok = True
        except Exception as e:  # reading must never take the UI down
            values, note, ok = None, f"couldn't read them from the NAC ({e}): showing the defaults", False
        self.app.call_from_thread(self._apply_loaded, task, gen, values, note, ok)

    def _apply_loaded(self, task: Task, gen: int, values: dict[str, Any] | None, note: str,
                      ok: bool) -> None:
        if gen != self._form_gen or self._current is not task:
            return  # another task (or a rebuilt form) is shown now
        self._loaded[task.id] = ok
        source = self.query_one("#task-values-source", Static)
        if self._edited.get(task.id):
            source.update("[dim]Values: your edits (not replaced by the NAC's)[/]")
            return
        if values:
            raw = self._raw[task.id]
            for name, value in values.items():
                for widget in self.query(f"#tp-{gen}-{name}"):
                    # raw first, so the Changed event that follows isn't taken as an edit
                    if isinstance(widget, Checkbox):
                        raw[name] = bool(value)
                        widget.value = bool(value)
                    elif isinstance(widget, Input):
                        raw[name] = str(value)
                        widget.value = str(value)
        style = "green" if values else "yellow"
        source.update(f"[{style}]Values: {escape(note)}[/]")
        self._update_plan()

    def on_input_changed(self, event: Input.Changed) -> None:
        self._field_changed(event.input, event.value)

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        self._field_changed(event.checkbox, event.value)

    def _field_changed(self, widget: Any, value: Any) -> None:
        name = getattr(widget, "param_name", None)
        if not self._current or not name or widget.id != f"tp-{self._form_gen}-{name}":
            return
        if value != widget.value:
            return  # A queued event can arrive after values from the NAC replace its value.
        raw = self._raw[self._current.id]
        if self._current.load_values and str(raw.get(name)) != str(value):
            self._edited[self._current.id] = True
        raw[name] = value
        self._update_plan()

    # --- Live plan ---------------------------------------------------------------

    def _update_plan(self) -> None:
        task = self._current
        if not task:
            return
        values, errors = coerce_values(task, self._raw[task.id])
        for p in task.params:
            for err in self.query(f"#te-tp-{self._form_gen}-{p.name}"):
                error = errors.get(p.name, "")
                err.update(escape(error))
                if p.type == "package_path":
                    err.display = bool(error)

        plan_widget = self.query_one("#task-plan", Static)
        run_btn = self.query_one("#btn-task-run", Button)
        blocked = self._unavailable(task)
        if blocked:
            plan_widget.update(f"[yellow]Not available: {escape(blocked)}[/]")
            run_btn.disabled = True
            return
        if errors:
            plan_widget.update("[yellow]Fill in the highlighted fields to see the plan.[/]")
            run_btn.disabled = True
            return
        try:
            plans = task.plans(values, self.manager.runner)  # type: ignore[arg-type]
        except Exception as e:  # a plan must never take the UI down
            plan_widget.update(f"[red]Cannot build plan: {escape(str(e))}[/]")
            run_btn.disabled = True
            return

        lines: list[str] = []
        for i, (step, plan) in enumerate(plans, 1):
            lines.append(f"[bold]{i}. {escape(step.label)}[/]  [dim]{escape(plan.description)}[/]")
            lines += [f"   [dim]NAC $[/] {escape(c)}" for c in plan.nac_commands]
            lines += [f"   [dim]PC  >[/] {escape(c)}" for c in plan.host_commands]
            lines += [f"   [dim]undo:[/] {escape(c)}" for c in plan.undo_commands]
            lines += [f"   [yellow]! {escape(w)}[/]" for w in plan.warnings]
        plan_widget.update("\n".join(lines) or "[dim]Nothing to do.[/]")
        run_btn.disabled = self._busy

    # --- Running -------------------------------------------------------------------

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id or ""
        if button_id.startswith("browse-tp-"):
            field = self.query_one(f"#{button_id.removeprefix('browse-')}", Input)
            self.app.push_screen(PackagePicker(field.value), lambda path: self._set_package_path(field, path))
            return
        if event.button.id == "btn-task-stop":
            self._cancel.set()
            event.button.disabled = True
            self.query_one("#task-run-status", Static).update("Stopping…")
            return
        if event.button.id != "btn-task-run" or not self._current or self._busy:
            return
        task = self._current
        status = self.query_one("#task-run-status", Static)
        blocked = self._unavailable(task)
        if blocked:
            status.update(f"[yellow]{escape(blocked)}[/]")
            return
        if task.needs_console() and not self.manager.connected:
            status.update("[red]Not connected. Connect on the Dashboard first.[/]")
            return
        values, errors = coerce_values(task, self._raw[task.id])
        if errors:
            return
        danger = task.danger(values)
        if danger in _NEEDS_CONFIRM:
            steps = "\n".join(f"  {i}. {s.label}" for i, s in enumerate(task.active_steps(values), 1))
            message = (
                f"[bold]{escape(task.name)}[/]  [{_DANGER_STYLE[danger]}](risk: {danger.value})[/]\n\n"
                f"{escape(steps)}"
            )
            if task.review and self.manager.runner is not None:
                self._busy = True
                event.button.disabled = True
                status.update("Checking installed apps…")
                self._review_task(task, self._form_gen, values, self.manager.runner, message)
            else:
                self._confirm(task, values, message)
        else:
            self._start(task, values)

    @work(thread=True, exit_on_error=False, group="task-review")
    def _review_task(self, task: Task, gen: int, values: dict[str, Any], runner: Any, message: str) -> None:
        try:
            review = task.review(values, runner) if task.review else ""
        except Exception as exc:
            self.app.call_from_thread(self._done, f"[red]{escape(str(exc))}[/]")
            return
        if review:
            message += f"\n\n{escape(review)}"
        self.app.call_from_thread(self._reviewed, task, gen, values, message)

    def _reviewed(self, task: Task, gen: int, values: dict[str, Any], message: str) -> None:
        self._done("")
        if self._current is task and self._form_gen == gen:
            self._confirm(task, values, message)

    def _confirm(self, task: Task, values: dict[str, Any], message: str) -> None:
        self.app.push_screen(ConfirmScreen(message + "\n\nRun these steps on the NAC?"),
                             lambda ok: self._start(task, values) if ok else None)

    def _set_package_path(self, field: Input, path: Path | None) -> None:
        if path is not None and field.is_mounted:
            field.value = str(path)

    def _start(self, task: Task, values: dict[str, Any]) -> None:
        self._busy = True
        self._cancel = threading.Event()
        self.query_one("#btn-task-run", Button).disabled = True
        self.query_one("#btn-task-stop", Button).disabled = not any(
            get_action_class(s.action_id).interactive for s in task.active_steps(values))
        self.query_one("#task-run-status", Static).update(f"Running {escape(task.name)}…")
        self._run_task(task, values)

    def _done(self, message: str) -> None:
        self._busy = False
        self.query_one("#btn-task-stop", Button).disabled = True
        self.query_one("#task-run-status", Static).update(message)
        self._update_plan()  # re-enables Run if the form is valid

    def _write(self, text: str) -> None:
        self.app.call_from_thread(self.query_one("#task-output", RichLog).write, text)

    @work(thread=True, exit_on_error=False, group="task-run")
    def _run_task(self, task: Task, values: dict[str, Any]) -> None:
        result = "[red]Failed[/]"
        try:
            self._write(f"[bold reverse] {escape(task.name)} [/]")
            steps = task.active_steps(values)
            for i, step in enumerate(steps, 1):
                self._write(f"[bold]{i}/{len(steps)} {escape(step.label)}…[/]")
                params = step.params(values)
                if get_action_class(step.action_id).interactive:
                    status = self.query_one("#task-run-status", Static)
                    params.update(
                        log=lambda m: self._write(escape(m)),
                        status=lambda m, s=status: self.app.call_from_thread(s.update, escape(m)),
                        cancel=self._cancel,
                    )
                entry = self.manager.run_action(step.action_id, **params)
                ok = entry.status in _OK_STATUSES
                color = "green" if entry.status == ActionStatus.VERIFIED else ("yellow" if ok else "red")
                for sub in entry.substeps:
                    self._write(f"   [dim]{escape(str(sub.get('name')))}: {escape(str(sub.get('status')))}[/]")
                self._write_state(entry.after_state)
                self._write(f"   [{color}]{entry.status.value}[/] [dim]({entry.duration:.1f}s, journal {entry.id})[/]")
                if entry.error:
                    self._write(f"   [red]{escape(str(entry.error))}[/]")
                if not ok:
                    if i < len(steps):
                        self._write("[red]Stopped: later steps were not run.[/]")
                    return
            hint = task.success_hint(values)
            if hint:
                self._write(f"[green]{escape(hint)}[/]")
            result = "[green]Done[/]"
            if task.load_values:
                self._edited.pop(task.id, None)  # the NAC has the form's values now
        finally:
            self._write("")
            self.app.call_from_thread(self._done, result)

    def _write_state(self, state: dict[str, Any] | None) -> None:
        for key, value in (state or {}).items():
            if isinstance(value, dict) and "output" in value:  # diagnostics
                self._write(f"[bold cyan]── {escape(key)}[/] [dim]$ {escape(str(value.get('command', '')))}[/]")
                self._write(escape(str(value["output"])) or "[dim](no output)[/]")
            elif isinstance(value, str) and "\n" in value:
                self._write(f"[bold cyan]── {escape(key)}[/]")
                self._write(escape(value))
            else:
                self._write(f"   {escape(key)}: {escape(str(value))}")
