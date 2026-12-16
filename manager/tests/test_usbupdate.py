"""The manager's side of USB updates (nac_manager.usbupdate, its actions and
Tasks): the records the manager's installs write, and installing the updater.
The updater script itself is tested under BusyBox by tools/test_usbupdate.py."""

from __future__ import annotations

import io
import shutil
import subprocess
import sys
import tarfile
import zlib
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
    s = uu.parse_status("UU_INSTALLED\nUU_RUNNING=77\nUU_MANAGER_READY\n"
                        "UU_APP=appserver manager\nUU_APP=topswipe 3\nUU_APP=x \n")
    assert s.installed and s.running == "77" and s.manager_ready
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
    def copy(r, path, data, mode="644", uploader=None, binary=False, *, on_uploaded=None):
        copied.append(path)
        if on_uploaded is not None:
            on_uploaded()
        return rf.CopyResult(path, "ssh", True)

    monkeypatch.setattr(rf, "copy", copy)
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


def make_package(folder, app, version, *, internal_version=None):
    path = folder / f"nac-update-{app}-{version}.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        for name, value in [("APP", app), ("VERSION", internal_version or version)]:
            data = (value + "\n").encode()
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    return path


class PackageRunner:
    def __init__(self, result="", ready=True, release=False):
        self.result = result
        self.ready = ready
        self.release = release
        self.commands = []

    def run(self, command, timeout=10.0):
        self.commands.append(command)
        if command == uu.status_command():
            out = "UU_INSTALLED\nUU_RUNNING=77\n" + ("UU_MANAGER_READY\n" if self.ready else "")
            if self.release:
                out += "UU_RELEASE_READY\nUU_APP=topswipe 4\nUU_APP=usbupdate 5\n"
        elif uu.RESULT_NAME in command:
            out = self.result
        else:
            out = ""
        return CommandResult(command, 0, out)


def test_package_task_sends_one_batch_and_checks_the_updater_result(monkeypatch, tmp_path):
    from nac_manager.tasks import coerce_values, get_task

    first = make_package(tmp_path, "aanav", "1")
    second = make_package(tmp_path, "appserver", "3")
    (tmp_path / "nac-remove-aanav.txt").touch()
    runner = PackageRunner("aanav: 1 is already installed\nappserver: installed 3 (was 2)\n")
    action, copied = _action(monkeypatch, "usbupdate_packages", runner)
    action.uploader = object()

    task = get_task("usbupdate_packages")
    assert task.category == "Custom" and not task.needs_console()
    values, errors = coerce_values(task, {"source": str(tmp_path)})
    assert not errors
    step, plan = task.plans(values, runner)[0]
    assert all(any(name in command for command in plan.nac_commands) for name in (first.name, second.name))
    journal = action.apply(JournalEntry(action_name=step.action_id), **step.params(values))
    assert journal.status == ActionStatus.VERIFIED, journal.error
    assert journal.after_state["updater result"] == runner.result.strip()
    staged = Path(copied[0]).parent.as_posix()
    assert staged.startswith(uu.INBOX + "/.job-")
    assert copied == [f"{staged}/{p.name}" for p in (first, second)]
    submitted = staged.replace("/.job-", "/job-")
    assert runner.commands[-3:] == [f"mv {staged} {submitted}",
                                    f"cat {submitted}/{uu.RESULT_NAME} 2>/dev/null", f"rm -rf {submitted}"]


def test_package_task_requires_one_version_per_app(tmp_path):
    from nac_manager.tasks import coerce_values, get_task

    first = make_package(tmp_path, "appserver", "2")
    second = make_package(tmp_path, "appserver", "3")
    task = get_task("usbupdate_packages")
    assert coerce_values(task, {"source": f'"{second}"'})[1] == {}
    errors = coerce_values(task, {"source": str(tmp_path)})[1]
    assert first.name in errors["source"] and second.name in errors["source"]


def test_package_task_keeps_an_invalid_archive_out_of_the_inbox(monkeypatch, tmp_path):
    path = make_package(tmp_path, "appserver", "3", internal_version="2")
    runner = PackageRunner()
    action, copied = _action(monkeypatch, "usbupdate_packages", runner)
    action.uploader = object()
    journal = action.apply(JournalEntry(action_name=action.id), source=str(path))
    assert journal.status == ActionStatus.FAILED and "VERSION doesn't match" in journal.error
    assert not copied and not any(command.startswith("mv ") for command in runner.commands)
    assert runner.commands[-1].startswith(f"rm -rf {uu.INBOX}/.job-")


