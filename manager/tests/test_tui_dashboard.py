"""The Dashboard and Tasks tab come up, and react to the NAC's state."""

from __future__ import annotations

import textwrap

from nac_manager.config import AppConfig
from nac_manager.permanent_ssh import PermanentSshStatus
from nac_manager.tasks import get_task
from tests.conftest import settle


async def test_dashboard_has_ssh_connect_and_tasks_follow_permanent_ssh(tmp_path, monkeypatch):
    import nac_manager.tui.dashboard as dash
    from nac_manager.tui.app import NACManagerApp
    from textual.widgets import Button, Input, OptionList, Static

    monkeypatch.setattr(dash, "get_last_ssh", lambda: ("192.168.100.29", 2222))
    cfg = AppConfig()
    cfg.journal.path = str(tmp_path / "j.db")
    app = NACManagerApp(cfg)
    async with app.run_test(size=(160, 50)) as pilot:
        assert app.query_one("#ssh-host-input", Input).value == "192.168.100.29"
        assert app.query_one("#ssh-port-input", Input).value == "2222"
        assert not app.query_one("#btn-connect-ssh", Button).disabled

        # Permanent SSH found on the NAC: shown on the Dashboard, Enable SSH access blocked
        app.manager._permanent_ssh = PermanentSshStatus(installed=True, hook=True, port=2222)
        app._on_state_change()
        await pilot.pause()
        assert "enabled, port 2222" in str(app.query_one("#pssh-status", Static).render())
        options = app.query_one("#task-list", OptionList)
        prompt = options.get_option("enable_ssh").prompt
        assert "(n/a)" in str(prompt)
        tasks = app.query_one("TasksScreen")
        await tasks._show_task(get_task("enable_ssh"))
        await pilot.pause()
        assert "Not available" in str(app.query_one("#task-plan", Static).render())
        assert app.query_one("#btn-task-run", Button).disabled


async def test_task_form_labels_are_shown_in_full(tmp_path):
    """Labels are plain text ("[bridge]" isn't markup) and are neither cut off
    nor squeezed: the column fits the longest label, a very long one wraps."""
    from nac_manager.tasks import TASKS
    from nac_manager.tui.app import NACManagerApp
    from nac_manager.tui.tasks import LABEL_MAX
    from textual.widgets import Label, TabbedContent

    cfg = AppConfig()
    cfg.journal.path = str(tmp_path / "j.db")
    app = NACManagerApp(cfg)
    async with app.run_test(size=(160, 50)) as pilot:
        app.query_one(TabbedContent).active = "tasks"  # laid out only when visible
        await pilot.pause()
        tasks = app.query_one("TasksScreen")
        for task in TASKS:
            if not task.params:
                continue
            await tasks._show_task(task)
            await pilot.pause(0.1)
            labels = list(app.query_one("#task-form").query(Label))
            assert len(labels) == len(task.params), task.id
            for p, label in zip(task.params, labels):
                text = str(label.render())
                assert text.startswith(p.description), (task.id, text)
                width, height = label.size
                assert 0 < width <= LABEL_MAX, (task.id, p.name, width)
                # size is the content area (without the padding): it must hold the whole text
                lines = textwrap.wrap(text, width) or [""]
                assert height >= len(lines), (task.id, p.name, text, label.size)
        from nac_manager.actions.base import ActionParam
        from nac_manager.tasks import Task
        brackets = Task(id="t", name="t", category="Custom", description="",
                        params=[ActionParam("x", "Address (empty: [bridge] host in config.toml)", required=False)],
                        steps=[])
        await tasks._show_task(brackets)
        await pilot.pause()
        text = " ".join(str(label.render()) for label in app.query_one("#task-form").query(Label))
        assert "[bridge] host in config.toml" in text


