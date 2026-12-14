"""Key presses injected through /dev/vuc_sim (nac_manager.vuckeys) and the VUC tab's Keys view."""

import subprocess

import pytest

from nac_manager import vuckeys
from nac_manager.models import CommandResult


def test_press_command_bytes():
    cmd = vuckeys.press_command(0x03)
    assert cmd.count("> /dev/vuc_sim") == 4 and cmd.count("usleep 30000") == 3
    # what printf makes of it: the four messages 05 01 03 <state>
    sh = cmd.replace("> /dev/vuc_sim", "").replace("usleep 30000", "true")
    out = subprocess.run(["sh", "-c", sh], capture_output=True, check=True).stdout
    assert out == bytes([5, 1, 3, 0, 5, 1, 3, 0x10, 5, 1, 3, 5, 5, 1, 3, 9])


def test_press_command_range_and_table():
    with pytest.raises(ValueError):
        vuckeys.press_command(0x100)
    assert vuckeys.ALL_KEYS[0x01].name == "FMUX_NAV" and vuckeys.ALL_KEYS[0x0C].name == "HDC_VOLUME_UP"
    codes = [k.code for k in vuckeys.PANEL_KEYS + vuckeys.WHEEL_KEYS]
    assert len(codes) == len(set(codes))


class FakeRunner:
    channel = "ssh"
    ssh_target = "root@nac:2222"

    def __init__(self):
        self.commands = []

    def run(self, command, timeout=None):
        self.commands.append(command)
        return CommandResult(command, 0, "")


async def test_keys_view(tmp_path, monkeypatch):
    from textual.widgets import Static
    from nac_manager.config import AppConfig
    from nac_manager.tui.app import NACManagerApp

    cfg = AppConfig()
    cfg.journal.path = str(tmp_path / "j.db")
    app = NACManagerApp(cfg)
    async with app.run_test(size=(170, 50)) as pilot:
        await pilot.press("f11")
        app.query_one("#vuc-views").active = "vuc-keys"
        await pilot.pause(0.2)
        screen = app.query_one("VucScreen")
        await pilot.click("#key-01")
        await pilot.pause(0.2)
        assert "Not connected" in str(app.query_one("#keys-status", Static).render())

        runner = FakeRunner()
        monkeypatch.setattr(type(screen.manager), "runner", property(lambda self: runner))
        monkeypatch.setattr(type(screen.manager), "connected", property(lambda self: True))
        await pilot.click("#key-01")
        for _ in range(20):
            await pilot.pause(0.1)
            if runner.commands:
                break
        await pilot.pause(0.2)
        assert runner.commands == [vuckeys.press_command(0x01)]
        assert "Pressed Nav" in str(app.query_one("#keys-status", Static).render())
