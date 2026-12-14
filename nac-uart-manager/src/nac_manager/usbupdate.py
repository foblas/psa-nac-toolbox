"""USB updates: the updater on the NAC that installs, updates and removes apps
from a USB stick (start.d/40-usbupdate.sh; see USB_UPDATE_PLAN.md). This module
knows its files, the apps and their files, and the records the updater keeps,
so the manager's own installs can write the same records. The package Task
uses the updater's inbox under custom/.update-inbox/.

On the NAC:
    /Data/mnt-wt/custom/start.d/40-usbupdate.sh    the updater (a loop, started at every boot)
    /Data/mnt-wt/custom/apps/<app>/VERSION         the installed version of each app
    /Data/mnt-wt/custom/apps/<app>/FILES           its files, one path under custom/ per line
    /Data/mnt-wt/custom/update.log                 what each stick did
    /tmp/nac-usbupdate.pid                         pid of the running loop
    /tmp/nac-custom/40-usbupdate.log               its log
"""

from __future__ import annotations

import io
import re
import tarfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from nac_manager.shell.quoting import shell_quote

CUSTOM = "/Data/mnt-wt/custom"
SCRIPT = CUSTOM + "/start.d/40-usbupdate.sh"
APPS_DIR = CUSTOM + "/apps"
UPDATE_LOG = CUSTOM + "/update.log"
PIDFILE = "/tmp/nac-usbupdate.pid"
MANAGER_PIDFILE = "/tmp/nac-usbupdate-manager.pid"
# An updater that takes a release's apps from the archive. Older ones wrote
# nac-usbupdate-release.pid and refuse a release with an app they don't know.
RELEASE_PIDFILE = "/tmp/nac-usbupdate-release2.pid"
INBOX = CUSTOM + "/.update-inbox"
RESULT_NAME = "nac-update-result.txt"
LOG = "/tmp/nac-custom/40-usbupdate.log"
ME = "usbupdate"

# Which files belong to which app, as paths under /Data/mnt-wt/custom (the
# packages of tools/make_usb_update.py hold exactly these). bin/ and start.d/
# are installed executable, etc/ only where it is missing (the user's
# settings), share/ as data that updates (e.g. share/<app>/settings, what the
# NAC settings page shows: NAC_SETTINGS_PLAN.md). Not apps:
# start.d/50-ssh.sh (SSH stays as the manager set it up) and the bench tools
# nac-liveview and nac-vucspy (the manager copies those itself).
APPS: dict[str, list[str]] = {
    "usbupdate": ["start.d/40-usbupdate.sh"],
    # share/appserver/nac-page.js: the NAC settings page (webapp-nac), served by nac-appserver;
    # nac-page.html opens it on its own (file:///Data/mnt-wt/custom/share/appserver/nac-page.html)
    "appserver": ["bin/nac-appserver", "bin/nac-urlpsa", "start.d/60-appserver.sh",
                  "share/appserver/nac-page.js", "share/appserver/nac-page.html"],
    "topswipe": ["bin/nac-topswipe", "start.d/70-topswipe.sh", "etc/topswipe.conf",
                 "share/topswipe/settings"],
    "aanav": ["bin/libnac-aanav.so", "bin/nac-aanavmon", "start.d/65-aanav.sh", "etc/aanav.conf",
              "share/aanav/settings"],
    # wireless Android Auto: its hook is loaded by start.d/65-aanav.sh, which belongs to
    # "aanav" (one app per file): a stick install needs the aanav package too
    "aawifi": ["bin/libnac-aawifi.so", "bin/nac-aawifi", "bin/aawifi-helper.sh", "start.d/66-aawifi.sh",
               "etc/aawifi.conf", "share/aawifi/settings"],
    "aafs": ["bin/libnac-aafs.so", "start.d/64-aafs.sh", "etc/aafs.conf", "share/aafs/settings"],
}
APP_NAMES = {
    "aanav": "Android Auto turns",
    "aawifi": "Wireless Android Auto",
    "aafs": "Android Auto full screen",
    "appserver": "App service",
    "topswipe": "Swipe volume",
    "usbupdate": "USB updater",
}
# The apps with an on/off switch, the first setting of share/<app>/settings,
# off by default (tests/test_usbupdate.py checks it): a release installs every
# app, and the NAC settings page switches them on. The App service (which
# serves that page) and the USB updater have none: they are the platform.
SWITCHED = tuple(app for app, files in APPS.items() if f"share/{app}/settings" in files)