async def test_package_task_browses_for_a_file_or_folder(tmp_path, monkeypatch):
    from nac_manager.tui import package_picker
    from nac_manager.tui.app import NACManagerApp
    from textual.widgets import Button, Input, OptionList, Static, TabbedContent

    dist = tmp_path / "dist"
    release = dist / "NAC settings"
    release.mkdir(parents=True)
    turns = release / "nac-update-aanav-1.tar.gz"
    appservice = release / "nac-update-appserver-3.tar.gz"
    for path in (turns, appservice, release / "nac-remove-aanav.txt"):
        path.touch()
    monkeypatch.setattr(package_picker, "PACKAGE_BUILD_DIR", dist)

    cfg = AppConfig()
    cfg.journal.path = str(tmp_path / "j.db")
    app = NACManagerApp(cfg)
    async with app.run_test(size=(80, 30)) as pilot:
        app.query_one(TabbedContent).active = "tasks"
        await pilot.pause()
        tasks = app.query_one("TasksScreen")
        await tasks._show_task(get_task("usbupdate_packages"))
        await pilot.pause()
        field_id = f"tp-{tasks._form_gen}-source"
        browse = f"#browse-{field_id}"
        field = app.query_one(f"#{field_id}", Input)

        await pilot.click(browse)
        await pilot.pause()
        picker = app.screen
        assert isinstance(picker, package_picker.PackagePicker)
        listing = picker.query_one("#package-picker-list", OptionList)
        assert str(listing.get_option_at_index(0).prompt) == "NAC settings/"
        await pilot.press("enter")
        assert [str(option.prompt) for option in listing.options] == [turns.name, appservice.name]
        await pilot.press("enter")
        assert field.value == str(turns)
        assert not app.query_one("#btn-task-run", Button).disabled
        plan = app.query_one("#task-plan", Static)
        assert turns.name in str(plan.render()) and appservice.name not in str(plan.render())

        await pilot.click(browse)
        await pilot.pause()
        assert await pilot.click("#package-picker-up")
        assert str(app.screen.query_one("#package-picker-location", Static).render()) == str(dist)
        await pilot.press("enter")
        await pilot.click("#package-picker-folder")
        assert field.value == str(release)
        assert turns.name in str(plan.render()) and appservice.name in str(plan.render())

        await pilot.click(browse)
        await pilot.pause()
        await pilot.press("escape")
        assert field.value == str(release)


class _FakeNac:
    """Stands in for the HybridRunner: SSH up, a topswipe.conf on the NAC."""
    channel = "ssh"
    uart = None
    ssh_target = "192.168.100.29:2222"

    def __init__(self, conf: str | None) -> None:
        self.conf = conf

    def run(self, command, timeout=10.0):
        from nac_manager.models import CommandResult
        out = ""
        if "TS_CONF" in command:
            out = "TS_NO_CONF" if self.conf is None else "TS_CONF\n" + self.conf
        return CommandResult(command=command, exit_code=0, stdout=out)

    def describe(self):
        return "SSH " + self.ssh_target

    def close(self):
        pass


