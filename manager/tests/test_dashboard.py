"""The Dashboard shows the project page, and the NAC Toolbox's QR code points to the same one."""

from __future__ import annotations

import re
from pathlib import Path

from nac_manager import REPO_URL
from nac_manager.app import NACManager
from nac_manager.config import AppConfig

ROOT = Path(__file__).resolve().parents[2]


def test_toolbox_qr_code_is_for_the_same_link():
    # tools/make_repo_qr.py --check regenerates the code itself (it needs segno)
    page = (ROOT / "nac" / "webapp" / "src" / "repoLink.js").read_text(encoding="utf-8")
    assert re.search(r"^export const repoUrl = '(.*)';$", page, re.M)[1] == REPO_URL


async def test_dashboard_shows_the_project_page_first(tmp_path, monkeypatch):
    import nac_manager.tui.dashboard as dash
    from nac_manager.tui.app import NACManagerApp
    from textual.widgets import Static

    monkeypatch.setattr(dash, "get_last_tcp_shell", lambda: "")
    monkeypatch.setattr(NACManager, "discover_device", lambda self: None)
    cfg = AppConfig()
    cfg.relay.log_dir = ""
    cfg.journal.path = str(tmp_path / "j.db")
    app = NACManagerApp(cfg)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        dashboard = app.query_one(dash.DashboardScreen)
        first = dashboard.query(Static).first()
        assert first.id == "project-link"
        content = first.render()
        assert str(content) == "Project page: " + REPO_URL
        assert first.region.height >= 1 and first.region.y < 10
