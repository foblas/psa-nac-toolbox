"""The "Open a URL" form offers preset URLs and still takes a typed one."""

from __future__ import annotations

from textual.widgets import Input, Select, TabbedContent

from nac_manager.browser import URL_PRESETS
from nac_manager.config import AppConfig
from nac_manager.tasks import get_task
from nac_manager.tui.app import NACManagerApp
from nac_manager.tui.tasks import TasksScreen
from tests.conftest import settle


async def test_url_preset_fills_the_field_and_typing_still_works(tmp_path):
    assert ("file:///usr/share/brw/local/index.html", URL_PRESETS[0][1]) in URL_PRESETS
    config = AppConfig()
    config.journal.path = str(tmp_path / "journal.db")
    app = NACManagerApp(config)
    async with app.run_test(size=(140, 45)) as pilot:
        app.query_one(TabbedContent).active = "tasks"
        await pilot.pause()
        screen = app.query_one(TasksScreen)
        await screen._show_task(get_task("browser_open_url"))
        await pilot.pause()
        gen = screen._form_gen
        field = app.query_one(f"#tp-{gen}-url", Input)
        presets = app.query_one(f"#preset-tp-{gen}-url", Select)
        assert field.value == ""

        raw = screen._raw["browser_open_url"]
        presets.value = URL_PRESETS[0][0]
        await settle(pilot, lambda: raw.get("url") == URL_PRESETS[0][0])
        assert field.value == "file:///usr/share/brw/local/index.html"
        assert raw["url"] == field.value

        field.value = "https://example.org/"
        await settle(pilot, lambda: raw.get("url") == "https://example.org/")
        assert screen._raw["browser_open_url"]["url"] == "https://example.org/"
