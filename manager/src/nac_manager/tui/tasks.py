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
from textual.widgets import Button, Checkbox, Collapsible, Input, Label, OptionList, RichLog, Select, Static
from textual.widgets.option_list import Option

from nac_manager import usbupdate as uu
from nac_manager.actions.registry import get_action_class
from nac_manager.actions.usbupdate import describe_package_release
from nac_manager.app import NACManager
from nac_manager.models import ActionStatus, DangerLevel
from nac_manager.tasks import TASKS, Task, coerce_values, context_defaults, get_task
from nac_manager.tui.package_picker import PackagePicker
from nac_manager.tui.task_navigation import APP_GROUPS, TASK_APP, TEXT, UPDATE_TASK, TaskText, search_text, sections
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
    AUTO_FOCUS = "#confirm-no"
    DEFAULT_CSS = """
    ConfirmScreen { align: center middle; }
    #confirm-box {
        width: 80; max-width: 100%; height: auto; padding: 1 2;
        border: thick $warning; background: $surface;
    }
    #confirm-buttons { height: auto; margin-top: 1; }
    #confirm-buttons Button { margin-right: 2; }
    """

    def __init__(self, message: str, action: str = "Run") -> None:
        super().__init__()
        self._message = message
        self._action = action

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-box"):
            yield Static(self._message)
            with Horizontal(id="confirm-buttons"):
                yield Button(self._action, id="confirm-yes", variant="warning")
                yield Button("Cancel", id="confirm-no")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "confirm-yes")

    def key_escape(self) -> None:
        self.dismiss(False)


