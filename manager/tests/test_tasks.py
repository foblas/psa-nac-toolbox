"""Tests for the curated task catalogue."""

from __future__ import annotations

import nac_manager.app  # noqa: F401  (registers actions)
from nac_manager.actions.registry import get_action_class
from nac_manager.models import DangerLevel, DeviceInfo
from nac_manager.shell.command_runner import CommandRunner
from nac_manager.tasks import TASKS, coerce_values, context_defaults, default_dropbear_path, get_task
from nac_manager.transports.serial_uart import MockTransport


def _runner() -> CommandRunner:
    t = MockTransport()
    t.open()
    return CommandRunner(t)


def test_every_step_references_a_registered_action():
    for task in TASKS:
        for step in task.steps:
            get_action_class(step.action_id)


def test_every_action_is_reachable_from_a_task():
    """A new action needs a Task (Tasks tab) or a reason in NO_TASK."""
    from nac_manager.actions.registry import list_actions
    from nac_manager.tasks import NO_TASK

    registered = {action["id"] for action in list_actions()}
    used = {step.action_id for task in TASKS for step in task.steps}
    assert registered - used - NO_TASK.keys() == set(), "add a Task in tasks.py or a reason in NO_TASK"
    assert NO_TASK.keys() <= registered, "NO_TASK names an action that no longer exists"
    assert not NO_TASK.keys() & used, "NO_TASK names an action a task uses"


def test_every_task_has_a_navigation_entry():
    from nac_manager.tui.task_navigation import APP_GROUPS, SECTIONS, TEXT

    entries = [entry for section in SECTIONS for entry in section.entries]
    assert {entry for entry in entries if entry.startswith("app-")} == {f"app-{app}" for app in APP_GROUPS}
    tasks = [entry for entry in entries if not entry.startswith("app-")]
    tasks.extend(task for group in APP_GROUPS.values() for task in group)
    assert sorted(tasks) == sorted(task.id for task in TASKS), "place each task once in task_navigation.py"
    assert set(tasks) == TEXT.keys()


def test_a_task_left_out_of_the_sections_still_shows():
    from nac_manager.tui.task_navigation import OTHER, SECTIONS, sections

    assert sections([task.id for task in TASKS]) == list(SECTIONS)
    extra = sections([*(task.id for task in TASKS), "new_task"])[-1]
    assert (extra.title, extra.entries) == (OTHER, ("new_task",))


def test_read_only_tasks_only_use_read_only_actions():
    for task in TASKS:
        if task.read_only:
            assert task.danger() == DangerLevel.SAFE, task.id


def test_coerce_types_defaults_and_errors():
    task = get_task("ping")
    values, errors = coerce_values(task, {"host": "192.168.100.3", "count": ""})
    assert errors == {}
    assert values == {"host": "192.168.100.3", "count": 3}

    _, errors = coerce_values(task, {"host": "", "count": "x"})
    assert errors == {"host": "required", "count": "must be a whole number"}


def test_chmod_mode_validation():
    task = get_task("chmod")
    assert coerce_values(task, {"path": "/tmp/x", "mode": "755"})[1] == {}
    assert "mode" in coerce_values(task, {"path": "/tmp/x", "mode": "rwx"})[1]


def test_enable_ssh_plan_and_copy_toggle(tmp_path):
    binary = tmp_path / "dropbearmulti"
    binary.write_bytes(b"\0" * 10)
    task = get_task("enable_ssh")
    raw = {
        "local_path": str(binary), "nac_ip": "192.168.100.29", "source_ip": "192.168.100.3",
        "interface": "unifi0", "ssh_port": "2222", "transfer_port": "9001", "copy_binary": True,
    }
    values, errors = coerce_values(task, raw)
    assert errors == {}
    plans = task.plans(values, _runner())
    assert [s.action_id for s, _ in plans] == ["ssh_storage", "transfer_dropbear", "svc_dropbear", "fw_add_port"]
    plans = plans[1:]
    fw_cmds = " ".join(plans[2][1].nac_commands)
    assert "--dport 2222" in fw_cmds and "192.168.100.3" in fw_cmds
    assert "-p 2222" in " ".join(plans[1][1].nac_commands)
    copy_cmds = " ".join(plans[0][1].nac_commands)
    assert "--dport 9001" in copy_cmds and "(during copy only)" in copy_cmds and "(closed after copy)" in copy_cmds
    assert task.danger(values) == DangerLevel.MEDIUM
    assert "ssh -p 2222 root@192.168.100.29" in task.success_hint(values)

    values["copy_binary"] = False
    assert [s.action_id for s in task.active_steps(values)] == ["ssh_storage", "svc_dropbear", "fw_add_port"]

    # Keep after reboot: no IP-limited rule, the permanent install instead
    values.update(copy_binary=True, permanent=True)
    assert [s.action_id for s in task.active_steps(values)] == [
        "ssh_storage", "transfer_dropbear", "svc_dropbear", "ssh_permanent_install"]
    assert task.danger(values) == DangerLevel.HIGH
    install = task.plans(values, _runner())[-1][1]
    assert any("BLANK PASSWORD" in w and "any address" in w for w in install.warnings)


def test_enable_ssh_missing_binary_is_a_form_error(tmp_path):
    task = get_task("enable_ssh")
    _, errors = coerce_values(task, {"local_path": str(tmp_path / "nope"), "nac_ip": "1.2.3.4",
                                     "source_ip": "1.2.3.5"})
    assert errors == {"local_path": "file not found"}