def test_package_task_reports_an_updater_refusal(monkeypatch, tmp_path):
    path = make_package(tmp_path, "appserver", "3")
    runner = PackageRunner("appserver: bin/nac-appserver belongs to other, not installed\n")
    action, _ = _action(monkeypatch, "usbupdate_packages", runner)
    action.uploader = object()
    journal = action.apply(JournalEntry(action_name=action.id), source=str(path))
    assert journal.status == ActionStatus.FAILED and path.name in journal.error
    assert journal.after_state["updater result"] == runner.result.strip()


def test_package_task_checks_updater_support_before_uploading(monkeypatch, tmp_path):
    path = make_package(tmp_path, "aanav", "1")
    runner = PackageRunner(ready=False)
    action, copied = _action(monkeypatch, "usbupdate_packages", runner)
    action.uploader = object()
    journal = action.apply(JournalEntry(action_name=action.id), source=str(path))
    assert journal.status == ActionStatus.FAILED and "Set up the USB updater" in journal.error
    assert not copied and runner.commands == [uu.status_command()]


def test_release_task_reviews_installed_apps_and_sends_one_archive(monkeypatch, tmp_path):
    from nac_manager.tasks import get_task

    release = tmp_path / "nac-release-5.tar.gz"
    with tarfile.open(release, "w:gz") as archive:
        for app in uu.APPS:
            package = make_package(tmp_path, app, "5")
            archive.add(package, arcname=package.name)
        version = tarfile.TarInfo("RELEASE")
        version.size = 2
        archive.addfile(version, io.BytesIO(b"5\n"))
    lines = ["NAC release 5", "topswipe: installed 5 (was 4)", "usbupdate: 5 is already installed"]
    for app in ("aanav", "aawifi", "aafs", "appserver", "speedlimit"):
        lines.append(f"{app}: installed 5")
    runner = PackageRunner("\n".join(lines), release=True)
    action, copied = _action(monkeypatch, "usbupdate_packages", runner)
    action.uploader = object()

    values = {"source": str(release)}
    task = get_task("usbupdate_packages")
    review = task.review(values, runner)
    assert "Swipe volume: update 4 to 5" in review and "USB updater: already at 5" in review
    assert "Android Auto turns: install 5 (switched off)" in review   # every app, a new one off
    assert "App service: install 5\n" in review + "\n"
    journal = action.apply(JournalEntry(action_name=action.id), **task.steps[0].params(values))
    assert journal.status == ActionStatus.VERIFIED, journal.error
    assert journal.after_state["release"] == "5"
    assert len(copied) == 1 and copied[0].endswith(release.name)


def test_package_task_sends_a_speed_limit_map(monkeypatch, tmp_path):
    body = b"roads" * 100
    data = uu.MAP_HEADER.pack(b"NACSPEED", 1, 0, b"hungary", 20261215, zlib.crc32(body)) + body
    path = tmp_path / "nac-speedmap-hungary-20261215.dat"
    path.write_bytes(data)
    runner = PackageRunner("speed limit map hungary: installed 20261215 (was 20260101)")
    action, copied = _action(monkeypatch, "usbupdate_packages", runner)
    action.uploader = object()
    journal = action.apply(JournalEntry(action_name=action.id), source=str(path))
    assert journal.status == ActionStatus.VERIFIED, journal.error
    assert copied[0].endswith(path.name)
    runner.result = "nac-speedmap-hungary-20261215.dat: not enough room on the NAC"
    assert action.apply(JournalEntry(action_name=action.id), source=str(path)).status == ActionStatus.FAILED

    path.write_bytes(data[:-1] + b"x")
    with pytest.raises(ValueError, match="damaged"):
        uu.select_packages(str(path))[0].read()
    path.write_bytes(data)
    other = path.rename(tmp_path / "nac-speedmap-austria-20261215.dat")
    with pytest.raises(ValueError, match="doesn't match"):
        uu.select_packages(str(other))[0].read()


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


def test_every_app_but_the_platform_has_a_switch_off_by_default():
    """A release installs every app, so each one must come switched off: its
    first setting is a bool, 0 in its description and in its settings file.
    The NAC settings page switches it on."""
    custom = rf.local_path(uu.CUSTOM)
    assert set(uu.APPS) - set(uu.SWITCHED) == {"appserver", "usbupdate"}
    for app in uu.SWITCHED:
        rows = [line.split() for line in (custom / "share" / app / "settings").read_text(encoding="utf-8").splitlines()
                if line and not line.startswith("#") and "=" not in line.split()[0]]
        key, kind, _, default = rows[0][:4]
        assert (kind, default) == ("bool", "0"), app
        conf = (custom / "etc" / f"{app}.conf").read_text(encoding="utf-8")
        assert f"\n{key}=0 " in conf, (app, key)
