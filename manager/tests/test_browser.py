"""Browser: open a URL and reload the page. The URL checks, the shell command (run under sh with a
fake dbus-send), the result parsing, the action and the task."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from nac_manager import browser
from nac_manager.models import ActionStatus, CommandResult, JournalEntry

SH = shutil.which("sh")

# Answers like the NAC's dbus-send; records the URL it was asked to load.
FAKE_DBUS_SEND = r"""#!/bin/sh
log="$FAKE_DIR/calls"
echo "$*" >> "$log"
case "$*" in
  *getPageWindows*)
    [ -n "$FAKE_NO_WINDOW" ] && exit 1
    echo "method return sender=:1.1 -> dest=:1.2 reply_serial=2"
    echo "   struct {"; echo "      int32 0"; echo "   }"
    echo "   array ["; echo "      int64 25835800"; echo "   ]" ;;
  *IWebPageWindow25835800*.load*)
    for a; do case "$a" in string:*) printf '%s' "${a#string:}" > "$FAKE_DIR/url";; esac; done
    echo "method return sender=:1.1 -> dest=:1.2 reply_serial=2"
    echo "   struct {"; echo "      int32 0"; echo "   }" ;;
  *IWebPageWindow25835800*.reload*)
    echo "method return sender=:1.1 -> dest=:1.2 reply_serial=2"
    echo "   struct {"; echo "      int32 0"; echo "   }" ;;
  *IWebPageWindow25835800*.getUrl*)
    echo "method return sender=:1.1 -> dest=:1.2 reply_serial=2"
    echo "   string \"$(cat "$FAKE_DIR/url")\"" ;;
  *sltShowPortalBrowserScreen*)
    echo "method return sender=:1.1 -> dest=:1.2 reply_serial=2" ;;
  *) exit 1 ;;
