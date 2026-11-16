"""Reboot the NAC: the command (run under sh with a fake reboot), the
action, the disconnect over SSH and the task."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from nac_manager.actions import reboot as rb
from nac_manager.models import ActionStatus, CommandResult, DangerLevel, JournalEntry

SH = shutil.which("sh")


@pytest.mark.skipif(not SH, reason="no POSIX sh")
def test_command_returns_first_then_reboots(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "setsid").write_text('#!/bin/sh\nexec "$@"\n', newline="\n")
    fake_reboot = tmp_path / "reboot"
    # like nsm-reboot without a bus: records the bus address it got, then fails
    fake_reboot.write_text(f'#!/bin/sh\necho "$DBUS_SYSTEM_BUS_ADDRESS" > "{(tmp_path / "rebooted").as_posix()}"\n'
                           'echo "Failed to connect to dbus."; exit 1\n', newline="\n")
    for f in (bindir / "setsid", fake_reboot):
        f.chmod(0o755)
    env = dict(os.environ, PATH=bindir.as_posix() + os.pathsep + os.environ.get("PATH", ""))
    log = (tmp_path / "reboot.log").as_posix()
    command = rb.reboot_command().replace(rb.REBOOT, fake_reboot.as_posix()).replace(rb.LOG, log)
    start = time.time()
    out = subprocess.run([SH, "-c", command], capture_output=True, text=True, env=env, timeout=30).stdout
    assert rb.MARK in out and time.time() - start < rb.DELAY_S  # didn't wait for the reboot
    assert not (tmp_path / "rebooted").exists()
    for _ in range(50):
        if (tmp_path / "rebooted").exists():
            break
        time.sleep(0.2)
    time.sleep(0.5)  # the log is written after the fake reboot
    assert (tmp_path / "rebooted").read_text().strip() == "unix:path=/run/dbus/system_bus_socket"
    check = rb.check_command().replace(rb.LOG, log).replace(f"sleep {rb.DELAY_S + 3}", "sleep 0")
    out = subprocess.run([SH, "-c", check], capture_output=True, text=True, env=env, timeout=30).stdout
    assert rb.failure(out) == "the reboot command failed (rc 1): Failed to connect to dbus."

    out = subprocess.run([SH, "-c", rb.reboot_command().replace(rb.REBOOT, (tmp_path / "none").as_posix())],
                         capture_output=True, text=True, env=env, timeout=30).stdout
    assert "NAC_REBOOT_MISSING" in out


class _FakeNac:
    """Stands in for the HybridRunner: SSH only."""
    channel = "ssh"
    uart = None
    ssh_target = "192.168.100.29:2222"

    def __init__(self, answer: str = rb.MARK + "\n") -> None:
        self.answer, self.calls, self.closed = answer, [], False

    def run(self, command, timeout=10.0):
        self.calls.append(command)
        return CommandResult(command=command, exit_code=0, stdout=self.answer)

    def describe(self):
        return "SSH " + self.ssh_target

    def close(self):
        self.closed = True


def test_failure():
    assert rb.failure("") == ""                       # no answer: shutting down
    assert rb.failure(rb.CHECKED + "\n") == ""         # not run yet
    assert rb.failure("rc=0\n" + rb.CHECKED) == ""
    assert "rc 1" in rb.failure("Failed to connect to dbus.\nrc=1\n" + rb.CHECKED + "\n")


class _Answers:
    """The request is taken; *check* is the answer to the check (or raised)."""
    def __init__(self, check):
        self.check = check

    def run(self, command, timeout=10.0):
        if rb.CHECKED in command:
            if isinstance(self.check, Exception):
                raise self.check
            return CommandResult(command=command, exit_code=0, stdout=self.check)
        return CommandResult(command=command, exit_code=0, stdout=rb.MARK + "\n")


def test_action_checks_that_the_reboot_started():
    failed = "Failed to connect to dbus.\nrc=1\n" + rb.CHECKED
    j = rb.RebootNac(_Answers(failed)).apply(JournalEntry())  # type: ignore[arg-type]
    assert j.status == ActionStatus.FAILED and "dbus" in j.error
    j = rb.RebootNac(_Answers(ConnectionError("gone"))).apply(JournalEntry())  # type: ignore[arg-type]
    assert j.status == ActionStatus.VERIFIED


def test_action_results():
    j = rb.RebootNac(_FakeNac()).apply(JournalEntry())  # type: ignore[arg-type]
    assert j.status == ActionStatus.VERIFIED
    j = rb.RebootNac(_FakeNac("NAC_REBOOT_MISSING\n")).apply(JournalEntry())  # type: ignore[arg-type]
    assert j.status == ActionStatus.FAILED and "no reboot command" in j.error
    j = rb.RebootNac(_FakeNac("")).apply(JournalEntry())  # type: ignore[arg-type]
    assert j.status == ActionStatus.FAILED and "wasn't started" in j.error


def test_reboot_over_ssh_disconnects(tmp_path):
    from nac_manager.app import NACManager
    from nac_manager.config import AppConfig

    cfg = AppConfig()
    cfg.journal.path = str(tmp_path / "j.db")
    m = NACManager(cfg)
    m.open_journal()
    states = []
    m.set_state_callback(lambda: states.append(m.connected))
    nac = _FakeNac()
    m._runner = nac
    assert m.connected
    entry = m.run_action("nac_reboot")
    assert entry.status == ActionStatus.VERIFIED
    assert not m.connected and nac.closed and states == [False]
    m.close_journal()


def test_task_is_wired():
    import nac_manager.app  # noqa: F401  registers the actions
    from nac_manager.actions.registry import get_action_class
    from nac_manager.tasks import get_task

    task = get_task("reboot")
    assert task.category == "System" and task.steps[0].action_id == "nac_reboot"
    assert get_action_class("nac_reboot").danger == DangerLevel.HIGH  # the Tasks tab asks first
