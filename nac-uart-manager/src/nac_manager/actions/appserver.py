"""NAC app service (nac-appserver): install and remove. See nac_manager.appserver."""

from __future__ import annotations

import re
import time
from typing import Any

from nac_manager import appserver as asv
from nac_manager import remote_files
from nac_manager import usbupdate as uu
from nac_manager.actions.base import Action, ActionParam, ActionPlan
from nac_manager.actions.registry import register
from nac_manager.models import ActionStatus, DangerLevel, JournalEntry, Reversibility
from nac_manager.permanent_ssh import parse_status as parse_pssh_status
from nac_manager.permanent_ssh import status_command as pssh_status_command
from nac_manager.shell.quoting import shell_quote


def _fail(journal: JournalEntry, start: float, error: str) -> JournalEntry:
    journal.status = ActionStatus.FAILED
    journal.error = error
    journal.duration = time.time() - start
    return journal


INSTALL_PARAMS: list[ActionParam] = []

# How long the install waits for the service's first check (reading the start
# page and, when it names a bridge, downloading the app over the NAC's Wi-Fi).
FIRST_CHECK_WAIT = 45.0


@register
class InstallAppServer(Action):
    id = "appserver_install"
    name = "Install the app service"
    description = ("Copy nac-appserver, nac-urlpsa and the start-up script to the NAC and start the "
                   "service; it fetches the app from the bridge named in the NAC's start page (needs SSH)")
    category = "custom"
    danger = DangerLevel.LOW
    reversibility = Reversibility.FULLY
    params = INSTALL_PARAMS

    def check(self, **kwargs: Any) -> list[str]:
        missing = [f"{path} isn't built yet: run tools/build_nac.py (see nac_src/BUILD.md)"
                   for path in (asv.BIN, asv.URLPSA_BIN) if not remote_files.local_path(path).is_file()]
        if not remote_files.local_path(asv.PAGE).is_file():
            missing.append(f"{asv.PAGE} isn't built yet: run npm run build in webapp-nac (see webapp-nac/README.md)")
        return missing

    def plan(self, **kwargs: Any) -> ActionPlan:
        return ActionPlan(
            nac_commands=[
                "stop a running nac-appserver",
                f"copy {asv.BIN} and {asv.URLPSA_BIN} (over SSH, SHA-256 checked)",
                f"copy {asv.START}",
                f"copy {asv.PAGE} (the NAC settings page) and {asv.PAGE_LOADER} (opens it on its own)",
                f"start it: sh {asv.START}",
                "wait for its first check: it reads the NAC's start page (URL_PSA) and, when that names "
                f"a bridge, downloads the app from it into {asv.WWW}",
            ],
            undo_commands=["stop it, delete the programs, the start-up script and the app copy"],
            description="NAC app service: the bridge's web app from the NAC itself (ws://127.0.0.1:18300)",
        )

    def _first_check(self) -> str:
        """The service's first check result from its log ('' if none in time)."""
        deadline = time.time() + FIRST_CHECK_WAIT
        while time.time() < deadline:
            log = self._runner.run(f"cat {shell_quote(asv.LOG)} 2>/dev/null", timeout=10.0).stdout
            for line in reversed(log.splitlines()):
                text = line.split("] ", 1)[-1].strip()
                if text.startswith(("start page", "bridge ", "can't run")):
                    return text
            time.sleep(1.0)
        return ""

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        dirs = " ".join(shell_quote(d) for d in ("/Data/mnt-wt/custom/bin", "/Data/mnt-wt/custom/start.d",
                                                 asv.WWW, asv.PAGE.rsplit("/", 1)[0]))
        r = self._runner.run(f"{asv.stop_command()}; mkdir -p {dirs} && echo ok", timeout=15.0)
        if "ok" not in r.stdout:
            return _fail(journal, start, f"Could not prepare the folders: {r.stdout}")

        step = self._add_substep(journal, "copy_files")
        try:
            prog = remote_files.copy(self._runner, asv.BIN, remote_files.read(asv.BIN), "755",
                                     uploader=self.uploader, binary=True)
            remote_files.copy(self._runner, asv.URLPSA_BIN, remote_files.read(asv.URLPSA_BIN), "755",
                              uploader=self.uploader, binary=True)
            script = remote_files.copy(self._runner, asv.START, remote_files.read(asv.START), "755",
                                       uploader=self.uploader)
            # one line of 40 KB or so: over SSH, like a program
            remote_files.copy(self._runner, asv.PAGE, remote_files.read(asv.PAGE), "644",
                              uploader=self.uploader, binary=True)
            remote_files.copy(self._runner, asv.PAGE_LOADER, remote_files.read(asv.PAGE_LOADER), "644",
                              uploader=self.uploader)
        except remote_files.CopyError as e:
            self._complete_substep(step, "error")
            return _fail(journal, start, str(e))
        self._complete_substep(step, "done", program=prog.route)

        step = self._add_substep(journal, "start")
        status = asv.parse_status(self._runner.run(asv.start_command(), timeout=20.0).stdout)
        if not status.running or not status.listening:
            self._complete_substep(step, "error")
            log = self._runner.run(f"tail -n 5 {shell_quote(asv.LOG)}", timeout=5.0).stdout
            return _fail(journal, start, f"nac-appserver didn't start: {log.strip() or 'no log'}")
        self._complete_substep(step, "done", pid=status.running)

        step = self._add_substep(journal, "first_check")
        result = self._first_check()
        status = asv.parse_status(self._runner.run(asv.status_command(), timeout=10.0).stdout)
        self._complete_substep(step, "done" if result else "timeout")

        hook = parse_pssh_status(self._runner.run(pssh_status_command(), timeout=10.0).stdout).hook
        journal.after_state = {
            "running": f"pid {status.running or '?'}, ws://127.0.0.1:{asv.PORT}",
            "program": f"{asv.BIN} ({'updated' if prog.changed else 'unchanged'})",
            "NAC settings page": f"{asv.PAGE}; on its own: {asv.PAGE_LOADER_URL}",
            "first check": result or f"no result within {FIRST_CHECK_WAIT:.0f} s (see {asv.LOG})",
            "app copy": "present" if status.copy else
            "none yet: the service fetches it as soon as the NAC's start page names a bridge "
            "(the bridge's Setup, NAC app), and checks again every 5 minutes",
            "starts at boot": "yes" if hook else
            "NO: the boot hook isn't installed (Enable SSH access with 'Keep after reboot' installs it)",
            "used by": "loader v4 (NACL v4 in the browser's System.Settings key L), which tries this "
                       "service before the bridge",
            "USB updates": uu.record(self._runner, "appserver"),
        }
        if script.backup:
            journal.after_state["replaced (old copy kept)"] = script.backup
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal

    def undo(self, journal: JournalEntry) -> JournalEntry:
        r = self._runner.run(f"{asv.stop_command()}; {asv.remove_command()}", timeout=15.0)
        uu.forget(self._runner, "appserver")
        journal.status = ActionStatus.UNDONE if "AS_REMOVED" in r.stdout else ActionStatus.UNDO_FAILED
        return journal