# The version recorded for an app the manager installed: not a number, so any
# package on a stick counts as different and installs.
MANAGER_VERSION = "manager"
PACKAGE_NAME = re.compile(r"nac-update-([a-z0-9][a-z0-9-]*)-([0-9]+)\.tar\.gz")
RELEASE_NAME = re.compile(r"nac-release-([0-9]+)\.tar\.gz")


@dataclass(frozen=True)
class Package:
    path: Path
    app: str
    version: str
    member: str = ""

    @property
    def name(self) -> str:
        return self.member or self.path.name

    def read(self) -> bytes:
        """Check the archive without extracting it on the PC."""
        try:
            if self.member:
                with tarfile.open(self.path, mode="r:gz") as release:
                    member = release.getmember(self.member)
                    if not member.isfile():
                        raise ValueError(f"{self.name}: not a regular file in the release")
                    with release.extractfile(member) as content:
                        data = content.read()
            else:
                data = self.path.read_bytes()
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
                members = {}
                for member in archive:
                    name = member.name.removeprefix("./")
                    path = PurePosixPath(name)
                    if (not (member.isfile() or member.isdir()) or path.is_absolute()
                            or ".." in path.parts or "\r" in name or "\n" in name or name in members):
                        raise ValueError(f"{self.name}: invalid archive entry {member.name!r}")
                    members[name] = member
                for key, value in (("APP", self.app), ("VERSION", self.version)):
                    member = members.get(key)
                    if member is None or not member.isfile():
                        raise ValueError(f"{self.name}: missing {key}")
                    with archive.extractfile(member) as content:
                        if content.readline(256).rstrip(b"\r\n") != value.encode():
                            raise ValueError(f"{self.name}: {key} doesn't match the filename")
        except (tarfile.TarError, EOFError, OSError, KeyError) as exc:
            raise ValueError(f"{self.name}: invalid update archive: {exc}") from exc
        return data

    def confirmed(self, lines: list[str]) -> bool:
        installed = f"{self.app}: installed {self.version}"
        already = f"{self.app}: {self.version} is already installed"
        return any(line in (installed, already) or line.startswith(installed + " (was ") for line in lines)


def release_packages(path: Path, version: str) -> list[Package]:
    packages = [Package(path, app, version, f"nac-update-{app}-{version}.tar.gz") for app in sorted(APPS)]
    names = {"RELEASE", *(package.name for package in packages)}
    try:
        with tarfile.open(path, mode="r:gz") as archive:
            members = archive.getmembers()
            if (len(members) != len(names) or {m.name for m in members} != names
                    or not all(member.isfile() for member in members)):
                raise ValueError(f"{path.name}: expected one package for each NAC app")
            with archive.extractfile("RELEASE") as version_file:
                if version_file.read(len(version) + 2) != f"{version}\n".encode():
                    raise ValueError(f"{path.name}: RELEASE doesn't match the filename")
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise ValueError(f"{path.name}: invalid release archive: {exc}") from exc
    return packages


def select_packages(source: str) -> list[Package]:
    if not source:
        raise ValueError("Enter a package file or folder on this PC")
    # Windows Explorer's Copy as path surrounds the path with quotes.
    source = source.strip().removeprefix('"').removesuffix('"')
    path = Path(source).expanduser()
    if path.is_file():
        if release := RELEASE_NAME.fullmatch(path.name):
            return release_packages(path, release[1])
        files = [path]
    elif path.is_dir():
        files = sorted(p for p in path.glob("nac-update-*.tar.gz") if p.is_file())
    else:
        raise ValueError(f"Package file or folder not found: {path}")
    if not files:
        raise ValueError(f"No NAC update packages in {path}")
    packages = {}
    for file in files:
        name = PACKAGE_NAME.fullmatch(file.name)
        if not name or name[1] == "all":
            raise ValueError(f"Expected a NAC update package or release archive: {file.name}")
        app, version = name.groups()
        if app in packages:
            raise ValueError(f"Select one package for {app}: {packages[app].path.name} and {file.name}")
        packages[app] = Package(file, app, version)
    return list(packages.values())


def files_of(app: str) -> list[str]:
    """The app's files in the order the updater writes FILES (sorted)."""
    return sorted(APPS[app])


# --- commands run on the NAC ---------------------------------------------------------

