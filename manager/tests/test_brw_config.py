"""Browser settings (settings.ini): the ini editing keeps every other byte,
help comes from the factory file, the NAC commands (run under sh with a fake
systemctl and dbus-send), the actions and the Browser tab."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from nac_manager import brw_config as bc
from nac_manager.models import ActionStatus, CommandResult, JournalEntry

SH = shutil.which("sh")

# Shaped like the NAC's files (made up here, not copied).
FACTORY = """;; ****************** ;;
; @file     uid0bcid0.ini
;; ****************** ;;

[Common]
size=@Size(640 400)
;Optional: list of the locations, where access is denied.
blackListLocations=
enabledOnlyProtocols="https;data;file"
;Optional: watchdog timeout in seconds.
watchdogTimeout=60
;Defines how messages are proceed.
;The value is the bitmask of the values below:
; 0x00 - off
; 0x01 - debug console
javaConsoleMessageDestination=3

[Cache]
policy=0 ;(0-no cache, 1 - only cache, 2 - mix)

[Password]
;SPO_DISABLED = 0 - Saving password is disabled.
;SPO_ENABLED_ALWAYS = 1 - The password are saved automatically.
cc;SPO_ENABLED_USER = 2 - The user is always asked to save password.
saveOption=2

[Certificates]
;Defines how to handle SSL errors.
;0 - Silence reject handling.
;1 - Silence accept handling.
sslErrorHandling=0
"""
FACTORY = FACTORY.replace("size=@Size(640 400)\n", "size=@Size(640 400)   \n")

# settings.ini as the browser writes it: Qt's format, no comments, sorted.
SETTINGS = """[BrowserSettings]
defaultZoom=1.0
javascriptEnabled=true
startUrl=

[Cache]
policy=0

[Certificates]
importCertificates=/Data/ca.pem
sslErrorHandling=0

[Common]
blackListLocations=
enabledOnlyProtocols="https;data;file"
javaConsoleMessageDestination=3
size=@Size(640 400)
watchdogTimeout=60

[HmiJsPlugin]
libraryPath=/usr/lib/libHmi.so
type=1

[Password]
saveOption=2

[Plugin]
activated=SystemPlugin, HmiJsPlugin

[SystemPlugin]
libraryPath=/usr/lib/libSystem.so
type=11