REMOVE_PARAMS = [ActionParam("keep_copy", "Keep the app copy", type="bool", required=False, default=False)]


@register
class RemoveAppServer(Action):
    id = "appserver_remove"
    name = "Remove the app service"
    description = "Stop nac-appserver and delete it, its start-up script and the app copy"
    category = "custom"
    danger = DangerLevel.LOW
    reversibility = Reversibility.IRREVERSIBLE
    params = REMOVE_PARAMS

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        files = [asv.BIN, asv.URLPSA_BIN, asv.START] + ([] if kwargs.get("keep_copy", False) else [asv.WWW + "/"])
        return ActionPlan(nac_commands=["stop nac-appserver", f"rm {' '.join(files)}"],
                          description="Remove the app service: the NAC loads the app from the bridge again")

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        keep = bool(kwargs.get("keep_copy", False))
        r = self._runner.run(f"{asv.stop_command()}; {asv.remove_command(keep)}", timeout=15.0)
        if "AS_REMOVED" not in r.stdout:
            return _fail(journal, start, f"Removal failed: {r.stdout}")
        uu.forget(self._runner, "appserver")
        stopped = next((line.split("=", 1)[1] for line in r.stdout.splitlines()
                        if line.startswith("AS_STOPPED_PID=")), "")
        journal.after_state = {"stopped": f"pid {stopped}" if stopped else "wasn't running",
                               "app copy": "kept" if keep else "deleted",
                               "the NAC browser": "loads the app from the bridge again"}
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal


ELM327_PARAMS = [
    ActionParam("enabled", "Serve the ELM327 websocket", type="bool", required=False, default=True),
    ActionParam("port", "Port (PyPSADiag: <NAC address>:<port>)", type="int", required=False,
                default=asv.ELM327_DEFAULT_PORT),
    ActionParam("adapter", "ELM327 Bluetooth address (empty: the remembered or only paired one)",
                required=False, default=""),
]
_MAC = re.compile(r"[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}")
# How long the switch waits for the ELM327 to be ready (a cold Bluetooth connect can take a minute).
ELM327_READY_WAIT = 90.0


def load_elm327_values(runner: Any) -> tuple[dict[str, Any] | None, str]:
    """The setting as it is on the NAC now."""
    port, address = asv.parse_websocket(runner.run(asv.websocket_read_command(), timeout=10.0).stdout)
    values = {"enabled": port is not None, "port": port or asv.ELM327_DEFAULT_PORT, "adapter": address}
    return values, (f"on the NAC: websocket on port {port}" if port else "on the NAC: websocket off") + (
        f", adapter {address}" if address else "")


@register
class SetElm327Websocket(Action):
    id = "appserver_elm327"
    name = "ELM327 websocket for PyPSADiag"
    description = ("Switch the app service's ELM327 websocket on or off: when on, the service keeps the "
                   "paired Bluetooth ELM327 ready and PyPSADiag's Websocket mode connects to "
                   "<NAC address>:<port> (needs SSH and the app service)")
    category = "custom"
    danger = DangerLevel.LOW
    reversibility = Reversibility.FULLY
    params = ELM327_PARAMS

    def check(self, **kwargs: Any) -> list[str]:
        problems = [f"{path} isn't built yet: run tools/build_nac.py (see nac_src/BUILD.md)"
                    for path in (asv.BIN,) if not remote_files.local_path(path).is_file()]
        port = int(kwargs.get("port") or asv.ELM327_DEFAULT_PORT)
        if kwargs.get("enabled", True) and not asv.valid_websocket_port(port):
            problems.append(f"port {port}: use 1024..65535, not one of the NAC services' own ports")
        adapter = str(kwargs.get("adapter") or "").strip()
        if adapter and not _MAC.fullmatch(adapter):
            problems.append("the adapter address looks like 00:1D:A5:06:58:A8")
        return problems

    def plan(self, **kwargs: Any) -> ActionPlan:
        on = bool(kwargs.get("enabled", True))
        port = int(kwargs.get("port") or asv.ELM327_DEFAULT_PORT)
        return ActionPlan(
            nac_commands=[
                f"update {asv.BIN} and {asv.START} if they differ (over SSH, SHA-256 checked)",
                "close the firewall for the websocket port set before, if any",
                f"write websocket={port} to {asv.ELM327_CONF}" if on else
                f"remove the websocket line from {asv.ELM327_CONF}",
                f"restart the app service: sh {asv.START}" +
                (f" (opens port {port} in the firewall and runs it with -E auto -D {port})" if on else ""),
            ],
            undo_commands=["switch it the other way with this task"],
            warnings=[f"While on, anyone on the NAC's Wi-Fi can telecode through ws://<NAC>:{port}/ws "
                      "(no login, like the bridge's own diagnostic socket). The service also switches the "
                      "NAC's Bluetooth on to reach the adapter."] if on else [],
            description=(f"ELM327 websocket on, port {port}" if on else "ELM327 websocket off"),
        )

    def _ready_line(self, deadline: float) -> str:
        """The service's last ELM327 line once it says ready, or the last one at the deadline."""
        last = ""
        while time.time() < deadline:
            log = self._runner.run(f"cat {shell_quote(asv.LOG)} 2>/dev/null", timeout=10.0).stdout
            lines = [line.split("] ", 1)[-1].strip() for line in log.splitlines() if "ELM327: " in line]
            if lines:
                last = lines[-1].split("ELM327: ", 1)[1]
                if last.endswith(")") and " ready (" in last:
                    return last
            time.sleep(2.0)
        return last

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        on = bool(kwargs.get("enabled", True))
        port = int(kwargs.get("port") or asv.ELM327_DEFAULT_PORT)
        adapter = str(kwargs.get("adapter") or "").strip().upper()
        r = self._runner.run(asv.status_command() + "; echo AS_DONE", timeout=10.0)
        if "AS_DONE" not in r.stdout:
            return _fail(journal, start, "The NAC didn't answer over SSH")
        if not asv.parse_status(r.stdout).installed:
            return _fail(journal, start, "The app service isn't installed: run App service: install first")

        step = self._add_substep(journal, "update_files")
        try:
            prog = remote_files.copy(self._runner, asv.BIN, remote_files.read(asv.BIN), "755",
                                     uploader=self.uploader, binary=True)
            remote_files.copy(self._runner, asv.START, remote_files.read(asv.START), "755",
                              uploader=self.uploader)
        except remote_files.CopyError as e:
            self._complete_substep(step, "error")
            return _fail(journal, start, str(e))
        self._complete_substep(step, "done", program="updated" if prog.changed else "unchanged")

        step = self._add_substep(journal, "write_setting")
        r = self._runner.run(f"{asv.stop_command()}; {asv.websocket_set_command(port if on else None, adapter)}",
                             timeout=20.0)
        if "ELM_WS_SET" not in r.stdout:
            self._complete_substep(step, "error")
            return _fail(journal, start, f"Could not write {asv.ELM327_CONF}: {r.stdout.strip()}")
        self._complete_substep(step, "done")

        step = self._add_substep(journal, "restart")
        status = asv.parse_status(self._runner.run(asv.start_command(), timeout=20.0).stdout)
        if not status.running or not status.listening:
            self._complete_substep(step, "error")
            log = self._runner.run(f"tail -n 5 {shell_quote(asv.LOG)}", timeout=5.0).stdout
            return _fail(journal, start, f"nac-appserver didn't start: {log.strip() or 'no log'}")
        self._complete_substep(step, "done", pid=status.running)

        journal.after_state = {"app service": f"running, pid {status.running}"}
        if on:
            step = self._add_substep(journal, "elm327_ready")
            ready = self._ready_line(time.time() + ELM327_READY_WAIT)
            listening = f":{port} " in self._runner.run("netstat -lnt 2>/dev/null", timeout=10.0).stdout
            self._complete_substep(step, "done" if " ready (" in ready else "timeout")
            journal.after_state.update({
                "websocket": f"ws://<NAC address>:{port}/ws" + ("" if listening else " (NOT listening: see the log)"),
                "PyPSADiag": f"Websocket, address <NAC address>:{port}",
                "ELM327": ready or f"no word yet after {ELM327_READY_WAIT:.0f} s: the service keeps trying "
                                   f"(see {asv.LOG})",
                "at boot": "on, as long as the app service starts at boot",
            })
        else:
            journal.after_state.update({"websocket": "off (Bluetooth left alone)"})
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal

    def undo(self, journal: JournalEntry) -> JournalEntry:
        r = self._runner.run(f"{asv.stop_command()}; {asv.websocket_set_command(None)}; {asv.start_command()}",
                             timeout=30.0)
        journal.status = ActionStatus.UNDONE if "ELM_WS_SET" in r.stdout else ActionStatus.UNDO_FAILED
        return journal