class TasksScreen(WorkerErrorMixin, Horizontal):
    DEFAULT_CSS = """
    TasksScreen { height: 1fr; }
    #task-list-col { width: 42; height: 1fr; border-right: solid $primary-darken-2; }
    #task-search { height: 3; }
    #task-list { height: 1fr; border: none; }
    #task-main { width: 1fr; height: 1fr; padding: 0 1; }
    #task-detail { height: 2fr; scrollbar-size-vertical: 1; }
    #task-title { text-style: bold; color: $accent; }
    #task-desc { margin-bottom: 1; }
    #task-context { height: auto; color: $text-muted; margin-bottom: 1; }
    #task-preview { height: auto; margin-bottom: 1; }
    #task-app-actions { height: auto; }
    #task-app-actions Button { width: auto; min-width: 9; margin-right: 1; }
    #btn-task-back, #btn-task-updater { display: none; width: auto; min-width: 12; margin-bottom: 1; }
    .package-source-label { margin-bottom: 0; }
    .package-browse { width: auto; min-width: 11; margin-left: 1; }
    .package-path-error { height: auto; color: $error; }
    /* Form row styles live in the app CSS: app rules beat DEFAULT_CSS */
    #task-plan { margin-bottom: 1; }
    #task-buttons { height: auto; }
    #task-buttons Button { width: auto; min-width: 8; }
    #btn-task-stop { display: none; }
    #task-run-status { padding: 1 2; width: 1fr; }
    #task-output { display: none; height: 1fr; min-height: 6; border: solid $primary-darken-2; }
    """

    def __init__(self, manager: NACManager) -> None:
        super().__init__()
        self.manager = manager
        self._current: Task | None = None
        self._overview: str | None = None
        self._nav_id: str | None = None
        self._search = ""
        self._inventory: uu.Status | None = None
        self._inventory_runner: Any = None
        self._inventory_generation = 0
        self._inventory_loading = False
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
            yield Input(placeholder="Search tasks", id="task-search")
            options = self._options()
            listing = OptionList(*options, id="task-list")
            listing.highlighted = next(i for i, option in enumerate(options) if option.id == UPDATE_TASK)
            yield listing
        with Vertical(id="task-main"):
            with VerticalScroll(id="task-detail"):
                yield Static("Select a task", id="task-title")
                yield Static("", id="task-desc")
                yield Static("", id="task-context")
                yield Button("Back to app", id="btn-task-back")
                yield Button("Set up updater", id="btn-task-updater")
                yield Static("", id="task-values-source")
                yield Vertical(id="task-form")
                yield Static("", id="task-preview")
                yield Collapsible(Static("", id="task-description-full"), Static("", id="task-plan"),
                                  title="Technical details", id="task-technical")
            with Horizontal(id="task-buttons"):
                yield Button("Review changes", id="btn-task-run", variant="primary", disabled=True)
                yield Button("Stop", id="btn-task-stop", variant="error", disabled=True)
                yield Static("", id="task-run-status")
            yield RichLog(id="task-output", wrap=True, markup=True, max_lines=2000)

    def _unavailable(self, task: Task) -> str:
        return task.unavailable(self.manager.task_state())

    @staticmethod
    def _copy(task: Task) -> TaskText:
        return TEXT.get(task.id, TaskText(task.name, task.description, task.name))

    def _prompt(self, entry_id: str) -> Text:
        if entry_id.startswith("app-"):
            app = entry_id.removeprefix("app-")
            prompt = Text(f"  {uu.APP_NAMES[app]}")
            version = self._inventory.apps.get(app) if self._inventory else None
            if version == uu.MANAGER_VERSION:
                prompt.append(" · manager", style="dim")
            elif version:
                prompt.append(f" · v{version}", style="dim")
            return prompt
        task = get_task(entry_id)
        title = self._copy(task).title
        return Text(f"  {title} (n/a)", style="dim") if self._unavailable(task) else Text(f"  {title}")

    def _options(self) -> list[Option]:
        if self._search:
            words = self._search.casefold().split()
            matches = []
            for task in TASKS:
                description = search_text(task.id, task.name)
                if all(word in description for word in words):
                    matches.append(Option(self._prompt(task.id), id=task.id))
            return matches or [Option("No matching tasks", disabled=True)]
        options = []
        for section in sections([task.id for task in TASKS]):
            options.append(Option(Text(section.title, style="bold"), disabled=True))
            options.extend(Option(self._prompt(entry), id=entry) for entry in section.entries)
        return options

    def _refresh_prompts(self) -> None:
        listing = self.query_one("#task-list", OptionList)
        for option in listing.options:
            if option.id is not None:
                listing.replace_option_prompt(option.id, self._prompt(option.id))

    async def _rebuild_navigation(self) -> None:
        options = self._options()
        listing = self.query_one("#task-list", OptionList)
        selected = next((i for i, item in enumerate(options) if item.id and item.id == self._nav_id), None)
        if selected is None and not self._search:
            selected = next((i for i, item in enumerate(options) if item.id == UPDATE_TASK), None)
        if selected is None:
            selected = next((i for i, item in enumerate(options) if item.id), None)
        listing.clear_options().add_options(options)
        listing.highlighted = selected
        if selected is None:
            self._nav_id = None
            await self._show_overview(None)

    def refresh_availability(self) -> None:
        """The NAC's state changed (e.g. permanent SSH): update the list and form."""
        self._refresh_prompts()
        self._request_inventory()
        task = self._current
        if task and task.load_values and not self._loaded.get(task.id):
            self._start_loading(task)  # e.g. just connected: try again
        self._update_context()
        self._update_plan()

    def on_mount(self) -> None:
        self.call_after_refresh(self._initialize)

    async def _initialize(self) -> None:
        if self._current is None and self._overview is None and not self._search:
            self._nav_id = UPDATE_TASK
            await self._show_task(get_task(UPDATE_TASK))
        self._request_inventory()

    def _request_inventory(self, *, refresh: bool = False) -> None:
        runner = self.manager.runner if self.manager.connected else None
        if runner is self._inventory_runner and not refresh:
            return
        if runner is not self._inventory_runner:
            self._inventory = None
        self._inventory_runner = runner
        self._inventory_generation += 1
        self._inventory_loading = runner is not None
        self._refresh_prompts()
        self._update_context()
        if runner is not None:
            self._read_inventory(runner, self._inventory_generation)

    @work(thread=True, exit_on_error=False, group="task-inventory")
    def _read_inventory(self, runner: Any, generation: int) -> None:
        try:
            result = runner.run(uu.status_command(), timeout=8.0)
            inventory = uu.parse_status(result.stdout) if result.success else None
        except (OSError, RuntimeError):
            inventory = None
        self.app.call_from_thread(self._apply_inventory, generation, inventory)

    def _apply_inventory(self, generation: int, inventory: uu.Status | None) -> None:
        if generation != self._inventory_generation:
            return
        self._inventory_loading = False
        self._inventory = inventory
        self._refresh_prompts()
        self._update_context()
        self._update_plan()

    def _update_context(self) -> None:
        upgrade = False
        message = ""
        if self._overview:
            if self._inventory is None:
                message = self._inventory_message()
            elif self._overview == uu.ME and self._inventory.release_ready:
                message = self._app_version(self._overview) + " · ready for release bundles"
            else:
                message = self._app_version(self._overview)
        elif self._current and self._current.id == UPDATE_TASK:
            if not self.manager.connected or self.manager.channel != "ssh":
                message = "Connect over SSH from the Dashboard to apply updates."
            elif self._inventory is None:
                message = self._inventory_message()
            elif not self._inventory.release_ready:
                message = "Set up the USB updater once to apply release bundles."
                upgrade = True
            else:
                message = "Updater ready for releases"
        elif self._current and self._current.id == "enable_ssh":
            message = (f"Connected over {self.manager.channel.upper()}" if self.manager.connected
                       else "Connect the UART from the Dashboard to set up SSH.")
        context = self.query_one("#task-context", Static)
        context.update(escape(message))
        context.display = bool(message)
        self.query_one("#btn-task-updater", Button).display = upgrade

    def _inventory_message(self) -> str:
        if not self.manager.connected:
            return "Connect on the Dashboard to see installed versions."
        return "Checking installed versions…" if self._inventory_loading else "Installed versions are unavailable."

    def _app_version(self, app: str) -> str:
        assert self._inventory is not None
        version = self._inventory.apps.get(app)
        if version == uu.MANAGER_VERSION:
            return "Installed by the manager"
        return f"Installed version {version}" if version else "No installed version recorded"

    # --- Selecting a task and building its form ------------------------------

    async def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        entry = event.option.id
        if not entry or event.option_index != event.option_list.highlighted or entry == self._nav_id:
            return
        if event.option_list.get_option_at_index(event.option_index).id != entry:
            return
        self._nav_id = entry
        if entry.startswith("app-"):
            await self._show_overview(entry.removeprefix("app-"))
        else:
            await self._show_task(get_task(entry))

    async def _show_overview(self, app: str | None) -> None:
        self._current = None
        self._overview = app
        self._form_gen += 1
        self.query_one("#task-title", Static).update(escape(uu.APP_NAMES[app]) if app else "No matching tasks")
        for selector in ("#task-desc", "#task-values-source", "#task-preview"):
            self.query_one(selector, Static).update("")
        self.query_one("#btn-task-back", Button).display = False
        self.query_one("#btn-task-run", Button).display = False
        self.query_one("#task-technical", Collapsible).display = False
        form = self.query_one("#task-form", Vertical)
        await form.remove_children()
        if app:
            actions = []
            for task_id in APP_GROUPS[app]:
                task = get_task(task_id)
                suffix = task_id.rsplit("_", 1)[1]
                label = {"install": "Install", "settings": "Settings", "elm327": "ELM327 settings",
                         "remove": "Remove"}[suffix]
                actions.append(Button(label, id=f"open-task-{task_id}", disabled=bool(self._unavailable(task))))
            await form.mount(Horizontal(*actions, id="task-app-actions"))
        self._update_context()

    async def _show_task(self, task: Task) -> None:
        self._current = task
        self._overview = None
        self._form_gen += 1
        danger = task.danger()
        copy = self._copy(task)
        badge = "read-only" if task.read_only else f"risk: {danger.value}"
        self.query_one("#task-title", Static).update(
            f"{escape(copy.title)}  [{_DANGER_STYLE[danger]}]({badge})[/]"
        )
        self.query_one("#task-desc", Static).update(escape(copy.summary))
        self.query_one("#task-description-full", Static).update(escape(task.description))
        technical = self.query_one("#task-technical", Collapsible)
        technical.display = True
        technical.collapsed = True
        run = self.query_one("#btn-task-run", Button)
        run.label = copy.button
        run.display = True
        back = self.query_one("#btn-task-back", Button)
        back_to_update = task.id == "usbupdate_install" and self._nav_id == UPDATE_TASK
        app = TASK_APP.get(task.id)
        back.display = back_to_update or (app is not None and self._nav_id == f"app-{app}")
        back.label = "Back to update" if back_to_update else "Back to app"
        self._update_context()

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
            if p.presets and p.type != "bool":
                # Picking one fills the field above, which can still be edited freely.
                presets = Select([(f"{lab}  {v}", v) for v, lab in p.presets], prompt="Presets…",
                                 compact=True, id=f"preset-{wid}")
                presets.param_name = p.name  # type: ignore[attr-defined]
                spacer = Static("", classes="preset-spacer")
                spacer.styles.width = width
                rows.append(Horizontal(spacer, presets, classes="form-row"))
        form = self.query_one("#task-form", Vertical)
        await form.remove_children()
        if rows:
            await form.mount_all(rows)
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

    async def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "task-search":
            self._search = event.value.strip()
            await self._rebuild_navigation()
            return
        self._field_changed(event.input, event.value)

    def on_select_changed(self, event: Select.Changed) -> None:
        name = getattr(event.select, "param_name", None)
        if not name or event.select.id != f"preset-tp-{self._form_gen}-{name}" or not isinstance(event.value, str):
            return
        for field in self.query(f"#tp-{self._form_gen}-{name}"):
            if isinstance(field, Input):
                field.value = str(event.value)  # its Changed event updates the form values
                field.focus()

    async def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        self._field_changed(event.checkbox, event.value)

    def _field_changed(self, widget: Any, value: Any) -> None:
        name = getattr(widget, "param_name", None)
        if not self._current or not name or widget.id != f"tp-{self._form_gen}-{name}":
            return
        if value != widget.value:
            return  # A queued event can arrive after values from the NAC replace its value.
        raw = self._raw[self._current.id]
        if raw.get(name) == value:
            return
        if self._current.load_values:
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
                    err.display = bool(error) and error != "required"

        plan_widget = self.query_one("#task-plan", Static)
        preview_widget = self.query_one("#task-preview", Static)
        run_btn = self.query_one("#btn-task-run", Button)
        blocked = self._unavailable(task)
        if blocked:
            message = f"[yellow]Not available: {escape(blocked)}[/]"
            preview_widget.update(message)
            plan_widget.update(message)
            preview_widget.display = True
            run_btn.disabled = True
            return
        if errors:
            plan_widget.update("[yellow]Complete the highlighted fields to see the technical details.[/]")
            preview_widget.display = False
            run_btn.disabled = True
            return
        try:
            plans = task.plans(values, self.manager.runner)  # type: ignore[arg-type]
            preview = self._preview(task, values, plans)
        except Exception as e:  # a plan must never take the UI down
            message = f"[red]Cannot prepare the task: {escape(str(e))}[/]"
            preview_widget.update(message)
            plan_widget.update(message)
            preview_widget.display = True
            run_btn.disabled = True
            return

        lines: list[str] = []
        for i, (step, plan) in enumerate(plans, 1):
            lines.append(f"[bold]{i}. {escape(step.label)}[/]  [dim]{escape(plan.description)}[/]")
            lines += [f"   [dim]NAC $[/] {escape(c)}" for c in plan.nac_commands]
            lines += [f"   [dim]PC  >[/] {escape(c)}" for c in plan.host_commands]
            lines += [f"   [dim]undo:[/] {escape(c)}" for c in plan.undo_commands]
        plan_widget.update("\n".join(lines) or "[dim]Nothing to do.[/]")
        preview_widget.update(preview)
        preview_widget.display = bool(preview)
        run_btn.disabled = self._busy

    def _preview(self, task: Task, values: dict[str, Any], plans) -> str:
        lines = []
        if task.id == UPDATE_TASK:
            packages = uu.select_packages(values["source"])
            if packages[0].member and self._inventory is not None:
                lines.append(escape(describe_package_release(packages, self._inventory.apps)))
            elif packages[0].member:
                lines.append(f"[bold]NAC release {escape(packages[0].version)}[/]")
                lines.extend(escape(uu.APP_NAMES[p.app]) for p in packages)
            else:
                lines.append("[bold]Selected packages[/]")
                lines.extend(escape(p.name) for p in packages)
        elif len(plans) > 1:
            lines.extend(f"{i}. {escape(step.label)}" for i, (step, _) in enumerate(plans, 1))
        lines.extend(f"[yellow]{escape(warning)}[/]" for _, plan in plans for warning in plan.warnings)
        return "\n".join(lines)

    # --- Running -------------------------------------------------------------------

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id or ""
        if button_id.startswith("open-task-"):
            await self._show_task(get_task(button_id.removeprefix("open-task-")))
            return
        if button_id == "btn-task-updater":
            await self._show_task(get_task("usbupdate_install"))
            return
        if button_id == "btn-task-back":
            if self._nav_id == UPDATE_TASK:
                await self._show_task(get_task(UPDATE_TASK))
            elif self._nav_id and self._nav_id.startswith("app-"):
                await self._show_overview(self._nav_id.removeprefix("app-"))
            return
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
        if task.id == UPDATE_TASK and (not self.manager.connected or self.manager.channel != "ssh"):
            status.update("[yellow]Connect over SSH from the Dashboard first.[/]")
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
                f"[bold]{escape(self._copy(task).title)}[/]  [{_DANGER_STYLE[danger]}](risk: {danger.value})[/]\n\n"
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
        label = self._copy(task).button
        if task.id == UPDATE_TASK:
            source = Path(values["source"].strip('"')).name
            label = "Apply release" if uu.RELEASE_NAME.fullmatch(source) else "Apply packages"
            message += "\n\nApplying the update may restart services on the NAC."
        self.app.push_screen(ConfirmScreen(message, label),
                             lambda ok: self._start(task, values) if ok else None)

    def _set_package_path(self, field: Input, path: Path | None) -> None:
        if path is not None and field.is_mounted:
            field.value = str(path)
            self._field_changed(field, field.value)

    def _start(self, task: Task, values: dict[str, Any]) -> None:
        self._busy = True
        self._cancel = threading.Event()
        self.query_one("#btn-task-run", Button).disabled = True
        interactive = any(get_action_class(s.action_id).interactive for s in task.active_steps(values))
        stop = self.query_one("#btn-task-stop", Button)
        stop.disabled = not interactive
        stop.display = interactive
        self.query_one("#task-output", RichLog).display = True
        self.query_one("#task-run-status", Static).update(f"Running {escape(self._copy(task).title)}…")
        self._run_task(task, values)

    def _done(self, message: str) -> None:
        self._busy = False
        stop = self.query_one("#btn-task-stop", Button)
        stop.disabled = True
        stop.display = False
        self.query_one("#task-run-status", Static).update(message)
        self._update_plan()  # re-enables Run if the form is valid

    def _finish_run(self, task: Task, message: str) -> None:
        self._done(message)
        if task.id == UPDATE_TASK or task.id in TASK_APP:
            self._request_inventory(refresh=True)

    def _write(self, text: str) -> None:
        self.app.call_from_thread(self.query_one("#task-output", RichLog).write, text)

    @work(thread=True, exit_on_error=False, group="task-run")
    def _run_task(self, task: Task, values: dict[str, Any]) -> None:
        result = "[red]Failed[/]"
        try:
            self._write(f"[bold reverse] {escape(self._copy(task).title)} [/]")
            steps = task.active_steps(values)
            for i, step in enumerate(steps, 1):
                self._write(f"[bold]{i}/{len(steps)} {escape(step.label)}…[/]")
                params = step.params(values)
                interactive = get_action_class(step.action_id).interactive
                if interactive or step.action_id == UPDATE_TASK:
                    status = self.query_one("#task-run-status", Static)
                    params.update(
                        log=lambda m: self._write(escape(m)),
                        status=lambda m, s=status: self.app.call_from_thread(s.update, escape(m)),
                    )
                if interactive:
                    params["cancel"] = self._cancel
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
            self.app.call_from_thread(self._finish_run, task, result)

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
