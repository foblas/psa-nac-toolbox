"""Install the updater and submit versioned NAC packages from the manager."""

from __future__ import annotations

import time
from typing import Any
from uuid import uuid4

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


PACKAGE_PARAMS = [
    ActionParam("source", "Release, package or folder on this PC", type="package_path"),
    ActionParam("install_all", "Install all apps in a release", type="bool", required=False, default=False),
]


def package_source_errors(values: dict[str, Any]) -> dict[str, str]:
    try:
        uu.select_packages(values.get("source", ""))
    except (OSError, ValueError, RuntimeError) as exc:
        return {"source": str(exc)}
    return {}


def review_package_release(values: dict[str, Any], runner: Any) -> str:
    packages = uu.select_packages(values["source"])
    if not packages[0].member:
        return ""
    result = runner.run(uu.status_command(), timeout=10.0)
    if not result.success:
        raise ValueError(f"Could not check installed apps: {result.stdout.strip()}")
    status = uu.parse_status(result.stdout)
    if not status.release_ready:
        raise ValueError("Set up the USB updater in Apps & updates before applying a release")
    return describe_package_release(packages, status.apps, values.get("install_all", False))


def describe_package_release(packages: list[uu.Package], installed: dict[str, str], install_all: bool) -> str:
    targets = uu.release_targets(packages, installed, install_all)
    lines = [f"NAC release {packages[0].version}"]
    for package in packages:
        old = installed.get(package.app)
        if package not in targets:
            operation = "skip (not installed)"
        elif old == package.version:
            operation = f"already at {old}"
        elif old:
            operation = f"update {old} to {package.version}"
        else:
            operation = f"install {package.version}"
        lines.append(f"  {uu.APP_NAMES.get(package.app, package.app)}: {operation}")
    return "\n".join(lines)