async def test_tasks_groups_installed_apps_and_lists_every_task(tmp_path):
    from nac_manager import usbupdate as uu
    from nac_manager.models import CommandResult
    from nac_manager.tui.app import NACManagerApp
    from textual.widgets import Button, Collapsible, Input, OptionList, Static, TabbedContent

    class Nac(_FakeNac):
        def run(self, command, timeout=10.0):
            if command == uu.status_command():
                return CommandResult(command, 0, "UU_MANAGER_READY\nUU_APP=topswipe 5\nUU_APP=usbupdate 4\n")
            return super().run(command, timeout)

    cfg = AppConfig()
    cfg.journal.path = str(tmp_path / "j.db")
    app = NACManagerApp(cfg)
    async with app.run_test(size=(120, 35)) as pilot:
        app.query_one(TabbedContent).active = "tasks"
        app.manager._runner = Nac("STEP_PX=80\n")
        app._on_state_change()
        listing = app.query_one("#task-list", OptionList)
        title = app.query_one("#task-title", Static)
        context = app.query_one("#task-context", Static)
        for _ in range(50):
            if "Update NAC apps" in str(title.render()) and "v5" in str(listing.get_option("app-topswipe").prompt):
                break
            await pilot.pause(0.02)
        assert "Update NAC apps" in str(title.render())
        assert "v5" in str(listing.get_option("app-topswipe").prompt)
        # Every task is in the list, without a switch: directly or as an app's button
        from nac_manager.tasks import TASKS
        from nac_manager.tui.task_navigation import TASK_APP
        shown = {option.id for option in listing.options}
        assert {t.id for t in TASKS if t.id not in TASK_APP} <= shown
        assert {f"app-{app}" for app in TASK_APP.values()} <= shown
        assert app.query_one("#btn-task-updater", Button).display
        await pilot.pause()
        assert await pilot.click("#btn-task-updater")
        assert "Set up the USB updater" in str(title.render())
        assert await pilot.click("#btn-task-back")
        assert "Update NAC apps" in str(title.render())

        listing.highlighted = listing.get_option_index("app-topswipe")
        await settle(pilot, lambda: str(context.render()) == "Installed version 5")
        assert str(title.render()) == "Swipe volume"
        assert str(context.render()) == "Installed version 5"
        actions = app.query_one("#task-app-actions").query(Button)
        assert [str(button.label) for button in actions] == ["Install", "Settings", "Remove"]
        assert await pilot.click("#open-task-topswipe_settings")
        assert "Configure Swipe volume" in str(title.render())
        assert str(app.query_one("#btn-task-run", Button).label) == "Save settings"
        assert app.query_one("#task-technical", Collapsible).collapsed
        assert await pilot.click("#btn-task-back")
        assert str(title.render()) == "Swipe volume"

        search = app.query_one("#task-search", Input)
        search.value = "reboot"
        await pilot.pause()
        assert "reboot" in [option.id for option in listing.options]
        search.value = "this task does not exist"
        await pilot.pause()
        assert str(title.render()) == "No matching tasks"
        assert not app.query_one("#btn-task-run", Button).display
        search.value = ""
        await pilot.pause()
        assert "Update NAC apps" in str(title.render())
        assert "reboot" in [option.id for option in listing.options]