[VehicleJsPlugin]
libraryPath=/usr/lib/libVehicle.so
type=1
"""


def _doc(text: str = SETTINGS) -> bc.IniDoc:
    return bc.IniDoc(text, bc.IniDoc(FACTORY))


def test_parse_keeps_the_text_and_takes_help_from_the_factory_file():
    d = _doc()
    assert d.text == SETTINGS
    kinds = {e.key: e.kind for e in d.entries}
    assert kinds["javascriptEnabled"] == "bool" and kinds["watchdogTimeout"] == "int"
    assert kinds["defaultZoom"] == "float" and kinds["activated"] == "plugins"
    assert kinds["enabledOnlyProtocols"] == "set"
    assert kinds["javaConsoleMessageDestination"] == "int"  # a bitmask, not a choice
    assert "watchdog timeout" in d.get("Common", "watchdogTimeout").help
    # choices from the factory file: its comments, an inline comment, an odd line
    assert d.get("Cache", "policy").choices == [("0", "no cache"), ("1", "only cache"), ("2", "mix")]
    assert [c for c, _ in d.get("Password", "saveOption").choices] == ["0", "1", "2"]
    assert d.get("Certificates", "sslErrorHandling").kind == "choice"
    assert d.get("BrowserSettings", "startUrl").help  # from HELP: no comment anywhere
    assert d.plugin_sections() == ["HmiJsPlugin", "SystemPlugin", "VehicleJsPlugin"]
    assert [e.key for e in d.in_section(bc.COMMON_TITLE)][:2] == ["startUrl", "enabledOnlyProtocols"]
    assert bc.IniDoc(FACTORY).text == FACTORY  # comments and trailing spaces kept


def test_set_changes_only_the_value():
    d = _doc()
    assert d.set("Cache", "policy", "2")
    assert d.set("Common", "enabledOnlyProtocols", "https;http")
    assert d.set("Plugin", "activated", bc.join_list(d.get("Plugin", "activated"), ["SystemPlugin"]))
    assert d.set("BrowserSettings", "startUrl", "https://a.example/?x=1,2")
    assert not d.set("BrowserSettings", "javascriptEnabled", "true")
    out = d.text.split("\n")
    assert "policy=2" in out
    assert 'enabledOnlyProtocols="https;http"' in out           # quotes kept
    assert "activated=SystemPlugin" in out
    assert 'startUrl="https://a.example/?x=1,2"' in out          # a , quoted: not a Qt list
    assert d.get("BrowserSettings", "startUrl").value == "https://a.example/?x=1,2"
    assert sum(1 for x in bc.diff(SETTINGS, d.text) if x.startswith("-") and not x.startswith("---")) == 4
    f = bc.IniDoc(FACTORY)
    assert f.set("Common", "size", "@Size(800 480)") and "size=@Size(800 480)   " in f.text.split("\n")
    assert f.set("Cache", "policy", "1") and "policy=1 ;(0-no cache, 1 - only cache, 2 - mix)" in f.text
    with pytest.raises(ValueError):
        d.set("Common", "size", "a\nb")


def test_check_value_and_lists():
    d = _doc()
    assert bc.check_value(d.get("Common", "watchdogTimeout"), "x") == "a whole number"
    assert bc.check_value(d.get("BrowserSettings", "defaultZoom"), "1.5") == ""
    assert "one of" in bc.check_value(d.get("Cache", "policy"), "7")
    assert "escapes" in bc.check_value(d.get("BrowserSettings", "startUrl"), 'a"b')
    e = d.get("Plugin", "activated")
    assert bc.list_value(e) == ["SystemPlugin", "HmiJsPlugin"]
    assert bc.join_list(e, ["A", "B"]) == "A, B"


def test_error_page_needs_a_page_of_its_own():
    """errorPageEnabled=true with the factory's placeholder path leaves Connected
    Apps on "No such file" whenever it starts before the Wi-Fi is up."""
    from nac_manager.actions.brw_config import SaveBrowserSettings
    factory = "/mnt/userdata/browser/uidXaidY/errorlogger/errorpage.html"
    ini = "[BrowserSettings]\nerrorPageEnabled={}\n\n[ErrorLogger]\ncustomErrorPagePath={}\n"
    check = SaveBrowserSettings(_Runner()).check  # type: ignore[arg-type]
    assert "customErrorPagePath" in check(content=ini.format("true", factory), base_sha="x")[0]
    assert check(content=ini.format("false", factory), base_sha="x") == []
    assert check(content=ini.format("true", "/Data/mine.html"), base_sha="x") == []
    assert check(content=SETTINGS, base_sha="x") == []


def _read_output(text: str = SETTINGS, sha: str | None = None, orig: bool = False) -> str:
    return (f"BRWINI_SHA={sha or bc.sha256(text)}\n" + ("BRWINI_ORIG\n" if orig else "") +
            "BRWINI_RUNNING=1\nBRWINI_BEGIN\n" + text + "BRWINI_END\nBRWFAC_BEGIN\n" + FACTORY + "BRWFAC_END\n")


def test_parse_read():
    r = bc.parse_read(_read_output(orig=True).replace("\n", "\r\n"))
    assert r.intact and r.running and r.has_orig and r.text == SETTINGS and r.factory == FACTORY
    assert "watchdog timeout" in r.doc().get("Common", "watchdogTimeout").help
    r = bc.parse_read(_read_output(sha="0" * 64))
    assert not r.intact and "intact" in r.error
    assert "no settings.ini" in bc.parse_read("BRWINI_MISSING\n").error


FAKE = {
    "systemctl": 'echo "$*" >> "$FAKE_DIR/systemctl"\n',
    "dbus-send": 'echo "   array ["; echo "      int64 4242"; echo "   ]"\n',
}


def _sh(tmp_path: Path, command: str) -> str:
    """Run *command* with the NAC paths moved into tmp_path, and fake
    systemctl (logs) and dbus-send (a page window)."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    for name, body in FAKE.items():
        (bindir / name).write_text("#!/bin/sh\n" + body, newline="\n")
        (bindir / name).chmod(0o755)
    command = (command.replace(bc.USER_DIR, (tmp_path / "user").as_posix())
               .replace(bc.FACTORY, (tmp_path / "factory.ini").as_posix())
               .replace(bc.STAGE, (tmp_path / "stage.ini").as_posix()))
    env = dict(os.environ, FAKE_DIR=tmp_path.as_posix(),
               PATH=bindir.as_posix() + os.pathsep + os.environ.get("PATH", ""))
    return subprocess.run([SH, "-c", command], capture_output=True, text=True, env=env, timeout=60).stdout