def test_context_defaults_from_device_info():
    info = DeviceInfo(ip_addresses={"lo": "127.0.0.1", "unifi0": "192.168.100.29"})
    ctx = context_defaults(info)
    assert ctx["nac_ip"] == "192.168.100.29"
    assert ctx["interface"] == "unifi0"
    assert context_defaults(None)["nac_ip"] == ""


def test_enable_ssh_plan_sets_up_ssh_dir_once(tmp_path):
    binary = tmp_path / "dropbearmulti"
    binary.write_bytes(b"\0")
    task = get_task("enable_ssh")
    base = {"local_path": str(binary), "nac_ip": "192.168.100.29", "source_ip": "192.168.100.3"}

    def all_commands(copy: bool) -> list[str]:
        values, errors = coerce_values(task, {**base, "copy_binary": copy})
        assert errors == {}
        return [c for _, plan in task.plans(values, _runner()) for c in plan.nac_commands]

    with_copy = all_commands(True)
    assert sum("mkdir -p /tmp/ssh" in c for c in with_copy) == 1
    assert sum("chmod 755 /tmp/ssh/dropbearmulti" in c for c in with_copy) == 1
    assert sum(c.endswith("ln -sf dropbearmulti dropbear") for c in with_copy) == 1

    without_copy = all_commands(False)  # binary already there: start step prepares it
    assert not any("mkdir" in c for c in without_copy)
    assert sum("chmod 755 /tmp/ssh/dropbearmulti" in c for c in without_copy) == 1


def test_dropbear_start_uses_only_options_the_bundled_binary_supports():
    """The NAC runs the bundled dropbearmulti; its server help is embedded
    in the binary. Every flag we pass must be listed there."""
    import re
    from pathlib import Path

    from nac_manager.actions.services import StartDropbear

    data = Path(default_dropbear_path()).read_bytes()
    start = data.index(b"Dropbear server v")
    help_text = data[start:data.index(b"-V    Version", start)].decode("ascii", "replace")
    supported = set(re.findall(r"^-([A-Za-z])", help_text, re.MULTILINE))

    cmd = StartDropbear._start_command(2222).split(">")[0]
    used = set(re.findall(r"(?:^|\s)-([A-Za-z])\b", cmd))
    assert used and used <= supported, f"unsupported: {used - supported}"


def test_bundled_dropbear_has_tmp_ssh_paths_compiled_in():
    """The root filesystem is read-only, so scp and sftp-server live in
    /tmp/ssh. The bundled build must look there (localoptions.h:
    DEFAULT_PATH / DEFAULT_ROOT_PATH / SFTPSERVER_PATH); a stock build makes
    `scp -O` fail with "scp: not found"."""
    from pathlib import Path

    data = Path(default_dropbear_path()).read_bytes()
    assert b"/tmp/ssh:/usr/sbin:/usr/bin:/sbin:/bin\0" in data  # DEFAULT_ROOT_PATH
    assert b"/tmp/ssh:/usr/bin:/bin\0" in data  # DEFAULT_PATH
    assert b"/tmp/ssh/sftp-server\0" in data  # SFTPSERVER_PATH


def test_session_script_keeps_tmp_ssh_on_path_for_shell_sessions(tmp_path):
    """Write the wrapper with a real shell, then run it like Dropbear does:
    once for a command request and once for a shell session, with an
    /etc/profile that resets PATH like the NAC's does."""
    import os
    import shutil
    import subprocess

    import pytest

    from nac_manager.actions import services

    sh = shutil.which("sh")
    if not sh:
        pytest.skip("no POSIX shell")
    script = tmp_path / "session.sh"
    profile = tmp_path / "profile"
    profile.write_text('PATH="/bin:/usr/bin"\nexport PATH\n')
    cmd = services.StartDropbear._session_script_command().replace(services.SESSION_SCRIPT, script.as_posix())
    subprocess.run([sh, "-c", cmd], check=True)
    assert script.read_text().splitlines() == services.SESSION_SCRIPT_LINES
    assert "-c " + services.SESSION_SCRIPT in services.StartDropbear._start_command(2222)

    body = script.read_text().replace("/etc/profile", profile.as_posix())
    env = {**os.environ, "PATH": "/compiled/in:/usr/bin:/bin"}
    # Command request: runs as is, with Dropbear's (compiled-in) PATH
    out = subprocess.run([sh, "-c", body, "session"], input="", capture_output=True, text=True,
                         env={**env, "SSH_ORIGINAL_COMMAND": 'echo "cmd:$PATH"'}).stdout
    assert out.strip() == "cmd:/compiled/in:/usr/bin:/bin"
    # Shell session (stdin carries the commands, as GUI SCP clients send them)
    out = subprocess.run([sh, "-c", body, "session"], input='echo "shell:$PATH"\n',
                         capture_output=True, text=True, env=env).stdout
    assert out.strip() == "shell:/tmp/ssh:/bin:/usr/bin"


def test_cluster_test_uses_the_firmwares_own_numbers():
    """An empty offset (the default) reaches the action as None: nac-clustertest then
    picks the numbers by the NAC's firmware. 0 is a chosen offset, not "none"."""
    from nac_manager.actions.cluster_test import _offset

    task = get_task("cluster_test")
    for typed, want in ((None, None), ("", None), ("0", 0), ("14", 14)):
        raw = {"nac_ip": "192.0.2.1"} | ({} if typed is None else {"offset": typed})
        values, errors = coerce_values(task, raw)
        assert not errors
        assert _offset(task.steps[0].params(values)) == want
