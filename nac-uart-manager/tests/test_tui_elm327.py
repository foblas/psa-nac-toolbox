"""Exercise the ELM327 tab through the same widgets used by the operator."""

from __future__ import annotations

import json
import re

import pytest

from textual.widgets import Button, Input, OptionList, RichLog, Static, TabbedContent

from nac_manager.config import AppConfig
from nac_manager import kwp
from nac_manager.tui.app import NACManagerApp
from nac_manager.tui import elm327
from nac_manager.tui.tasks import ConfirmScreen


async def test_elm327_tab_pairs_and_sends_diagnostics_without_logging_pin(tmp_path, monkeypatch):
    address = "00:11:22:33:44:55"
    sessions = []

    class Runner:
        channel = "ssh"
        ssh_target = "root@192.0.2.42:2222"

        def close(self):
            pass

    class Console:
        def __init__(self, ssh):
            assert ssh.target == "root@192.0.2.42"
            self.commands = []
            self.closed = False
            sessions.append(self)

        def open(self):
            pass

        def close(self):
            self.closed = True

        def request(self, command, on_progress):
            self.commands.append(command)
            if command == "list":
                return {"state": "paired-devices", "devices": []}
            if command == "scan":
                on_progress("scanning")
                return {"state": "scan-complete", "devices": [
                    {"name": "OBDII [bench]", "address": address, "paired": False},
                ]}
            if command == f"connect {address}":
                return {"state": "pin-required", "message": "Enter the Bluetooth PIN"}
            if command == "pin 1234":
                return {"state": "ready", "message": "ELM327 v1.5"}
            if command == ">7E0:7E8":
                return "OK"
            if command == "22F190":
                return "62F1904142"
            if command == ">765:665":
                return "OK"
            if command in {"10C0", "3E", "2180", "21C4", "1081"}:
                return {"10C0": "50C0", "3E": "7E", "2180": "61809800853380",
                        "21C4": "7F2112", "1081": "5081"}[command]
            if command == "21B1":
                return "61B100"
            if command == "test-emfc-b1 00":
                return "OK B1 00 -> 02 -> 00 verified by read-back"
            if command == "disconnect":
                return {"state": "disconnected"}
            raise AssertionError(command)

    monkeypatch.setattr(elm327, "Elm327Console", Console)
    config = AppConfig()
    config.journal.path = str(tmp_path / "journal.db")
    profile_path = tmp_path / "EMF-C example.json"
    profile_path.write_text(json.dumps({
        "name": "EMF-C test", "protocol": "kwp_hab", "tx_id": "765", "rx_id": "665",
        "zones": {"80": {}, "C4": {}},
    }), encoding="utf-8")
    app = NACManagerApp(config)
    app.manager._runner = Runner()
    async with app.run_test(size=(120, 42)) as pilot:
        await pilot.press("f12")
        assert app.query_one(TabbedContent).active == "elm327"
        command = app.query_one("#elm-command", Input)
        log = app.query_one("#elm-log", RichLog)
        assert command.region.y < log.region.y
        assert log.region.width > 60 and log.region.height > 20
        assert command.disabled
        assert app.query_one("#elm-read-profile", Button).disabled
        await pilot.click("#elm-open")
        await pilot.pause()
        assert not app.query_one("#elm-scan", Button).disabled
        await pilot.click("#elm-scan")
        await pilot.pause()
        devices = app.query_one("#elm-devices", OptionList)
        assert devices.option_count == 1
        devices.focus()
        devices.highlighted = 0
        await pilot.press("enter")
        assert app.query_one("#elm-address", Input).value == address
        await pilot.click("#elm-connect")
        await pilot.pause()
        pin = app.query_one("#elm-pin", Input)
        assert pin.password and app.query_one("#elm-pin-row").display
        assert command.disabled
        pin.focus()
        pin.value = "1234"
        await pilot.press("enter")
        await pilot.pause()
        assert pin.value == "" and not app.query_one("#elm-pin-row").display
        assert "ELM327 v1.5" in str(app.query_one("#elm-status", Static).render())

        command.value = ">7E0:7E8"
        command.focus()
        await pilot.press("enter")
        await pilot.pause()
        command.value = "22F190"
        await pilot.click("#elm-send")
        await pilot.pause()
        command.focus()
        await pilot.press("up")
        assert command.value == "22F190"
        transcript = "\n".join(line.text for line in log.lines)
        assert re.search(r"\d\d:\d\d:\d\d\.\d{3}  > 22F190", transcript)
        assert "< 62F1904142" in transcript
        assert "PIN submitted" in transcript and "1234" not in transcript

        app.query_one("#elm-profile", Input).value = f'"{profile_path}"'
        await pilot.click("#elm-read-profile")
        status = app.query_one("#elm-status", Static)
        for _ in range(20):
            if "Read complete" in str(status.render()):
                break
            await pilot.pause(0.05)
        assert "Read complete · 1/2 zones returned data" in str(status.render())
        transcript = "\n".join(line.text for line in log.lines)
        assert "< 7F2112" in transcript and "< 5081" in transcript

        await pilot.click("#elm-test-b1")
        await pilot.click("#confirm-no")
        assert "test-emfc-b1 00" not in sessions[0].commands
        # The panel ignores the button while a confirmation is open: wait for it to close.
        for _ in range(40):
            if not isinstance(app.screen, ConfirmScreen):
                break
            await pilot.pause(0.05)
        app.query_one("#elm-test-b1", Button).press()
        for _ in range(40):
            if isinstance(app.screen, ConfirmScreen):
                break
            await pilot.pause(0.05)
        await pilot.pause()
        assert await pilot.click("#confirm-yes")
        for _ in range(20):
            if "verified by read-back" in str(status.render()):
                break
            await pilot.pause(0.05)
        assert "OK B1 00 -> 02 -> 00 verified by read-back" in str(status.render())

        await pilot.click("#elm-disconnect")
        await pilot.pause()
        await pilot.click("#elm-close")
        assert sessions[0].closed and command.disabled
        assert sessions[0].commands == [
            "list", "scan", f"connect {address}", "pin 1234", ">7E0:7E8", "22F190",
            ">765:665", "10C0", "3E", "2180", "21C4", "1081",
            ">765:665", "10C0", "3E", "21B1", "1081", "test-emfc-b1 00", "disconnect",
        ]