@pytest.mark.skipif(not SH, reason="no POSIX sh")
def test_read_write_restore_commands(tmp_path):
    (tmp_path / "user").mkdir()
    live = tmp_path / "user" / "settings.ini"
    live.write_text(SETTINGS, newline="\n")
    (tmp_path / "factory.ini").write_text(FACTORY, newline="\n")
    r = bc.parse_read(_sh(tmp_path, bc.read_command()))
    assert r.intact and r.text == SETTINGS and r.factory == FACTORY and not r.has_orig
    assert "BRWINI_MISSING" in _sh(tmp_path, bc.read_command().replace("settings.ini", "nothing.ini"))

    stage = tmp_path / "stage.ini"
    new = SETTINGS.replace("watchdogTimeout=60", "watchdogTimeout=30")
    stage.write_text(new, newline="\n")
    # changed on the NAC since it was read: refused (the browser was stopped)
    out = _sh(tmp_path, bc.write_command("0" * 64, bc.sha256(new)))
    assert "changed since" in bc.parse_write(out).error and live.read_text() == SETTINGS
    assert "stop ovip-sys-brw-webbrowser.service ovip-pi-wb-0-0.service" in (tmp_path / "systemctl").read_text()

    stage.write_text(new, newline="\n")
    res = bc.parse_write(_sh(tmp_path, bc.write_command(r.sha, bc.sha256(new))), bc.sha256(new))
    assert res.error == "" and live.read_text() == new
    assert (tmp_path / "user" / "settings.ini.orig").read_text() == SETTINGS
    assert not stage.exists()

    # a second save keeps the first .orig
    newer = new.replace("watchdogTimeout=30", "watchdogTimeout=20")
    stage.write_text(newer, newline="\n")
    _sh(tmp_path, bc.write_command(bc.sha256(new), bc.sha256(newer)))
    assert live.read_text() == newer and (tmp_path / "user" / "settings.ini.orig").read_text() == SETTINGS
    assert bc.parse_read(_sh(tmp_path, bc.read_command())).has_orig

    res = bc.parse_write(_sh(tmp_path, bc.restore_command()))
    assert res.error == "" and res.sha == bc.sha256(SETTINGS) and live.read_text() == SETTINGS
    (tmp_path / "user" / "settings.ini.orig").unlink()
    assert "never changed" in bc.parse_write(_sh(tmp_path, bc.restore_command())).error

    out = _sh(tmp_path, bc.restart_command())
    assert "BRW_RESTART_RC=0" in out and "BRW_WINDOW=4242" in out
    calls = (tmp_path / "systemctl").read_text().splitlines()
    assert calls[-2:] == ["restart oip-pi-wbf.service", "start ovip-sys-brw-webbrowser.service"]


class _Runner:
    """Answers like the NAC: the read, staging, the write, the restart."""
    def __init__(self, text: str = SETTINGS) -> None:
        self.text, self.calls, self.sha_after = text, [], ""

    def run(self, command, timeout=10.0):
        self.calls.append(command)
        out = ""
        if "BRWINI_BEGIN" in command:
            out = _read_output(self.text)
        elif "COPY=" in command:
            out = "COPY=written\n"
        elif "BRWINI_CHANGED" in command:
            out = "BRWINI_WRITE_RC=0\nBRWINI_SHA=" + self.sha_after + "\n"
        elif "BRW_RESTART_RC" in command:
            out = "BRW_RESTART_RC=0\nBRW_WINDOW=42\n"
        return CommandResult(command=command, exit_code=0, stdout=out)