esac
"""


def test_check_url():
    assert browser.check_url("https://example.com") == ""
    assert browser.check_url("data:text/html,<h1>hi</h1>") == ""
    assert "missing" in browser.check_url("  ")
    assert "one line" in browser.check_url("https://a\nb")
    assert "scheme" in browser.check_url("example.com")
    assert "too long" in browser.check_url("https://" + "a" * browser.MAX_URL)


def _run(tmp_path: Path, url: str | None, show: bool = True, no_window: bool = False) -> str:
    """Run the open command (or, with url=None, the reload command) under sh."""
    fake = tmp_path / "dbus-send"
    fake.write_text(FAKE_DBUS_SEND, newline="\n")
    fake.chmod(0o755)
    env = dict(os.environ, FAKE_DIR=tmp_path.as_posix(),
               PATH=tmp_path.as_posix() + os.pathsep + os.environ.get("PATH", ""))
    if no_window:
        env["FAKE_NO_WINDOW"] = "1"
    command = browser.reload_command(show) if url is None else browser.open_url_command(url, show)
    return subprocess.run([SH, "-c", command], capture_output=True,
                          text=True, env=env, timeout=30).stdout


@pytest.mark.skipif(not SH, reason="no POSIX sh")
def test_command_loads_the_exact_url_and_shows_the_screen(tmp_path):
    url = "data:text/html,<p>it's a \"test\" & $HOME `x` 100%</p>"
    res = browser.parse_open(_run(tmp_path, url))
    assert res.error == "" and res.window == "25835800" and res.loaded and res.shown
    assert (tmp_path / "url").read_text() == url  # nothing expanded by the shell
    assert res.url == url


@pytest.mark.skipif(not SH, reason="no POSIX sh")
def test_nac_page_preset_is_the_loader_the_app_service_installs(tmp_path):
    from nac_manager import appserver, remote_files, usbupdate
    url = browser.NAC_PAGE_URL
    assert url == appserver.PAGE_LOADER_URL
    assert (url, "NAC settings page (needs the app service)") in browser.URL_PRESETS
    assert browser.check_url(url) == ""
    assert "share/appserver/nac-page.html" in usbupdate.APPS["appserver"]
    assert appserver.PAGE_LOADER in appserver.remove_command()
    page = remote_files.local_path(appserver.PAGE_LOADER).read_bytes()
    assert b"\r" not in page and page.isascii()
    text = page.decode()
    # on the NAC from 127.0.0.1:18300; on a phone (http://<NAC>:18303/) from the address it came from
    assert "'127.0.0.1:18300'" in text and "'?nacpage=1'" in text and "nac-close" in text
    assert "</scr' + 'ipt>" in text and text.count("</script>") == 1  # the outer one only
    res = browser.parse_open(_run(tmp_path, url))
    assert res.loaded and (tmp_path / "url").read_text() == url


@pytest.mark.skipif(not SH, reason="no POSIX sh")
def test_command_without_show_and_without_a_browser(tmp_path):
    res = browser.parse_open(_run(tmp_path, "https://example.com", show=False))
    assert res.loaded and not res.shown
    assert "sltShowPortalBrowserScreen" not in (tmp_path / "calls").read_text()
    res = browser.parse_open(_run(tmp_path, "https://example.com", no_window=True))
    assert not res.loaded and "isn't running" in res.error


@pytest.mark.skipif(not SH, reason="no POSIX sh")
def test_reload_command(tmp_path):
    (tmp_path / "url").write_text("https://example.com/page")
    res = browser.parse_open(_run(tmp_path, None))
    assert res.error == "" and res.loaded and res.shown and res.url == "https://example.com/page"
    calls = (tmp_path / "calls").read_text()
    assert "IWebPageWindow25835800 conn.brw.IWebPageWindow.reload" in calls and ".load " not in calls
    res = browser.parse_open(_run(tmp_path, None, show=False))
    assert res.loaded and not res.shown
    res = browser.parse_open(_run(tmp_path, None, no_window=True))
    assert not res.loaded and "isn't running" in res.error


def test_parse_failed_load():
    res = browser.parse_open("BRW_WINDOW=1\nBRW_LOAD=int32 3\nBRW_URL=\n")
    assert not res.loaded and "int32 3" in res.error


class _Runner:
    def __init__(self, stdout: str = "", raise_error: Exception | None = None) -> None:
        self.stdout, self.raise_error = stdout, raise_error

    def run(self, command, timeout=10.0):
        if self.raise_error:
            raise self.raise_error
        return CommandResult(command=command, exit_code=0, stdout=self.stdout)


def test_action_results():
    from nac_manager.actions.browser import OpenUrl

    ok = "BRW_WINDOW=7\nBRW_LOAD=int32 0\nBRW_URL=https://example.com/\nBRW_SHOWN\n"
    j = OpenUrl(_Runner(ok)).apply(JournalEntry(), url="https://example.com", show=True)  # type: ignore[arg-type]
    assert j.status == ActionStatus.VERIFIED and j.after_state["browser screen"] == "shown"

    not_shown = ok.replace("BRW_SHOWN\n", "")
    j = OpenUrl(_Runner(not_shown)).apply(JournalEntry(), url="https://example.com", show=True)  # type: ignore[arg-type]
    assert j.status == ActionStatus.PARTIALLY_APPLIED

    j = OpenUrl(_Runner("BRW_NO_WINDOW\n")).apply(JournalEntry(), url="https://example.com")  # type: ignore[arg-type]
    assert j.status == ActionStatus.FAILED and "isn't running" in j.error

    too_long = ValueError("Command too long for the console (1200 > 1000 bytes)")
    j = OpenUrl(_Runner(raise_error=too_long)).apply(JournalEntry(), url="https://example.com")  # type: ignore[arg-type]
    assert j.status == ActionStatus.FAILED and "SSH" in j.error


def test_task_is_wired():
    import nac_manager.app  # noqa: F401  registers the actions
    from nac_manager.tasks import coerce_values, get_task

    task = get_task("browser_open_url")
    assert task.category == "Custom" and task.steps[0].action_id == "browser_open_url"
    values, errors = coerce_values(task, {"url": "example.com"})
    assert "url" in errors
    values, errors = coerce_values(task, {"url": "https://example.com", "show": True})
    assert errors == {}
    plan = task.plans(values, None)[0][1]  # type: ignore[arg-type]
    assert any("https://example.com" in c for c in plan.nac_commands)

    reload = get_task("browser_reload")
    assert reload.category == "Custom" and reload.steps[0].action_id == "browser_reload"
    values, errors = coerce_values(reload, {})
    assert errors == {} and values.get("show", True) is True


def test_reload_action_results():
    from nac_manager.actions.browser import ReloadPage

    ok = "BRW_WINDOW=7\nBRW_LOAD=int32 0\nBRW_URL=https://example.com/\nBRW_SHOWN\n"
    j = ReloadPage(_Runner(ok)).apply(JournalEntry(), show=True)  # type: ignore[arg-type]
    assert j.status == ActionStatus.VERIFIED and j.after_state["page now"] == "https://example.com/"
    j = ReloadPage(_Runner(ok.replace("int32 0", "int32 2"))).apply(JournalEntry())  # type: ignore[arg-type]
    assert j.status == ActionStatus.FAILED and "int32 2" in j.error
    j = ReloadPage(_Runner("BRW_NO_WINDOW\n")).apply(JournalEntry())  # type: ignore[arg-type]
    assert j.status == ActionStatus.FAILED and "isn't running" in j.error