@register
class UpdatePackages(Action):
    id = "usbupdate_packages"
    name = "Install or update NAC packages"
    description = "Send versioned update packages over SSH and apply them using the NAC updater"
    category = "custom"
    danger = DangerLevel.MEDIUM
    reversibility = Reversibility.PARTIAL
    needs_console = False
    params = PACKAGE_PARAMS

    def check(self, **kwargs: Any) -> list[str]:
        return list(package_source_errors(kwargs).values())

    def plan(self, **kwargs: Any) -> ActionPlan:
        packages = uu.select_packages(kwargs.get("source", ""))
        description = "Install or update versioned packages and retain existing app settings"
        commands = [f"upload and check {package.name} over SSH" for package in packages]
        if packages[0].member:
            mode = "install all apps" if kwargs.get("install_all") else "update installed apps"
            description = f"NAC release {packages[0].version} · {mode}"
            commands = [f"{uu.APP_NAMES.get(package.app, package.app)} {package.version}" for package in packages]
        commands.append("submit the selected packages to the running updater and read its result")
        return ActionPlan(
            nac_commands=commands,
            warnings=["Use packages from a source you trust. Updating an app can restart its service."],
            description=description,
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        status = kwargs.get("status")
        log = kwargs.get("log")

        def phase(message: str) -> None:
            if status:
                status(message)
            if log:
                log(message)

        def upload(path: str, data: bytes, label: str) -> None:
            phase(f"Uploading {label} over SSH ({len(data) / 1024:,.1f} KiB)…")
            upload_start = time.monotonic()
            verify_start = upload_start

            def uploaded() -> None:
                nonlocal verify_start
                if log:
                    log(f"SSH upload finished in {time.monotonic() - upload_start:.1f}s")
                phase(f"Verifying {label} checksum…")
                verify_start = time.monotonic()

            remote_files.copy(self._runner, path, data, "600", uploader=self.uploader,
                              binary=True, on_uploaded=uploaded)
            if log:
                log(f"Checksum verification and staging finished in {time.monotonic() - verify_start:.1f}s")

        if self.uploader is None:
            return _fail(journal, start, "Connect to the NAC over SSH to upload packages")
        phase("Checking packages and updater…")
        try:
            packages = uu.select_packages(kwargs.get("source", ""))
        except (OSError, ValueError, RuntimeError) as exc:
            return _fail(journal, start, str(exc))

        running = self._runner.run(uu.status_command(), timeout=10.0)
        if not running.success:
            return _fail(journal, start, f"Could not check the updater on the NAC: {running.stdout.strip()}")
        updater = uu.parse_status(running.stdout)
        if not updater.manager_ready:
            return _fail(journal, start, "Set up the USB updater in Apps & updates before applying packages")
        release = packages[0].version if packages[0].member else ""
        install_all = kwargs.get("install_all", False)
        if release and not updater.release_ready:
            return _fail(journal, start, "Set up the USB updater in Apps & updates before applying a release")

        job = f"job-{uuid4().hex}"
        stage = f"{uu.INBOX}/.{job}"
        submitted = f"{uu.INBOX}/{job}"
        stage_q, submitted_q = shell_quote(stage), shell_quote(submitted)
        result_q = shell_quote(f"{submitted}/{uu.RESULT_NAME}")
        complete = False
        try:
            ready = self._runner.run(f"(umask 077; mkdir -p {shell_quote(uu.INBOX)} && mkdir {stage_q})")
            if not ready.success:
                return _fail(journal, start, f"Could not prepare the package inbox: {ready.stdout.strip()}")
            if release:
                path = packages[0].path
                upload(f"{stage}/{path.name}", path.read_bytes(), f"release {release}")
                if install_all:
                    marker = self._runner.run(f"touch {shell_quote(f'{stage}/{uu.INSTALL_ALL}')}")
                    if not marker.success:
                        return _fail(journal, start, "Could not set the release to install all apps")
            else:
                for index, package in enumerate(packages, 1):
                    upload(f"{stage}/{package.name}", package.read(),
                           f"package {index}/{len(packages)} ({package.app})")
            phase("Submitting update to the NAC…")
            publish = self._runner.run(f"mv {stage_q} {submitted_q}", timeout=10.0)
            if not publish.success:
                return _fail(journal, start, f"Could not confirm submission of {job}: {publish.stdout.strip()}")

            waiting = "Waiting for the NAC to install updates and check services"
            phase(f"{waiting}…")
            submitted_at = time.monotonic()
            deadline = submitted_at + 60 + 25 * len(packages)
            while time.monotonic() < deadline:
                result = self._runner.run(f"cat {result_q} 2>/dev/null", timeout=8.0)
                if result.success and result.stdout.strip():
                    complete = True
                    break
                time.sleep(2)
                if status:
                    elapsed = int(time.monotonic() - submitted_at)
                    status(f"{waiting}… {elapsed}s")
            if not complete:
                return _fail(journal, start, f"No result for {job} yet. Check {uu.UPDATE_LOG} before retrying.")

            phase("Checking update results…")
            journal.after_state = {"updater result": result.stdout.strip()}
            lines = [line.strip() for line in result.stdout.splitlines()]
            if release:
                journal.after_state["release"] = release
            unconfirmed = [p.name for p in packages if not p.confirmed(lines) and not (
                release and not install_all and f"{p.app}: skipped (not installed)" in lines
            )]
            if unconfirmed:
                return _fail(journal, start, "Updater did not confirm: " + ", ".join(unconfirmed))
        except (OSError, ValueError, remote_files.CopyError) as exc:
            return _fail(journal, start, str(exc))
        finally:
            # A submitted job may still be in use after a timeout or disconnect.
            cleanup = submitted_q if complete else stage_q
            self._runner.run(f"rm -rf {cleanup}", timeout=10.0)

        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal


@register
class InstallUsbUpdate(Action):
    id = "usbupdate_install"
    name = "Install USB updates"
    description = ("Copy the USB updater (start.d/40-usbupdate.sh) to the NAC and start it: from then on "
                   "the NAC installs, updates and removes apps from a USB stick")
    category = "custom"
    danger = DangerLevel.LOW
    reversibility = Reversibility.FULLY
    params: list = []

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        return ActionPlan(
            nac_commands=[
                f"copy {uu.SCRIPT} (SHA-256 checked; over SSH or the console)",
                f"write its record: {uu.APPS_DIR}/{uu.ME}/FILES and VERSION",
                "stop a running updater, start the new one (it checks the sticks every 5 s)",
                f"run its self-test: sh {uu.SCRIPT} --selftest",
            ],
            undo_commands=["stop it and delete it (USB updates: remove)"],
            warnings=["Anyone who can plug a USB stick into the car can then install programs that run "
                      "as root on the NAC (no signature; see USB_UPDATE_PLAN.md)."],
            description="USB updates: install, update and remove NAC apps from a USB stick",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        journal.status = ActionStatus.RUNNING
        r = self._runner.run(f"mkdir -p {shell_quote(uu.CUSTOM + '/start.d')} && echo UU_DIR", timeout=10.0)
        if "UU_DIR" not in r.stdout:
            return _fail(journal, start, f"Could not prepare the folder: {r.stdout.strip()}")

        step = self._add_substep(journal, "copy_script")
        try:
            script = remote_files.copy(self._runner, uu.SCRIPT, remote_files.read(uu.SCRIPT), "755",
                                       uploader=self.uploader)
        except remote_files.CopyError as e:
            self._complete_substep(step, "error")
            return _fail(journal, start, str(e))
        self._complete_substep(step, "done", route=script.route)

        record = uu.record(self._runner, uu.ME)

        step = self._add_substep(journal, "start")
        self._runner.run(uu.stop_command(), timeout=15.0)
        status = uu.parse_status(self._runner.run(uu.start_command(), timeout=20.0).stdout)
        if not status.running:
            self._complete_substep(step, "error")
            log = self._runner.run(f"tail -n 5 {shell_quote(uu.LOG)}", timeout=5.0).stdout
            return _fail(journal, start, f"The updater didn't start: {log.strip() or 'no log'}")
        self._complete_substep(step, "done", pid=status.running)

        selftest = self._runner.run(uu.selftest_command(), timeout=15.0).stdout.strip()
        hook = parse_pssh_status(self._runner.run(pssh_status_command(), timeout=10.0).stdout).hook
        others = {a: v for a, v in status.apps.items() if a != uu.ME}
        journal.after_state = {
            "running": f"pid {status.running}, checks the USB sticks every 5 s",
            "updater": f"{uu.SCRIPT} ({'updated' if script.changed else 'unchanged'})",
            "self-test": selftest.splitlines()[-1] if selftest else "no answer",
            "record": record,
            "apps known": ", ".join(f"{a} ({v or 'no version'})" for a, v in sorted(others.items()))
            or "none yet (App service and Swipe volume installs record theirs)",
            "starts at boot": "yes" if hook else
            "NO: the boot hook isn't installed (Enable SSH access with 'Keep after reboot' installs it)",
            "packages": "python tools/make_usb_update.py <app> <version> (see USB_UPDATE_PLAN.md)",
        }
        if script.backup:
            journal.after_state["replaced (old copy kept)"] = script.backup
        if "selftest: ok" not in selftest:
            journal.after_state["warning"] = "the self-test didn't pass: see above"
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal

    def undo(self, journal: JournalEntry) -> JournalEntry:
        r = self._runner.run(f"{uu.stop_command()}; {uu.remove_command()}", timeout=15.0)
        journal.status = ActionStatus.UNDONE if "UU_REMOVED" in r.stdout else ActionStatus.UNDO_FAILED
        return journal


@register
class RemoveUsbUpdate(Action):
    id = "usbupdate_remove"
    name = "Remove USB updates"
    description = "Stop the USB updater and delete it; the apps it installed stay"
    category = "custom"
    danger = DangerLevel.LOW
    reversibility = Reversibility.IRREVERSIBLE
    params: list = []

    def check(self, **kwargs: Any) -> list[str]:
        return []

    def plan(self, **kwargs: Any) -> ActionPlan:
        return ActionPlan(
            nac_commands=["stop the updater", f"rm {uu.SCRIPT} (and .bak/.old copies)",
                          f"rm -r {uu.APPS_DIR}/{uu.ME}"],
            description="Remove USB updates: sticks are ignored again; installed apps and their records stay",
        )

    def apply(self, journal: JournalEntry, **kwargs: Any) -> JournalEntry:
        start = time.time()
        r = self._runner.run(f"{uu.stop_command()}; {uu.remove_command()}", timeout=15.0)
        if "UU_REMOVED" not in r.stdout:
            return _fail(journal, start, f"Removal failed: {r.stdout.strip()}")
        stopped = next((line.split("=", 1)[1] for line in r.stdout.splitlines()
                        if line.startswith("UU_STOPPED_PID=")), "")
        journal.after_state = {"stopped": f"pid {stopped}" if stopped else "wasn't running",
                               "apps": f"left as they are (their records stay in {uu.APPS_DIR})"}
        journal.status = ActionStatus.VERIFIED
        journal.duration = time.time() - start
        return journal
