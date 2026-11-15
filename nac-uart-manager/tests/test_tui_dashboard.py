"""The Dashboard and Tasks tab come up, and react to the NAC's state."""

from __future__ import annotations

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