async def test_release_picker_reviews_changes_and_shows_progress(tmp_path, monkeypatch):
    import io
    import tarfile
    from threading import Event

    from nac_manager import usbupdate as uu
    from nac_manager.models import CommandResult
    from nac_manager.tui import package_picker
    from nac_manager.tui.app import NACManagerApp
    from nac_manager.tui.tasks import ConfirmScreen
    from textual.widgets import Button, OptionList, RichLog, Static, TabbedContent

    release = tmp_path / "nac-release-5.tar.gz"
    with tarfile.open(release, "w:gz") as archive:
        version = tarfile.TarInfo("RELEASE")
        version.size = 2
        archive.addfile(version, io.BytesIO(b"5\n"))
        for app in uu.APPS:
            archive.addfile(tarfile.TarInfo(f"nac-update-{app}-5.tar.gz"))
    monkeypatch.setattr(package_picker, "PACKAGE_BUILD_DIR", tmp_path)
    installed = Event()

    class Nac(_FakeNac):
        def upload(self, path, data):
            return data == release.read_bytes()

        def run(self, command, timeout=10.0):
            if "COPY=written" in command:
                return CommandResult(command, 0, "COPY=written")
            if uu.RESULT_NAME in command:
                result = "\n".join(("topswipe: installed 5", "usbupdate: 5 is already installed",
                                    *(f"{app}: installed 5" for app in ("aanav", "aawifi", "aafs", "appserver",
                                                                          "speedlimit"))))
                return CommandResult(command, 0, result if installed.is_set() else "")
            return CommandResult(command, 0, "UU_MANAGER_READY\nUU_RELEASE_READY\nUU_APP=topswipe 4\nUU_APP=usbupdate 5\n")

    cfg = AppConfig()
    cfg.journal.path = str(tmp_path / "j.db")
    app = NACManagerApp(cfg)
    async with app.run_test(size=(120, 35)) as pilot:
        app.manager._runner = Nac(None)
        app.query_one(TabbedContent).active = "tasks"
        await pilot.pause()
        tasks = app.query_one("TasksScreen")
        await tasks._show_task(get_task("usbupdate_packages"))
        await pilot.pause()
        await pilot.click(f"#browse-tp-{tasks._form_gen}-source")
        await pilot.pause()
        listing = app.screen.query_one("#package-picker-list", OptionList)
        assert release.name in [str(option.prompt) for option in listing.options]
        listing.highlighted = next(i for i, option in enumerate(listing.options) if str(option.prompt) == release.name)
        await pilot.press("enter")
        await pilot.click("#btn-task-run")
        for _ in range(50):
            if isinstance(app.screen, ConfirmScreen) and app.screen.query("#confirm-no"):
                break
            await pilot.pause(0.02)
        assert isinstance(app.screen, ConfirmScreen)
        assert "Swipe volume: update 4 to 5" in app.screen._message
        assert "Android Auto turns: install 5 (switched off)" in app.screen._message
        await pilot.pause()
        assert str(app.screen.query_one("#confirm-yes", Button).label) == "Apply release"
        await pilot.click("#confirm-yes")
        status = app.query_one("#task-run-status", Static)
        log = app.query_one("#task-output", RichLog)
        for _ in range(100):
            if "check services… " in str(status.render()) or "Failed" in str(status.render()):
                break
            await pilot.pause(0.05)
        assert "Waiting for the NAC to install updates and check services… " in str(status.render()), [
            line.text for line in log.lines
        ]
        assert not app.query_one("#btn-task-stop", Button).display
        installed.set()
        for _ in range(100):
            if "Done" in str(status.render()):
                break
            await pilot.pause(0.05)
        assert "Done" in str(status.render())
        output = "\n".join(line.text for line in log.lines)
        assert "Uploading release 5 over SSH" in output
        assert "SSH upload finished in" in output
        assert "Verifying release 5 checksum" in output
        assert "Checksum verification and staging finished in" in output
        assert "topswipe: installed 5" in output


async def test_settings_form_is_filled_from_the_nac(tmp_path):
    from nac_manager.tui.app import NACManagerApp
    from textual.widgets import Input, Static

    cfg = AppConfig()
    cfg.journal.path = str(tmp_path / "j.db")
    app = NACManagerApp(cfg)
    async with app.run_test(size=(160, 50)) as pilot:
        tasks = app.query_one("TasksScreen")
        app.manager._runner = _FakeNac("ZONE_Y1=485\nSTEP_PX=60\nSINK=1\n")

        async def show() -> None:
            await tasks._show_task(get_task("topswipe_settings"))
            source = app.query_one("#task-values-source", Static)
            for _ in range(100):  # the values are read in a worker thread
                await pilot.pause(0.02)
                if "Reading" not in str(source.render()):
                    break

        def field(name: str) -> Input:
            return app.query_one(f"#tp-{tasks._form_gen}-{name}", Input)

        await show()
        assert field("zone_y1").value == "485" and field("step_px").value == "60"
        assert field("zone_x1").value == "1700"  # not in the file: the default
        assert "from the NAC" in str(app.query_one("#task-values-source", Static).render())
        assert "ZONE_Y1=485" in str(app.query_one("#task-plan", Static).render())

        # an edit is kept, also after showing the task again
        field("step_px").value = "90"
        await pilot.pause()
        await show()
        assert field("step_px").value == "90"
        assert "your edits" in str(app.query_one("#task-values-source", Static).render())

        # nothing on the NAC: the defaults, and it says so
        tasks._edited.clear()
        tasks._raw.pop("topswipe_settings")
        app.manager._runner = _FakeNac(None)
        await show()
        assert field("zone_y1").value == "85"
        assert "showing the defaults" in str(app.query_one("#task-values-source", Static).render())