def record_command(app: str) -> str:
    """Write apps/<app>/ as the updater would after an install: FILES, no
    remove.sh, VERSION last. Prints USB_RECORDED."""
    d = shell_quote(f"{APPS_DIR}/{app}")
    files = " ".join(shell_quote(f) for f in files_of(app))
    return (f"D={d}; mkdir -p \"$D\" && printf '%s\\n' {files} > \"$D/FILES.new\" && "
            'mv -f "$D/FILES.new" "$D/FILES" && rm -f "$D/remove.sh" && '
            f'echo {MANAGER_VERSION} > "$D/VERSION.new" && mv -f "$D/VERSION.new" "$D/VERSION" && '
            "sync && echo USB_RECORDED")


def forget_command(app: str) -> str:
    """Delete apps/<app>/ (the app was removed). Prints USB_FORGOTTEN."""
    return f"rm -rf {shell_quote(f'{APPS_DIR}/{app}')} && echo USB_FORGOTTEN"


def status_command() -> str:
    """Prints UU_INSTALLED if the updater is there, UU_RUNNING=<pid> or
    UU_STOPPED, the inbox and release capabilities, and UU_APP=<app> <version>
    for each app record."""
    p = shell_quote(PIDFILE)
    return (f"[ -f {shell_quote(SCRIPT)} ] && echo UU_INSTALLED; "
            f"pid=$(cat {p} 2>/dev/null); "
            'if [ -n "$pid" ] && grep -q 40-usbupdate /proc/$pid/cmdline 2>/dev/null; '
            f'then echo "UU_RUNNING=$pid"; [ "$pid" = "$(cat {shell_quote(MANAGER_PIDFILE)} 2>/dev/null)" ] '
            '&& echo UU_MANAGER_READY; '
            f'[ "$pid" = "$(cat {shell_quote(RELEASE_PIDFILE)} 2>/dev/null)" ] && echo UU_RELEASE_READY; '
            'else echo UU_STOPPED; fi; '
            f"for d in {shell_quote(APPS_DIR)}/*; do [ -d \"$d\" ] && "
            'echo "UU_APP=${d##*/} $(head -n 1 "$d/VERSION" 2>/dev/null)"; done; true')


def start_command() -> str:
    """Start the loop now the way the boot does (detached, output to its log)."""
    return (f"mkdir -p /tmp/nac-custom && setsid sh {shell_quote(SCRIPT)} > {shell_quote(LOG)} 2>&1 "
            "< /dev/null & sleep 1; " + status_command())


def stop_command() -> str:
    p = shell_quote(PIDFILE)
    return (f"pid=$(cat {p} 2>/dev/null); "
            'if [ -n "$pid" ] && grep -q 40-usbupdate /proc/$pid/cmdline 2>/dev/null; '
            'then kill $pid; sleep 1; echo "UU_STOPPED_PID=$pid"; fi; '
            f"rm -f {p} {shell_quote(MANAGER_PIDFILE)} {shell_quote(RELEASE_PIDFILE)}")


def selftest_command() -> str:
    return f"sh {shell_quote(SCRIPT)} --selftest 2>&1"


def remove_command() -> str:
    files = " ".join(shell_quote(SCRIPT + s) for s in ("", ".bak", ".old", ".tmp"))
    return f"rm -f {files}; {forget_command(ME)}; echo UU_REMOVED"


@dataclass
class Status:
    installed: bool = False
    running: str = ""
    apps: dict[str, str] = field(default_factory=dict)  # app -> recorded version ('' if none)
    manager_ready: bool = False
    release_ready: bool = False


def parse_status(output: str) -> Status:
    s = Status()
    for line in output.splitlines():
        line = line.strip()
        if line == "UU_INSTALLED":
            s.installed = True
        elif line.startswith("UU_RUNNING="):
            s.running = line.split("=", 1)[1]
        elif line == "UU_MANAGER_READY":
            s.manager_ready = True
        elif line == "UU_RELEASE_READY":
            s.release_ready = True
        elif line.startswith("UU_APP="):
            app, _, version = line[7:].partition(" ")
            s.apps[app] = version.strip()
    return s


def record(runner, app: str) -> str:
    """Write the app's record after a manager install; a short note for the
    task's result (a failure doesn't fail the install)."""
    r = runner.run(record_command(app), timeout=10.0)
    if "USB_RECORDED" in r.stdout:
        return f"recorded ({APPS_DIR}/{app}): a USB stick can update or remove it"
    return f"NOT recorded ({r.stdout.strip() or 'no answer'}): USB updates still install over it"


def forget(runner, app: str) -> None:
    runner.run(forget_command(app), timeout=10.0)
