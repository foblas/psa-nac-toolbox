"""Managed service lifecycle actions: netcat shell, Dropbear SSH, FTP, HTTP."""

from __future__ import annotations

import re
import time
from typing import Any

from nac_manager.actions.base import Action, ActionParam, ActionPlan
from nac_manager.actions.registry import register
from nac_manager.models import (
    ActionStatus,
    DangerLevel,
    JournalEntry,
    Reversibility,
)
from nac_manager.shell.quoting import shell_quote, validate_port


@register
class StartNetcatShell(Action):
    id = "svc_nc_shell"
    name = "Start netcat raw shell"
    description = "Start a persistent BusyBox nc listener with /bin/sh (no auth, no PTY)"
    category = "services"
    danger = DangerLevel.HIGH
    reversibility = Reversibility.FULLY
    params = [
        ActionParam("port", "TCP port for the shell listener", type="int", required=False, default=23),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        issues = []
        port = int(kwargs.get("port", 23))
        try:
            validate_port(port)
        except ValueError as e:
            issues.append(str(e))
        return issues

    def plan(self, **kwargs: Any) -> ActionPlan:
        port = int(kwargs.get("port", 23))
        return ActionPlan(
            nac_commands=[f"busybox nc -ll -p {port} -e /bin/sh &"],
            undo_commands=["kill <PID>"],
            warnings=[
                "Raw TCP shell with NO authentication",
                "Anyone on the network can connect",
            ],
            description=f"Start persistent nc shell listener on port {port}",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        port = validate_port(int(kwargs.get("port", 23)))
        journal.status = ActionStatus.RUNNING
        start = time.time()

        step = self._add_substep(journal, "start_listener")
        r = self._runner.run_background(f"busybox nc -ll -p {port} -e /bin/sh", timeout=5.0)
        journal.commands.append({"command": r.command, "exit_code": r.exit_code})

        pid = None
        if r.success:
            for line in r.stdout.strip().split("\n"):
                line = line.strip()
                if line.isdigit():
                    pid = int(line)
                    break

        if not pid:
            self._complete_substep(step, "error")
            journal.status = ActionStatus.FAILED
            journal.error = f"Could not capture PID: {r.stdout}"
            journal.duration = time.time() - start
            return journal
        self._complete_substep(step, "done", pid=pid)

        # Verify it's listening
        step = self._add_substep(journal, "verify_listening")
        time.sleep(0.5)
        r = self._runner.run(f"netstat -lnt 2>/dev/null | grep ':{port} '", timeout=5.0)
        listening = r.success and str(port) in r.stdout
        self._complete_substep(step, "done" if listening else "warning")

        journal.resources = {"pid": pid, "port": port}
        journal.undo_plan = f"kill {pid}"
        journal.reversibility = Reversibility.FULLY
        journal.duration = time.time() - start
        journal.status = ActionStatus.VERIFIED if listening else ActionStatus.PARTIALLY_APPLIED
        return journal

    def undo(self, journal: JournalEntry) -> JournalEntry:
        pid = journal.resources.get("pid")
        if not pid:
            journal.status = ActionStatus.UNDO_FAILED
            journal.error = "No PID recorded"
            return journal

        # Verify process identity before killing
        r = self._runner.run(f"cat /proc/{pid}/cmdline 2>/dev/null | tr '\\0' ' '", timeout=3.0)
        if r.success and "nc" in r.stdout:
            r = self._runner.run(f"kill {pid}", timeout=3.0)
            journal.status = ActionStatus.UNDONE if r.success else ActionStatus.UNDO_FAILED
        else:
            journal.status = ActionStatus.UNDO_FAILED
            journal.error = f"PID {pid} is not a nc process (may have exited)"
        return journal


DROPBEAR_LOG = "/tmp/ssh/dropbear.log"
DROPBEAR_PID = "/tmp/ssh/dropbear.pid"

# scp needs `scp` (and SFTP needs sftp-server) on the session PATH, but the
# root filesystem is read-only, so they live in /tmp/ssh:
# - Command requests (`scp -O`, `ssh host cmd`) get Dropbear's compiled-in
#   PATH; the bundled dropbearmulti is built with /tmp/ssh first in
#   DEFAULT_PATH/DEFAULT_ROOT_PATH and SFTPSERVER_PATH /tmp/ssh/sftp-server
#   (checked in tests/test_tasks.py).
# - Shell sessions are login shells, and the NAC's read-only /etc/profile
#   resets PATH to /bin:/usr/bin:/sbin:/usr/sbin. GUI SCP clients
#   (WinSCP, Far Manager's NetBox) run scp inside such a shell, so every
#   session goes through SESSION_SCRIPT (dropbear -c): commands run as is,
#   shells get /etc/profile once plus /tmp/ssh on PATH, then a shell that
#   does not reread the profile.
SESSION_SCRIPT = "/tmp/ssh/session.sh"
SESSION_SCRIPT_LINES = [
    "#!/bin/sh",
    '[ -n "$SSH_ORIGINAL_COMMAND" ] && exec /bin/sh -c "$SSH_ORIGINAL_COMMAND"',
    ". /etc/profile",
    "PATH=/tmp/ssh:$PATH; export PATH",
    "exec /bin/sh",
]


@register
class StartDropbear(Action):
    id = "svc_dropbear"
    prefer_uart = True
    name = "Start Dropbear SSH"
    description = "Set up and start Dropbear SSH server from /tmp/ssh"
    category = "services"
    danger = DangerLevel.MEDIUM
    reversibility = Reversibility.FULLY
    params = [
        ActionParam("port", "SSH port", type="int", required=False, default=2222),
        ActionParam("use_multi", "Use dropbearmulti with symlinks", type="bool", required=False, default=True),
        ActionParam("prepare", "Set permissions and symlinks first (skip if just deployed)",
                    type="bool", required=False, default=True),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        issues = []
        r = self._runner.run("test -f /tmp/ssh/dropbearmulti || test -f /tmp/ssh/dropbear && echo exists", timeout=3.0)
        if "exists" not in r.stdout:
            issues.append("Dropbear binary not found in /tmp/ssh — transfer it first")
        return issues

    def plan(self, **kwargs: Any) -> ActionPlan:
        port = int(kwargs.get("port", 2222))
        cmds = self._prepare_commands(kwargs.get("use_multi", True)) if kwargs.get("prepare", True) else []
        cmds.extend([
            "test -f /tmp/ssh/hostkey || /tmp/ssh/dropbearkey -t ed25519 -f /tmp/ssh/hostkey",
            self._session_script_command(),
            self._STOP_PREVIOUS,
            self._start_command(port),
        ])
        return ActionPlan(
            nac_commands=cmds,
            undo_commands=[
                "kill $(cat /tmp/ssh/dropbear.pid)",
            ],
            description=f"Start Dropbear SSH on port {port} (blank password auth)",
            warnings=["SSH with blank root password — use only on isolated test network"],
        )

    @staticmethod
    def _start_command(port: int) -> str:
        # -B: allow blank password, -P: pid file, -c: every session through
        # SESSION_SCRIPT. No -E: this build has no syslog and always logs to
        # stderr, which in the background would be the serial console, so
        # send it to a log file instead.
        return (f"/tmp/ssh/dropbear -B -p {port} -r /tmp/ssh/hostkey -P {DROPBEAR_PID}"
                f" -c {SESSION_SCRIPT} >{DROPBEAR_LOG} 2>&1")

    @staticmethod
    def _session_script_command() -> str:
        lines = " ".join(shell_quote(line) for line in SESSION_SCRIPT_LINES)
        return f"printf '%s\\n' {lines} > {SESSION_SCRIPT} && chmod 755 {SESSION_SCRIPT}"

    # Stop a server we started earlier (only if the pid really is dropbear),
    # so running the task again restarts it instead of failing on a busy port.
    _STOP_PREVIOUS = (
        f"p=$(cat {DROPBEAR_PID} 2>/dev/null); "
        'if [ -n "$p" ] && grep -q dropbear /proc/$p/cmdline 2>/dev/null; '
        'then kill $p; sleep 1; fi'
    )

    @staticmethod
    def _prepare_commands(use_multi: bool) -> list[str]:
        """Permissions and symlinks; the binary is already in /tmp/ssh (see check)."""
        if not use_multi:
            return ["chmod 755 /tmp/ssh/dropbear /tmp/ssh/dropbearkey"]
        return [
            "chmod 755 /tmp/ssh/dropbearmulti",
            "cd /tmp/ssh && for a in dropbear dropbearkey scp dbclient; do ln -sf dropbearmulti $a; done",
            "ln -sf /tmp/ssh/scp /tmp/scp",
        ]

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        port = validate_port(int(kwargs.get("port", 2222)))
        journal.status = ActionStatus.RUNNING
        start = time.time()

        if kwargs.get("prepare", True):
            step = self._add_substep(journal, "prepare")
            for cmd in self._prepare_commands(kwargs.get("use_multi", True)):
                r = self._runner.run(f"{cmd} 2>/dev/null", timeout=5.0)
                journal.commands.append({"command": cmd, "exit_code": r.exit_code})
            self._complete_substep(step, "done")

        # Generate host key if needed
        step = self._add_substep(journal, "generate_hostkey")
        r = self._runner.run("test -f /tmp/ssh/hostkey && echo exists || echo missing", timeout=3.0)
        if "missing" in r.stdout:
            r = self._runner.run("/tmp/ssh/dropbearkey -t ed25519 -f /tmp/ssh/hostkey", timeout=10.0)
            journal.commands.append({"command": r.command, "exit_code": r.exit_code})
            if not r.success:
                self._complete_substep(step, "error")
                journal.status = ActionStatus.FAILED
                journal.error = f"Key generation failed: {r.stdout}"
                journal.duration = time.time() - start
                return journal
        self._complete_substep(step, "done")

        # Session wrapper (PATH for scp in shell sessions)
        step = self._add_substep(journal, "session_script")
        r = self._runner.run(self._session_script_command(), timeout=5.0)
        journal.commands.append({"command": r.command, "exit_code": r.exit_code})
        if not r.success:
            self._complete_substep(step, "error")
            journal.status = ActionStatus.FAILED
            journal.error = f"Could not write {SESSION_SCRIPT}: {r.stdout}"
            journal.duration = time.time() - start
            return journal
        self._complete_substep(step, "done")

        # Stop a previous instance of ours so a re-run restarts the server
        step = self._add_substep(journal, "stop_previous")
        self._runner.run(self._STOP_PREVIOUS, timeout=5.0)
        self._complete_substep(step, "done")

        # Start dropbear
        step = self._add_substep(journal, "start_dropbear")
        r = self._runner.run(
            self._start_command(port),
            timeout=10.0,
        )
        journal.commands.append({"command": r.command, "exit_code": r.exit_code})
        if not r.success:
            self._complete_substep(step, "error")
            journal.status = ActionStatus.FAILED
            log_tail = self._runner.run(f"tail -n 15 {DROPBEAR_LOG}", timeout=3.0).stdout
            journal.error = f"Dropbear start failed (exit {r.exit_code}): {log_tail or r.stdout}"
            journal.duration = time.time() - start
            return journal
        self._complete_substep(step, "done")

        # Get PID
        time.sleep(0.5)
        r = self._runner.run("cat /tmp/ssh/dropbear.pid 2>/dev/null", timeout=3.0)
        pid = None
        if r.success and r.stdout.strip().isdigit():
            pid = int(r.stdout.strip())

        # Verify listening
        step = self._add_substep(journal, "verify_listening")
        r = self._runner.run(f"netstat -lnt 2>/dev/null | grep ':{port} '", timeout=5.0)
        listening = r.success and str(port) in r.stdout
        self._complete_substep(step, "done" if listening else "warning")

        journal.resources = {"pid": pid, "port": port, "pid_file": "/tmp/ssh/dropbear.pid"}
        journal.undo_plan = "kill $(cat /tmp/ssh/dropbear.pid)"
        journal.reversibility = Reversibility.FULLY
        journal.duration = time.time() - start
        journal.status = ActionStatus.VERIFIED if listening else ActionStatus.PARTIALLY_APPLIED
        return journal

    def undo(self, journal: JournalEntry) -> JournalEntry:
        pid = journal.resources.get("pid")
        pid_file = journal.resources.get("pid_file", "/tmp/ssh/dropbear.pid")

        # Try PID file first, then recorded PID
        if pid_file:
            r = self._runner.run(f"cat {pid_file} 2>/dev/null", timeout=3.0)
            if r.success and r.stdout.strip().isdigit():
                pid = int(r.stdout.strip())

        if not pid:
            journal.status = ActionStatus.UNDO_FAILED
            journal.error = "No PID available"
            return journal

        r = self._runner.run(f"cat /proc/{pid}/cmdline 2>/dev/null | tr '\\0' ' '", timeout=3.0)
        if r.success and "dropbear" in r.stdout:
            r = self._runner.run(f"kill {pid}", timeout=3.0)
            journal.status = ActionStatus.UNDONE if r.success else ActionStatus.UNDO_FAILED
        else:
            journal.status = ActionStatus.UNDO_FAILED
            journal.error = f"PID {pid} is not dropbear"
        return journal


@register
class StartFtpServer(Action):
    id = "svc_ftp"
    name = "Start FTP server (experimental)"
    description = "Start BusyBox ftpd via nc wrapper (PASV may not work)"
    category = "services"
    danger = DangerLevel.MEDIUM
    reversibility = Reversibility.FULLY
    params = [
        ActionParam("port", "FTP control port", type="int", required=False, default=2121),
        ActionParam("root_dir", "FTP root directory", required=False, default="/tmp"),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        issues = []
        r = self._runner.run("busybox ftpd --help 2>&1 | head -1", timeout=3.0)
        if not r.success or "ftpd" not in r.stdout.lower():
            issues.append("BusyBox ftpd applet not available")
        return issues

    def plan(self, **kwargs: Any) -> ActionPlan:
        port = int(kwargs.get("port", 2121))
        root = kwargs.get("root_dir", "/tmp")
        return ActionPlan(
            nac_commands=[
                f"cat > /tmp/ftp-session.sh <<'EOS'\n#!/bin/sh\nexec busybox ftpd -w -v {root}\nEOS",
                "chmod 755 /tmp/ftp-session.sh",
                f"busybox nc -ll -p {port} -e /tmp/ftp-session.sh &",
            ],
            undo_commands=["kill <PID>", "rm /tmp/ftp-session.sh"],
            warnings=[
                "EXPERIMENTAL: PASV advertises 0.0.0.0, directory listing may fail in clients",
                "Anonymous FTP with write access",
            ],
            description=f"Start FTP on port {port} serving {root} (nc wrapper, PASV broken)",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        port = validate_port(int(kwargs.get("port", 2121)))
        root = kwargs.get("root_dir", "/tmp")
        journal.status = ActionStatus.RUNNING
        start = time.time()

        # Create wrapper script
        step = self._add_substep(journal, "create_script")
        script = f"#!/bin/sh\nexec busybox ftpd -w -v {root}\n"
        r = self._runner.run(
            f"printf '%s' '{script}' > /tmp/ftp-session.sh && chmod 755 /tmp/ftp-session.sh",
            timeout=5.0,
        )
        self._complete_substep(step, "done" if r.success else "error")

        # Start listener
        step = self._add_substep(journal, "start_listener")
        r = self._runner.run_background(f"busybox nc -ll -p {port} -e /tmp/ftp-session.sh", timeout=5.0)
        journal.commands.append({"command": r.command, "exit_code": r.exit_code})
        pid = None
        for line in r.stdout.strip().split("\n"):
            if line.strip().isdigit():
                pid = int(line.strip())
                break
        self._complete_substep(step, "done" if pid else "error", pid=pid)

        journal.resources = {"pid": pid, "port": port, "script": "/tmp/ftp-session.sh"}
        journal.undo_plan = f"kill {pid}; rm /tmp/ftp-session.sh"
        journal.reversibility = Reversibility.FULLY
        journal.duration = time.time() - start
        journal.status = ActionStatus.VERIFIED if pid else ActionStatus.FAILED
        return journal

    def undo(self, journal: JournalEntry) -> JournalEntry:
        pid = journal.resources.get("pid")
        if pid:
            self._runner.run(f"kill {pid} 2>/dev/null", timeout=3.0)
        script = journal.resources.get("script", "/tmp/ftp-session.sh")
        self._runner.run(f"rm -f {script}", timeout=3.0)
        journal.status = ActionStatus.UNDONE
        return journal


@register
class StopManagedService(Action):
    id = "svc_stop"
    name = "Stop managed service"
    description = "Stop a service by its recorded PID (after verifying process identity)"
    category = "services"
    danger = DangerLevel.LOW
    reversibility = Reversibility.PARTIAL
    params = [
        ActionParam("pid", "Process ID to stop", type="int"),
        ActionParam("expected_name", "Expected process name substring for verification", required=False, default=""),
    ]

    def check(self, **kwargs: Any) -> list[str]:
        pid = kwargs.get("pid")
        if not pid:
            return ["No PID specified"]
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        pid = int(kwargs["pid"])
        return ActionPlan(
            nac_commands=[f"kill {pid}"],
            description=f"Stop process {pid} after identity verification",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        pid = int(kwargs["pid"])
        expected = kwargs.get("expected_name", "")
        journal.status = ActionStatus.RUNNING
        start = time.time()

        # Verify process identity
        step = self._add_substep(journal, "verify_identity")
        r = self._runner.run(f"cat /proc/{pid}/cmdline 2>/dev/null | tr '\\0' ' '", timeout=3.0)
        if not r.success or not r.stdout.strip():
            self._complete_substep(step, "error")
            journal.status = ActionStatus.FAILED
            journal.error = f"Process {pid} not found (may have already exited)"
            journal.duration = time.time() - start
            return journal

        if expected and expected not in r.stdout:
            self._complete_substep(step, "error")
            journal.status = ActionStatus.FAILED
            journal.error = f"PID {pid} is '{r.stdout.strip()}', expected '{expected}'"
            journal.duration = time.time() - start
            return journal
        self._complete_substep(step, "done", cmdline=r.stdout.strip())

        journal.before_state = {"cmdline": r.stdout.strip()}

        step = self._add_substep(journal, "kill")
        r = self._runner.run(f"kill {pid}", timeout=3.0)
        journal.commands.append({"command": r.command, "exit_code": r.exit_code})
        self._complete_substep(step, "done" if r.success else "error")

        journal.resources = {"pid": pid}
        journal.duration = time.time() - start
        journal.status = ActionStatus.VERIFIED if r.success else ActionStatus.FAILED
        journal.reversibility = Reversibility.PARTIAL
        return journal