def test_actions():
    from nac_manager.actions.brw_config import RestartBrowser, SaveBrowserSettings

    new = SETTINGS.replace("=60", "=30")
    runner = _Runner()
    runner.sha_after = bc.sha256(new)
    j = SaveBrowserSettings(runner).apply(JournalEntry(), content=new, base_sha=bc.sha256(SETTINGS))  # type: ignore[arg-type]
    assert j.status == ActionStatus.VERIFIED, j.error
    assert any("printf" in c and bc.STAGE + ".tmp" in c for c in runner.calls)
    assert "BRW_RESTART_RC" in runner.calls[-1]  # the browser is started again

    runner.sha_after = "1" * 64
    j = SaveBrowserSettings(runner).apply(JournalEntry(), content=new, base_sha=bc.sha256(SETTINGS))  # type: ignore[arg-type]
    assert j.status == ActionStatus.FAILED and "isn't the one" in j.error
    assert "BRW_RESTART_RC" in runner.calls[-1]  # started again after a failed write, too

    j = RestartBrowser(runner).apply(JournalEntry())  # type: ignore[arg-type]
    assert j.status == ActionStatus.VERIFIED and j.after_state["page window"] == "42"


def test_restart_task_is_wired():
    import nac_manager.app  # noqa: F401  registers the actions
    from nac_manager.tasks import get_task
    assert get_task("browser_restart").steps[0].action_id == "browser_restart"


class _FakeNac(_Runner):
    channel = "ssh"
    uart = None
    ssh_target = "192.168.100.29:2222"

    def describe(self):
        return "SSH " + self.ssh_target

    def close(self):
        pass


async def test_browser_tab_form_and_review(tmp_path):
    from textual.widgets import Checkbox, Input, OptionList, RichLog, Static
    from nac_manager.config import AppConfig
    from nac_manager.tui.app import NACManagerApp
    from nac_manager.tui.browser_config import SaveScreen

    cfg = AppConfig()
    cfg.journal.path = str(tmp_path / "j.db")
    app = NACManagerApp(cfg)
    async with app.run_test(size=(160, 50)) as pilot:
        app.manager._runner = _FakeNac()
        screen = app.query_one("BrowserConfigScreen")
        await pilot.press("f10")
        for _ in range(100):
            await pilot.pause(0.02)
            if screen._file is not None and screen._widgets:
                break
        assert "browser running" in str(app.query_one("#brw-status", Static).render())
        keys = [e.key for e in screen._widgets.values()]
        assert keys[:2] == ["startUrl", "enabledOnlyProtocols"]

        wid = next(w for w, e in screen._widgets.items() if e.key == "javascriptEnabled")
        app.query_one(f"#{wid}", Checkbox).value = False
        wid = next(w for w, e in screen._widgets.items() if e.key == "watchdogTimeout")
        assert "watchdog timeout" in str(screen._widgets[wid].help)  # help from the factory file
        app.query_one(f"#{wid}", Input).value = "abc"  # refused
        await pilot.pause()
        assert "whole number" in str(app.query_one(f"#{wid}-bad", Static).render())
        app.query_one(f"#{wid}", Input).value = "30"
        await pilot.pause()
        doc = screen._file.doc
        assert doc.get("BrowserSettings", "javascriptEnabled").value == "false"
        assert doc.get("Common", "watchdogTimeout").value == "30"
        assert "unsaved edits" in str(app.query_one("#brw-status", Static).render())
        assert str(app.query_one("#brw-sections", OptionList).get_option_at_index(0).prompt).endswith(" *")

        screen._review()
        await pilot.pause()
        assert isinstance(app.screen, SaveScreen)
        diff = "\n".join(str(line) for line in app.screen.query_one("#save-diff", RichLog).lines)
        assert "+javascriptEnabled=false" in diff and "+watchdogTimeout=30" in diff
        await pilot.press("escape")

        # raw text edits come back into the form, help included
        screen._enter_raw()
        app.query_one("#brw-raw").load_text(doc.text.replace("defaultZoom=1.0", "defaultZoom=1.5"))
        screen._leave_raw()
        assert screen._file.doc.get("BrowserSettings", "defaultZoom").value == "1.5"
        assert "watchdog timeout" in screen._file.doc.get("Common", "watchdogTimeout").help