@pytest.mark.parametrize("outcome", ["complete", "cancel", "link lost"])
def test_kwp_profile_refreshes_keep_alive_and_closes_session(monkeypatch, outcome):
    profile = kwp.KwpProfile("EMF-C", "765", "665", ("80", "C4", "C0"))
    commands = []
    clock = 10.0
    cancelled = False

    def exchange(command):
        nonlocal clock, cancelled
        commands.append(command)
        if command == "2180":
            clock += kwp.KEEP_ALIVE_INTERVAL + 0.1
            if outcome == "link lost":
                raise OSError("link lost")
            cancelled = outcome == "cancel"
        return {">765:665": "OK", "10C0": "50C0", "3E": "7E", "2180": "6180AA",
                "21C4": "7F2112", "21C0": "61C001", "1081": "5081"}[command]

    monkeypatch.setattr(kwp, "monotonic", lambda: clock)
    if outcome == "link lost":
        with pytest.raises(OSError, match="link lost"):
            kwp.read_kwp_profile(profile, exchange, lambda: cancelled)
    else:
        reads = kwp.read_kwp_profile(profile, exchange, lambda: cancelled)
        assert [read.data for read in reads] == (["AA", None, "01"] if outcome == "complete" else ["AA"])
    expected = [">765:665", "10C0", "3E", "2180"]
    if outcome == "complete":
        expected.extend(["3E", "21C4", "21C0"])
    assert commands == [*expected, "1081"]
