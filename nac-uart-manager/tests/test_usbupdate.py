"""The manager's side of USB updates (nac_manager.usbupdate, its actions and
Tasks): the records the manager's installs write, and installing the updater.
The updater script itself is tested under BusyBox by tools/test_usbupdate.py."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from nac_manager import remote_files as rf
from nac_manager import usbupdate as uu
from nac_manager.models import ActionStatus, CommandResult, JournalEntry

SH = shutil.which("sh")
needs_sh = pytest.mark.skipif(not SH, reason="no POSIX shell")


def posix(path: Path) -> str:
    if sys.platform == "win32":
        return subprocess.run(["cygpath", "-u", str(path)], capture_output=True, text=True).stdout.strip()
    return path.as_posix()


def sh(command: str) -> str:
    p = subprocess.run([SH, "-c", command], capture_output=True, timeout=30)
    return p.stdout.decode() + p.stderr.decode()


# --- the records ------------------------------------------------------------------

@needs_sh
@pytest.mark.parametrize("app", list(uu.APPS))
def test_record_is_what_the_updater_writes(tmp_path, monkeypatch, app):
    monkeypatch.setattr(uu, "APPS_DIR", posix(tmp_path / "apps"))
    (tmp_path / "apps" / app).mkdir(parents=True)
    (tmp_path / "apps" / app / "remove.sh").write_text("old\n")
    assert "USB_RECORDED" in sh(uu.record_command(app))
    rec = tmp_path / "apps" / app
    # the updater writes FILES with `sort`, one path per line, and reads VERSION's first line
    assert rec.joinpath("FILES").read_bytes() == ("\n".join(sorted(uu.APPS[app])) + "\n").encode()
    assert rec.joinpath("VERSION").read_text() == f"{uu.MANAGER_VERSION}\n"
    assert not rec.joinpath("remove.sh").exists()
    assert "USB_FORGOTTEN" in sh(uu.forget_command(app))
    assert not rec.exists()


def test_manager_version_is_never_a_package_version():
    # the updater installs a package whose VERSION differs from the record's
    assert not uu.MANAGER_VERSION.isdigit()


def test_commands_fit_the_console():
    for app in uu.APPS:
        assert len(uu.record_command(app)) < 1000
    for cmd in (uu.status_command(), uu.start_command(), uu.stop_command(), uu.remove_command()):
        assert len(cmd) < 1000


def test_every_app_file_is_in_the_repo():
    for files in uu.APPS.values():
        for rel in files:
            assert rf.local_path(f"{uu.CUSTOM}/{rel}").is_file(), rel


def test_parse_status():
    s = uu.parse_status("UU_INSTALLED\nUU_RUNNING=77\nUU_APP=appserver manager\nUU_APP=topswipe 3\nUU_APP=x \n")
    assert s.installed and s.running == "77"
    assert s.apps == {"appserver": "manager", "topswipe": "3", "x": ""}
    assert uu.parse_status("UU_STOPPED\n") == uu.Status()


# --- installing the updater -------------------------------------------------------------

class Runner:
    def __init__(self, running: bool = True, selftest: str = "selftest: ok\n"):
        self.commands: list[str] = []
        self.running, self.selftest = running, selftest

    def run(self, command, timeout=10.0):
        self.commands.append(command)
        out = ""
        if "echo UU_DIR" in command:
            out = "UU_DIR\n"
        elif "setsid sh" in command:
            out = ("UU_INSTALLED\nUU_RUNNING=55\nUU_APP=usbupdate manager\nUU_APP=topswipe 2\n"
                   if self.running else "UU_INSTALLED\nUU_STOPPED\n")
        elif "--selftest" in command:
            out = self.selftest
        elif "USB_RECORDED" in command:
            out = "USB_RECORDED\n"
        elif "UU_REMOVED" in command:
            out = "UU_STOPPED_PID=55\nUSB_FORGOTTEN\nUU_REMOVED\n"
        return CommandResult(command=command, stdout=out, exit_code=0)


def _action(monkeypatch, action_id, runner):
    import nac_manager.app  # noqa: F401  registers the actions
    from nac_manager.actions.registry import get_action_class
    copied: list[str] = []
    monkeypatch.setattr(rf, "copy", lambda r, path, data, mode="644", uploader=None, binary=False:
                        (copied.append(path), rf.CopyResult(path, "ssh", True))[1])
    action = get_action_class(action_id)(runner)
    return action, copied


def test_install_copies_records_and_starts_the_updater(monkeypatch):
    runner = Runner()
    action, copied = _action(monkeypatch, "usbupdate_install", runner)
    journal = action.apply(JournalEntry(action_name="usbupdate_install"))
    assert journal.status == ActionStatus.VERIFIED, journal.error
    assert copied == [uu.SCRIPT]
    assert any("USB_RECORDED" in c and "apps/usbupdate" in c for c in runner.commands)
    stop = next(i for i, c in enumerate(runner.commands) if "UU_STOPPED_PID" in c)
    start = next(i for i, c in enumerate(runner.commands) if "setsid sh" in c)
    assert stop < start, "the old loop must be stopped before the new one starts"
    assert journal.after_state["self-test"] == "selftest: ok"
    assert journal.after_state["apps known"] == "topswipe (2)"
    assert "warning" not in journal.after_state


def test_install_reports_a_failed_start_and_selftest(monkeypatch):
    action, _ = _action(monkeypatch, "usbupdate_install", Runner(running=False))
    journal = action.apply(JournalEntry(action_name="usbupdate_install"))
    assert journal.status == ActionStatus.FAILED and "didn't start" in journal.error
    action, _ = _action(monkeypatch, "usbupdate_install", Runner(selftest="selftest: tar missing\n"))
    journal = action.apply(JournalEntry(action_name="usbupdate_install"))
    assert journal.status == ActionStatus.VERIFIED and "warning" in journal.after_state


def test_remove(monkeypatch):
    runner = Runner()
    action, _ = _action(monkeypatch, "usbupdate_remove", runner)
    journal = action.apply(JournalEntry(action_name="usbupdate_remove"))
    assert journal.status == ActionStatus.VERIFIED, journal.error
    assert journal.after_state["stopped"] == "pid 55"
    assert any(uu.SCRIPT in c and "apps/usbupdate" in c for c in runner.commands)


def test_tasks_are_wired():
    import nac_manager.app  # noqa: F401
    from nac_manager.tasks import coerce_values, get_task
    for task_id in ("usbupdate_install", "usbupdate_remove"):
        task = get_task(task_id)
        assert task.category == "Custom" and [s.action_id for s in task.steps] == [task_id]
        values, errors = coerce_values(task, {})
        assert not errors
        assert task.plans(values, None)[0][1].nac_commands  # type: ignore[arg-type]


# --- the other installs record their apps --------------------------------------------------

class RecordingRunner:
    """Answers just enough for the swipe volume and app service installs and removes."""

    def __init__(self):
        self.commands: list[str] = []

    def run(self, command, timeout=10.0):
        self.commands.append(command)
        out = ""
        if "mkdir -p" in command and "echo ok" in command:
            out = "ok\n"
        elif "setsid sh" in command:
            out = "TS_INSTALLED\nTS_RUNNING=9\nAS_INSTALLED\nAS_RUNNING=9\nAS_LISTENING\n"
        elif "USB_RECORDED" in command:
            out = "USB_RECORDED\n"
        elif "TS_REMOVED" in command:
            out = "TS_REMOVED\n"
        elif "AS_REMOVED" in command:
            out = "AS_REMOVED\n"
        return CommandResult(command=command, stdout=out, exit_code=0)


@pytest.mark.parametrize("app,install,remove", [("topswipe", "topswipe_install", "topswipe_remove"),
                                                 ("appserver", "appserver_install", "appserver_remove")])
def test_manager_installs_record_and_removes_forget(monkeypatch, app, install, remove):
    from nac_manager.actions import appserver as action_module
    monkeypatch.setattr(action_module, "FIRST_CHECK_WAIT", 0.1)
    monkeypatch.setattr(rf, "read", lambda path: b"#!/bin/sh\n")
    runner = RecordingRunner()
    action, _ = _action(monkeypatch, install, runner)
    journal = action.apply(JournalEntry(action_name=install))
    assert journal.status == ActionStatus.VERIFIED, journal.error
    assert journal.after_state["USB updates"].startswith("recorded")
    assert any("USB_RECORDED" in c and f"apps/{app}" in c for c in runner.commands)

    runner = RecordingRunner()
    action, _ = _action(monkeypatch, remove, runner)
    journal = action.apply(JournalEntry(action_name=remove))
    assert journal.status == ActionStatus.VERIFIED, journal.error
    assert any("USB_FORGOTTEN" in c and f"apps/{app}" in c for c in runner.commands)
