"""User-facing organization and descriptions for the Tasks tab."""

from __future__ import annotations

from dataclasses import dataclass

from nac_manager.usbupdate import APP_NAMES

UPDATE_TASK = "usbupdate_packages"
APP_GROUPS = {
    "topswipe": ("topswipe_install", "topswipe_settings", "topswipe_remove"),
    "aanav": ("aanav_install", "aanav_settings", "aanav_remove"),
    "aawifi": ("aawifi_install", "aawifi_settings", "aawifi_events", "aawifi_remove"),
    "aafs": ("aafs_install", "aafs_settings", "aafs_remove"),
    "appserver": ("appserver_install", "appserver_elm327", "appserver_remove"),
    "usbupdate": ("usbupdate_install", "usbupdate_remove"),
}
TASK_APP = {task: app for app, tasks in APP_GROUPS.items() for task in tasks}


@dataclass(frozen=True)
class Section:
    title: str
    entries: tuple[str, ...]


# Every task in nac_manager.tasks.TASKS belongs in exactly one place: an entry
# here or a task of an APP_GROUPS app (tests/test_tasks.py checks it). A task
# left out still shows, under OTHER, so a new one is never hidden.
SECTIONS = (
    Section("Connect", ("enable_ssh",)),
    Section("Apps & updates", (UPDATE_TASK, *(f"app-{app}" for app in APP_GROUPS))),
    Section("Screen & diagnostics", ("live_view", "screenshot", "ping", "diagnostics", "backup", "cluster_test")),
    Section("Files & transfers", ("read_file", "list_files", "upload_file", "download_file", "make_dir", "chmod",
                                  "remove_file")),
    Section("Browser", ("browser_open_url", "browser_reload", "browser_restart", "browser_settings_restore")),
    Section("Network & services", ("firewall_rules", "firewall_snapshot", "firewall_remove_port", "start_ftp",
                                   "start_nc_shell", "stop_service")),
    Section("System", ("run_command", "remove_ssh", "reboot")),
)
OTHER = "Other"


def sections(task_ids: list[str]) -> list[Section]:
    """SECTIONS, plus OTHER with the tasks of *task_ids* that have no place in them."""
    placed = {entry for section in SECTIONS for entry in section.entries}
    placed.update(TASK_APP)
    rest = tuple(task_id for task_id in task_ids if task_id not in placed)
    return [*SECTIONS, Section(OTHER, rest)] if rest else list(SECTIONS)


@dataclass(frozen=True)
class TaskText:
    title: str
    summary: str
    button: str


