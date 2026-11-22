"""The Dashboard and Tasks tab come up, and react to the NAC's state."""

from __future__ import annotations

import textwrap

from nac_manager.config import AppConfig
from nac_manager.permanent_ssh import PermanentSshStatus
from nac_manager.tasks import get_task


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