TEXT = {
    "enable_ssh": TaskText("Set up SSH access", "Enable SSH through the UART. Choose whether it should survive a reboot.", "Enable SSH"),
    UPDATE_TASK: TaskText("Update NAC apps", "Choose a release to update your installed apps while keeping their settings.", "Review changes"),
    "live_view": TaskText("View and control the screen", "Open the NAC screen in your browser and interact with it remotely.", "Start live view"),
    "screenshot": TaskText("Take a screenshot", "Save an image of the NAC display to this PC.", "Take screenshot"),
    "ping": TaskText("Check network reachability", "Check whether the PC and NAC can reach each other.", "Check network"),
    "diagnostics": TaskText("Collect diagnostics", "Read device and connection information for troubleshooting.", "Collect diagnostics"),
    "backup": TaskText("Back up firmware", "Copy the selected firmware partitions to your PC or a USB stick.", "Start backup"),
    "cluster_test": TaskText("Send a test track to the cluster", "Show a custom title on the instrument cluster (MATT) at a chosen signal-ID offset, to test the cluster export.", "Send to cluster"),
    "topswipe_install": TaskText("Install Swipe volume", "Install the app that changes volume with a swipe.", "Install app"),
    "topswipe_settings": TaskText("Configure Swipe volume", "Choose where and how a swipe changes volume.", "Save settings"),
    "topswipe_remove": TaskText("Remove Swipe volume", "Stop and remove the swipe-volume app.", "Remove app"),
    "aanav_install": TaskText("Install Android Auto turns", "Enable the NAC to receive turn directions from Android Auto.", "Install app"),
    "aanav_settings": TaskText("Configure Android Auto turns", "Choose which directions and turn images the NAC should use.", "Save settings"),
    "aanav_remove": TaskText("Remove Android Auto turns", "Remove the turn-by-turn add-on from the NAC.", "Remove app"),
    "aawifi_install": TaskText("Install Wireless Android Auto", "Install support for Android Auto over Wi-Fi.", "Install app"),
    "aawifi_settings": TaskText("Configure Wireless Android Auto", "Turn wireless mode on or off and change its connection settings.", "Save settings"),
    "aawifi_events": TaskText("Wireless Android Auto event log", "See what wireless Android Auto did and why, without SSH.", "Show log"),
    "aawifi_remove": TaskText("Remove Wireless Android Auto", "Remove wireless Android Auto support from the NAC.", "Remove app"),
    "aafs_install": TaskText("Install Android Auto full screen", "Show Android Auto across the whole screen instead of a window.", "Install app"),
    "aafs_settings": TaskText("Configure Android Auto full screen", "Turn full screen on or off.", "Save settings"),
    "aafs_remove": TaskText("Remove Android Auto full screen", "Go back to the factory Android Auto window and remove the add-on.", "Remove app"),
    "appserver_install": TaskText("Install App service", "Serve the bridge web app and NAC settings directly from the NAC.", "Install service"),
    "appserver_elm327": TaskText("Configure ELM327 access", "Set up the App service connection for PyPSADiag.", "Apply settings"),
    "appserver_remove": TaskText("Remove App service", "Remove the local service. Connected Apps can load from the bridge again.", "Remove service"),
    "usbupdate_install": TaskText("Set up the USB updater", "Install or upgrade the updater that applies packages from USB or this manager.", "Set up updater"),
    "usbupdate_remove": TaskText("Remove the USB updater", "Turn off package installation from USB and the manager.", "Remove updater"),
    "list_files": TaskText("List a folder", "Show the files in a folder on the NAC.", "List folder"),
    "upload_file": TaskText("Copy a file to the NAC", "Send a file from this PC to the NAC over the network.", "Copy file"),
    "download_file": TaskText("Copy a file from the NAC", "Save a file from the NAC on this PC.", "Copy file"),
    "make_dir": TaskText("Create a folder", "Create a folder on the NAC.", "Create folder"),
    "remove_file": TaskText("Delete a file", "Delete one file on the NAC. This can't be undone.", "Delete file"),
    "browser_settings_restore": TaskText("Restore browser settings", "Put back the browser settings from before the first edit.", "Restore settings"),
    "firewall_rules": TaskText("Show firewall rules", "List the NAC's current firewall rules.", "Show rules"),
    "firewall_snapshot": TaskText("Save a firewall snapshot", "Record the full firewall ruleset in the Journal.", "Save snapshot"),
    "firewall_remove_port": TaskText("Close a firewall port", "Remove the rules that allow a port from one address.", "Close port"),
    "start_ftp": TaskText("Start an FTP server", "Serve a folder of the NAC over FTP (experimental, no login).", "Start FTP"),
    "start_nc_shell": TaskText("Start a raw network shell", "Open an unauthenticated shell on a TCP port. Bench use only.", "Start shell"),
    "stop_service": TaskText("Stop a service", "Stop a process on the NAC by its PID.", "Stop process"),
    "run_command": TaskText("Run a shell command", "Run one command on the NAC and show its output.", "Run command"),
    "remove_ssh": TaskText("Remove permanent SSH", "Remove the SSH service and its boot configuration.", "Remove SSH"),
    "browser_open_url": TaskText("Open a URL on the NAC", "Show a local or web address in Connected Apps.", "Open URL"),
    "browser_reload": TaskText("Reload the NAC browser", "Reload the page currently open in Connected Apps.", "Reload page"),
    "browser_restart": TaskText("Restart the NAC browser", "Restart Connected Apps and its browser engine.", "Restart browser"),
    "read_file": TaskText("Read a text file", "Show the contents of a file stored on the NAC.", "Read file"),
    "chmod": TaskText("Change file permissions", "Change who can read, write, or execute a file on the NAC.", "Apply permissions"),
    "reboot": TaskText("Reboot the NAC", "Restart the NAC. SSH may take a few minutes to return.", "Reboot NAC"),
}


def search_text(task_id: str, original_name: str) -> str:
    copy = TEXT.get(task_id)
    app = APP_NAMES.get(TASK_APP.get(task_id, ""), "")
    return f"{original_name} {copy.title if copy else ''} {app}".casefold()
