"""Curated user-facing tasks built from one or more registered actions.

A task has its own typed parameters (rendered as a form in the Tasks tab)
and a list of steps. Each step maps the task's parameters to the
parameters of one action. Steps run in order and stop at the first failure.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from nac_manager import remote_files
from nac_manager.actions.base import ActionParam, ActionPlan
from nac_manager.actions.registry import get_action, get_action_class
from nac_manager.actions.backup import GROUP_PARAM_INFO, OUT_PARAM, USB_PARAM
from nac_manager.actions.topswipe import SETTING_PARAMS, load_settings_values
from nac_manager.actions.aanav import SETTING_PARAMS as AANAV_PARAMS
from nac_manager.actions.aanav import load_settings_values as load_aanav_values
from nac_manager.actions.aawifi import SETTING_PARAMS as AAWIFI_PARAMS
from nac_manager.actions.aawifi import load_settings_values as load_aawifi_values
from nac_manager.actions.aafs import SETTING_PARAMS as AAFS_PARAMS
from nac_manager.actions.aafs import load_settings_values as load_aafs_values
from nac_manager.actions.appserver import INSTALL_PARAMS as APPSERVER_INSTALL_PARAMS
from nac_manager.actions.appserver import REMOVE_PARAMS as APPSERVER_REMOVE_PARAMS
from nac_manager.actions.appserver import ELM327_PARAMS, load_elm327_values
from nac_manager.browser import URL_PRESETS, check_url
from nac_manager.actions.screenshot import DEFAULT_SCREENSHOT_DIR
from nac_manager.actions.usbupdate import PACKAGE_PARAMS, package_source_errors, review_package_release
from nac_manager.models import DangerLevel, DeviceInfo
from nac_manager.shell.command_runner import CommandRunner

Params = dict[str, Any]

DROPBEAR_BIN = "/tmp/ssh/dropbearmulti"

_DANGER_ORDER = list(DangerLevel)


@dataclass
class TaskStep:
    action_id: str
    label: str
    params: Callable[[Params], Params] = lambda p: {}
    when: Callable[[Params], bool] = lambda p: True


@dataclass
class Task:
    id: str
    name: str
    category: str
    description: str
    steps: list[TaskStep]
    params: list[ActionParam] = field(default_factory=list)
    read_only: bool = False
    # Extra cross-field validation: values -> {param name: message}
    validate: Callable[[Params], dict[str, str]] = lambda v: {}
    # Shown after a successful run, e.g. how to use what was set up
    success_hint: Callable[[Params], str] = lambda v: ""
    # Why the task can't run on the NAC as it is now ("" = it can), given
    # NACManager.task_state(), e.g. {"permanent_ssh": True}
    unavailable: Callable[[dict[str, Any]], str] = lambda state: ""
    # For tasks that change settings on the NAC: read the current values
    # there (runner -> ({param name: value} or None, note for the form)).
    # The Tasks tab runs it when the task is opened and fills the form.
    load_values: Callable[[CommandRunner], tuple[Params | None, str]] | None = None
    # Optional read-only check on the NAC before asking the user to confirm a run.
    review: Callable[[Params, CommandRunner], str] | None = None

    def active_steps(self, values: Params) -> list[TaskStep]:
        return [s for s in self.steps if s.when(values)]

    def needs_console(self) -> bool:
        return any(get_action_class(s.action_id).needs_console for s in self.steps)

    def danger(self, values: Params | None = None) -> DangerLevel:
        """Highest risk of the steps (of those that run with *values*, if given)."""
        steps = self.active_steps(values) if values is not None else self.steps
        levels = [get_action_class(s.action_id).danger for s in steps]
        return max(levels, key=_DANGER_ORDER.index, default=DangerLevel.SAFE)

    def plans(self, values: Params, runner: CommandRunner) -> list[tuple[TaskStep, ActionPlan]]:
        """Plans of the active steps. Plans are pure (no device I/O)."""
        return [
            (s, get_action(s.action_id, runner).plan(**s.params(values)))
            for s in self.active_steps(values)
        ]


# --- Parameter handling -------------------------------------------------------

def coerce_values(task: Task, raw: dict[str, Any]) -> tuple[Params, dict[str, str]]:
    """Convert form values to typed parameters. Returns (values, errors)."""
    values: Params = {}
    errors: dict[str, str] = {}
    for p in task.params:
        v = raw.get(p.name, p.default)
        if p.type == "bool":
            values[p.name] = bool(v)
            continue
        text = "" if v is None else str(v).strip()
        if not text:
            if p.required:
                errors[p.name] = "required"
            else:
                values[p.name] = p.default
            continue
        try:
            if p.type == "int":
                values[p.name] = int(text)
            elif p.type == "float":
                values[p.name] = float(text)
            else:
                values[p.name] = text
        except ValueError:
            errors[p.name] = f"must be {'a whole number' if p.type == 'int' else 'a number'}"
            continue
        if p.choices and text not in p.choices:
            errors[p.name] = f"one of {', '.join(p.choices)}"
        if p.type == "path" and not Path(text).is_file():
            errors[p.name] = "file not found"
        if p.type == "ip":
            try:
                ipaddress.IPv4Address(text)
            except ValueError:
                errors[p.name] = "not a valid IPv4 address"
    if not errors:
        errors.update(task.validate(values))
    return values, errors


def nac_address(info: DeviceInfo | None) -> tuple[str, str]:
    """(interface, ip) of the NAC's first non-loopback address."""
    if info:
        for iface, ip in info.ip_addresses.items():
            if iface != "lo":
                return iface, ip
    return "", ""


def guess_host_ip(nac_ip: str) -> str:
    """This PC's IP address on the route towards the NAC (no packets sent)."""
    if not nac_ip:
        return ""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((nac_ip, 9))
            return s.getsockname()[0]
    except OSError:
        return ""


def default_dropbear_path() -> str:
    """The bundled SSH server, kept in payload/ like everything else put on the NAC."""
    candidate = remote_files.local_path(DROPBEAR_BIN)
    return str(candidate) if candidate.exists() else ""


def context_defaults(info: DeviceInfo | None) -> Params:
    """Values pre-filled into task forms from the connected device."""
    iface, nac_ip = nac_address(info)
    return {
        "nac_ip": nac_ip,
        "interface": iface or "unifi0",
        "source_ip": guess_host_ip(nac_ip),
        "host": guess_host_ip(nac_ip),
        "local_path": default_dropbear_path(),
    }


# --- Task catalogue -----------------------------------------------------------

_P_NAC_IP = ActionParam("nac_ip", "NAC IP address", type="ip")
_P_SOURCE_IP = ActionParam("source_ip", "This PC's IP address", type="ip")
_P_IFACE = ActionParam("interface", "NAC network interface", required=False, default="unifi0")

TASKS: list[Task] = [
    Task(
        id="diagnostics",
        name="Collect diagnostics",
        category="Diagnostics",
        description="Gather system, network, firewall and process information from the NAC. Read-only.",
        steps=[TaskStep("diagnostics", "Run diagnostic commands")],
        read_only=True,
    ),
    Task(
        id="ping",
        name="Check network reachability",
        category="Diagnostics",
        description="Ping a host from the NAC, e.g. this PC, to check the network path. Read-only.",
        params=[
            ActionParam("host", "IP address to ping", type="ip"),
            ActionParam("count", "Number of pings", type="int", required=False, default=3),
        ],
        steps=[TaskStep("check_reachability", "Ping host",
                        params=lambda v: {"host": v["host"], "count": v["count"]})],
        read_only=True,
    ),
    Task(
        id="live_view",
        name="Live view & remote touch",
        category="Diagnostics",
        description=(
            "Show a NAC display in your browser, refreshed as it changes, until Stop. Clicks and "
            "drags on the main display (framebuffer 0) are sent to the NAC as touches, like a "
            "finger on the screen. Only the parts of the screen that change are sent: a still "
            "screen costs almost nothing, a full repaint takes a few seconds. Uses SSH (run "
            "Enable SSH access first). The page is only reachable from this PC."
        ),
        params=[
            _P_NAC_IP,
            ActionParam("ssh_port", "SSH port", type="int", required=False, default=2222),
            ActionParam("fb", "Framebuffer (0 = main display, with touch)", type="int", required=False,
                        default=0),
            ActionParam("web_port", "Web page port on this PC", type="int", required=False, default=8765),
            ActionParam("open_browser", "Open it in the browser", type="bool", required=False, default=True),
        ],
        steps=[TaskStep("live_view", "Live view",
                        params=lambda v: {k: v[k] for k in ("nac_ip", "ssh_port", "fb", "web_port",
                                                            "open_browser")})],
    ),
    Task(
        id="cluster_test",
        name="Send a test track to the cluster",
        category="Diagnostics",
        description=(
            "Show a custom title on the instrument cluster (MATT) by injecting one media frame "
            "(0x328) at a signal-ID offset you choose. Use it to test the cluster export on a "
            "firmware, or to find a new firmware's offset by trial: step the offset until the "
            "text appears on the cluster (0 for the 42.x firmware, 15 for 44.07.05.22), then set "
            "it as CLUSTER_OFFSET (Android Auto turn-by-turn: settings, or the NAC settings "
            "page). It sends "
            "the same frame the Android Auto track uses, so a text that shows here shows from the "
            "app server too. Play something through Android Auto first: the cluster shows the "
            "text only while Android Auto is the audio source (with the radio it ignores it, "
            "though ACCEPTED). Uses SSH (run Enable SSH access first). See "
            "docs/research/SENSOR_INJECT_44.md."
        ),
        params=[
            _P_NAC_IP,
            ActionParam("ssh_port", "SSH port", type="int", required=False, default=2222),
            ActionParam("text", "Title to show on the cluster", type="str", required=False,
                        default="Claude test"),
            ActionParam("artist", "Artist (empty: none)", type="str", required=False, default="Claude"),
            ActionParam("offset", "Signal-ID offset (0 for 42.x, 15 for 44.07.05.22)", type="int",
                        required=False, default=0),
        ],
        steps=[TaskStep("cluster_test", "Send to cluster",
                        params=lambda v: {k: v[k] for k in ("nac_ip", "ssh_port", "text", "artist",
                                                            "offset")})],
    ),
    Task(
        id="screenshot",
        name="Take a screenshot",
        category="Diagnostics",
        description=(
            "Save what a NAC display shows as a PNG on this PC. Uses SSH (run Enable SSH access "
            "first). Framebuffer 0 is the main display, 2 the second one. Read-only."
        ),
        params=[
            _P_NAC_IP,
            ActionParam("ssh_port", "SSH port", type="int", required=False, default=2222),
            ActionParam("fb", "Framebuffer (0 = main display)", type="int", required=False, default=0),
            ActionParam("out_dir", "Folder on this PC", required=False,
                        default=str(DEFAULT_SCREENSHOT_DIR)),
            ActionParam("open_after", "Open the image", type="bool", required=False, default=True),
        ],
        steps=[TaskStep("take_screenshot", "Capture the display",
                        params=lambda v: {k: v[k] for k in ("nac_ip", "ssh_port", "fb", "out_dir",
                                                            "open_after")})],
        read_only=True,
    ),
    Task(
        id="backup",
        name="Back up firmware",
        category="Diagnostics",
        description=(
            "Copy the NAC's flash to this PC over SSH (run Enable SSH access first): raw NAND, "
            "UBI volumes and eMMC partitions, each SHA-256 verified end to end. Saved in "
            "manager/backups with a manifest. The link does ~2-3 MB/s; with a USB drive "
            "plugged into the NAC the images can go straight onto it instead (several times faster, "
            "verified by reading them back). Stop keeps what is done, and giving the same folder "
            "again resumes. Nothing on the NAC's flash is changed."
        ),
        params=[
            _P_NAC_IP,
            ActionParam("ssh_port", "SSH port", type="int", required=False, default=2222),
            *GROUP_PARAM_INFO,
            USB_PARAM,
            OUT_PARAM,
        ],
        steps=[TaskStep("backup_firmware", "Back up flash",
                        params=lambda v: dict(v))],
        read_only=True,
    ),
    Task(
        id="enable_ssh",
        name="Enable SSH access",
        category="Access",
        description=(
            "Copy dropbearmulti to the NAC (the transfer port is opened for this PC only while "
            "copying), start the Dropbear SSH server (root, blank password), then allow the SSH "
            "port from this PC only. Everything lives in /tmp and is gone after a reboot; the "
            "server and the SSH rule can be undone from the Journal.\n"
            "Keep after reboot: the files go to /Data/mnt-wt/ssh instead, and a start-up script "
            "opens the SSH port to ANY address and starts Dropbear at every boot (root, blank "
            "password). That adds one boot hook to the read-only root filesystem the first time. "
            "Undo with Remove permanent SSH."
        ),
        params=[
            ActionParam("local_path", "dropbearmulti binary on this PC", type="path"),
            _P_NAC_IP,
            _P_SOURCE_IP,
            _P_IFACE,
            ActionParam("ssh_port", "SSH port", type="int", required=False, default=2222),
            ActionParam("transfer_port", "Transfer port (temporary)", type="int",
                        required=False, default=9001),
            ActionParam("copy_binary", "Copy dropbearmulti to the NAC",
                        type="bool", required=False, default=True),
            ActionParam("permanent", "Keep after reboot (starts at boot, SSH open to any address)",
                        type="bool", required=False, default=False),
            ActionParam("perm_interface", "Keep after reboot: only on interface (empty = any)",
                        required=False, default=""),
        ],
        steps=[
            TaskStep("ssh_storage", "Use /tmp/ssh, or /Data/mnt-wt/ssh when kept after reboot",
                     params=lambda v: {"permanent": v.get("permanent", False)}),
            TaskStep(
                "transfer_dropbear", "Copy dropbearmulti to /tmp/ssh",
                params=lambda v: {
                    "local_path": v["local_path"], "nac_ip": v["nac_ip"], "port": v["transfer_port"],
                    "source_ip": v["source_ip"], "interface": v["interface"],
                },
                when=lambda v: v.get("copy_binary", True),
            ),
            # Start the server before opening the port, so a failed start
            # never leaves a firewall hole behind.
            TaskStep(
                "svc_dropbear", "Start Dropbear SSH",
                # The copy step already set permissions and symlinks; only
                # redo that when the binary was left on the NAC from before.
                params=lambda v: {"port": v["ssh_port"], "prepare": not v.get("copy_binary", True)},
            ),
            TaskStep(
                "fw_add_port", "Allow SSH from this PC (stays open)",
                params=lambda v: {"port": v["ssh_port"], "source_ip": v["source_ip"],
                                  "interface": v["interface"]},
                when=lambda v: not v.get("permanent", False),
            ),
            TaskStep(
                "ssh_permanent_install", "Open SSH to any address and start it at every boot",
                params=lambda v: {"port": v["ssh_port"], "interface": v.get("perm_interface", "")},
                when=lambda v: v.get("permanent", False),
            ),
        ],
        success_hint=lambda v: f"Connect with:  ssh -p {v['ssh_port']} root@{v['nac_ip']}",
        unavailable=lambda state: (
            "Permanent SSH is installed: it starts at every boot already. To change it, run "
            "Remove permanent SSH first." if state.get("permanent_ssh") else ""),
    ),
    Task(
        id="remove_ssh",
        name="Remove permanent SSH",
        category="Access",
        description=(
            "Undo 'Keep after reboot' of Enable SSH access: stop Dropbear, close the SSH port, "
            "delete the start-up script and /Data/mnt-wt/ssh. SSH sessions that are open stay "
            "until they end. The boot hook (nac-custom.service on the root filesystem) stays "
            "unless you tick the option; it is needed by other start-up scripts in "
            "/Data/mnt-wt/custom/start.d, if any."
        ),
        params=[
            ActionParam("remove_hook", "Also remove the boot hook from the root filesystem",
                        type="bool", required=False, default=False),
        ],
        steps=[TaskStep("ssh_permanent_remove", "Remove permanent SSH",
                        params=lambda v: {"remove_hook": v.get("remove_hook", False)})],
    ),
    Task(
        id="topswipe_install",
        name="Swipe volume: install",
        category="Custom",
        description=(
            "Change the volume by dragging along the black bar at the top of the screen: right = "
            "louder, left = quieter (taps do nothing). Copies nac-topswipe (built from "
            "nac/apps/topswipe/src, see nac/BUILD.md) and its start-up script to the NAC, writes "
            "the default settings if there are none, and starts it. It starts at every boot once "
            "the boot hook is installed (Enable SSH access with 'Keep after reboot'). Needs SSH."
        ),
        steps=[TaskStep("topswipe_install", "Install and start nac-topswipe")],
    ),
    Task(
        id="topswipe_settings",
        name="Swipe volume: settings",
        category="Custom",
        description=(
            "Write /Data/mnt-wt/custom/etc/topswipe.conf and make the running nac-topswipe re-read "
            "it (no restart). Screen pixels (1920x720); a drag must start inside the zone. The form is "
            "filled from the settings on the NAC when there are some. The previous file is kept as .bak."
        ),
        params=list(SETTING_PARAMS),
        load_values=load_settings_values,
        steps=[TaskStep("topswipe_settings", "Write the settings and reload",
                        params=lambda v: {p.name: v[p.name] for p in SETTING_PARAMS})],
    ),
    Task(
        id="topswipe_remove",
        name="Swipe volume: remove",
        category="Custom",
        description="Stop nac-topswipe and delete it and its start-up script from the NAC.",
        params=[ActionParam("keep_settings", "Keep the settings file", type="bool", required=False,
                            default=True)],
        steps=[TaskStep("topswipe_remove", "Stop and delete",
                        params=lambda v: {"keep_settings": v.get("keep_settings", True)})],
    ),
    Task(
        id="aanav_install",
        name="Android Auto turn-by-turn: install",
        category="Custom",
        description=(
            "Lets the NAC read the phone's turn-by-turn directions while Android Auto navigates: "
            "the next turn (road, left/right, type) and the distance to it, for nac-appserver's "
            "navigation.json. Copies libnac-aanav.so, a small hook for the NAC's Android Auto "
            "service, and nac-aanavmon (built from nac/apps/aanav/src, see docs/research/ANDROID_AUTO.md) with "
            "its start-up script, writes the default settings (on) if there are none, and applies "
            "them: the Android Auto service is restarted once with the hook (a connected phone "
            "reconnects). If the service doesn't stay up with it, the hook is taken out again. "
            "Nothing on the root filesystem changes. Applied again at every boot once the boot hook "
            "is installed (Enable SSH access with 'Keep after reboot'). Needs SSH."
        ),
        steps=[TaskStep("aanav_install", "Install and apply")],
    ),
    Task(
        id="aanav_settings",
        name="Android Auto turn-by-turn: settings",
        category="Custom",
        description=(
            "Switch the turn-by-turn hook on or off: writes /Data/mnt-wt/custom/etc/aanav.conf and "
            "applies it. The Android Auto service is restarted only when this changes what it runs "
            "(a connected phone reconnects). Saving also retries a hook build that was taken out "
            "after the service failed with it. CLUSTER also shows Android Auto's next turn (arrow, "
            "distance, street name) on the car's displays: nac-appserver sends it on the CAN bus "
            "(0x169, 0x229, 0x0A9) through the NAC's own sensor service while Android Auto guides, "
            "and ends it when guidance ends; it needs the App service with this feature and takes "
            "effect without a restart. CLUSTER_OFFSET follows the firmware's CAN catalogue, which "
            "moves the street, zoom and media signal IDs: 0 for 42.x, 15 for 44.07 (find a new "
            "firmware's with 'Send a test track to the cluster'). STREET_MAP replaces letters a display can't draw in the "
            "street names, as MAP says (from>to, e.g. ő>ö: the bench MATT shows ő as _); off, "
            "names go as they are. The form is filled from the NAC's settings."
        ),
        params=list(AANAV_PARAMS),
        load_values=load_aanav_values,
        steps=[TaskStep("aanav_settings", "Write the settings and apply",
                        params=lambda v: {p.name: v[p.name] for p in AANAV_PARAMS})],
    ),
    Task(
        id="aanav_remove",
        name="Android Auto turn-by-turn: remove",
        category="Custom",
        description=("Take the hook out of the Android Auto service (restarting it only if it has "
                     "the hook) and delete the library, nac-aanavmon and the start-up script."),
        params=[ActionParam("keep_settings", "Keep the settings file", type="bool", required=False,
                            default=True)],
        steps=[TaskStep("aanav_remove", "Take out and delete",
                        params=lambda v: {"keep_settings": v.get("keep_settings", True)})],
    ),
    Task(
        id="aawifi_install",
        name="Wireless Android Auto: install",
        category="Custom",
        description=(
            "Lets the phone use the NAC's Android Auto over the NAC's Wi-Fi instead of a USB cable "
            "(see docs/research/AA_WIRELESS.md). Copies libnac-aawifi.so (a hook for the NAC's Android Auto "
            "service), nac-aawifi (the daemon) and aawifi-helper.sh, with the start-up scripts "
            "66-aawifi.sh and 65-aanav.sh (shared with turn-by-turn), and writes the default settings "
            "(off) if there are none. Switch it on in the settings. When on: at every boot a patched "
            "copy of the NAC's Bluetooth serial-port library is made in /run and mounted over the "
            "original (only for the firmware it was made for), so Bluetooth offers Android Auto's "
            "wireless service; when the paired phone asks, the daemon turns on the NAC's hotspot with "
            "its own name and key, tells the phone, and starts the session. Nothing on the root "
            "filesystem changes. Needs SSH."
        ),
        steps=[TaskStep("aawifi_install", "Install and apply")],
    ),
    Task(
        id="aawifi_settings",
        name="Wireless Android Auto: settings",
        category="Custom",
        description=(
            "Switch wireless Android Auto on or off and set it up: writes "
            "/Data/mnt-wt/custom/etc/aawifi.conf and applies it (Bluetooth and the Android Auto "
            "service restart only when this changes what they run; a connected phone reconnects). "
            "The phone pairs with the NAC over Bluetooth as usual; pair again once after switching "
            "on, so it sees the new service. CLIENT_OFF disconnects the NAC's own Wi-Fi client "
            "while a phone uses the hotspot: they share one radio and the client's scans stall the "
            "session. On a bench reached over that Wi-Fi this cuts SSH while the phone is connected "
            "(set it to 0 there). Saving also retries a Bluetooth patch that was undone after "
            "Bluetooth failed with it. The form is filled from the NAC's settings."
        ),
        params=list(AAWIFI_PARAMS),
        load_values=load_aawifi_values,
        steps=[TaskStep("aawifi_settings", "Write the settings and apply",
                        params=lambda v: {p.name: v[p.name] for p in AAWIFI_PARAMS})],
    ),
    Task(
        id="aawifi_remove",
        name="Wireless Android Auto: remove",
        category="Custom",
        description=("Switch wireless Android Auto off (the Bluetooth patch, firewall rules, daemon "
                     "and hook) and delete its files. 65-aanav.sh stays for turn-by-turn."),
        params=[ActionParam("keep_settings", "Keep the settings file and the hotspot key", type="bool",
                            required=False, default=True)],
        steps=[TaskStep("aawifi_remove", "Switch off and delete",
                        params=lambda v: {"keep_settings": v.get("keep_settings", True)})],
    ),
    Task(
        id="aawifi_events",
        name="Wireless Android Auto: event log",
        category="Custom",
        description=("Show what wireless Android Auto did: hotspot starts and their tries, sessions, "
                     "the Bluetooth restarts, Wi-Fi chip resets and client reconnects, with the current "
                     "state. Read only. The log is kept across reboots (64 KB, then one older file)."),
        params=[ActionParam("lines", "How many of the last lines", type="int", required=False, default=100)],
        steps=[TaskStep("aawifi_events", "Read the event log",
                        params=lambda v: {"lines": v.get("lines", 100)})],
    ),
    Task(
        id="aafs_install",
        name="Android Auto full screen: install",
        category="Custom",
        description=(
            "Shows Android Auto across the whole 1920x720 screen instead of a 1200-wide window "
            "(see docs/research/AA_FULLSCREEN.md; firmware 42.01.72.32 only). Copies libnac-aafs.so (patches "
            "AndroidAutoApp's visible area as it starts) and the start-up script 64-aafs.sh, and writes "
            "the default settings (off) if there are none. Switch it on in the settings. When on: at "
            "every boot a copy of /home/root with a 1080p video cfg is mounted over it from /run, the "
            "library is loaded into AndroidAutoApp, and AndroidAutoApp, Bluetooth and the Android Auto "
            "service are restarted once. With HIDE_COLUMNS (on by default) the two side columns move "
            "off the screen while Android Auto is in front (copies of their QML mounted from /run, "
            "their process restarted once), so the edges belong to Android Auto. Switched off, all "
            "of it is undone: the factory window again. "
            "Nothing on the root filesystem changes. Needs SSH."
        ),
        steps=[TaskStep("aafs_install", "Install and apply")],
    ),
    Task(
        id="aafs_settings",
        name="Android Auto full screen: settings",
        category="Custom",
        description=(
            "Switch Android Auto full screen on or off, and whether the side columns move away while "
            "Android Auto is in front: writes /Data/mnt-wt/custom/etc/aafs.conf and "
            "applies it. Switching restarts AndroidAutoApp, Bluetooth and the Android Auto service "
            "(a connected phone reconnects); saving without a change restarts nothing. Saving also "
            "retries a library build that was undone after AndroidAutoApp failed with it. The form "
            "is filled from the NAC's settings."
        ),
        params=list(AAFS_PARAMS),
        load_values=load_aafs_values,
        steps=[TaskStep("aafs_settings", "Write the settings and apply",
                        params=lambda v: {p.name: v[p.name] for p in AAFS_PARAMS})],
    ),
    Task(
        id="aafs_remove",
        name="Android Auto full screen: remove",
        category="Custom",
        description=("Switch Android Auto full screen off (back to the factory window) and delete its "
                     "files."),
        params=[ActionParam("keep_settings", "Keep the settings file", type="bool", required=False,
                            default=True)],
        steps=[TaskStep("aafs_remove", "Switch off and delete",
                        params=lambda v: {"keep_settings": v.get("keep_settings", True)})],
    ),
    Task(
        id="appserver_install",
        name="App service: install",
        category="Custom",
        description=(
            "Serve the bridge's web app from the NAC itself, so Connected Apps starts without "
            "waiting for Wi-Fi. Copies nac-appserver and nac-urlpsa (built from nac, see "
            "nac/BUILD.md) and the start-up script to the NAC and starts the service on "
            "ws://127.0.0.1:18300. The service keeps its own copy of the app: it reads the NAC's start "
            "page (URL_PSA) at start, every 5 minutes and when asked, and downloads the app from the "
            "bridge named there. Nothing about the bridge is stored, so it can be installed before or "
            "after the bridge's Setup writes the start page, and follows later changes. The browser "
            "uses it only with loader v4 (NACL v4 in System.Settings key L), which tries it before the "
            "bridge. The app's API calls and Telecoding's diagnostic socket are passed through to the "
            "bridge ('bridge-offline' when it can't be reached). It starts at every boot once the "
            "boot hook is installed (Enable SSH access with 'Keep after reboot'). Needs SSH."
        ),
        params=list(APPSERVER_INSTALL_PARAMS),
        steps=[TaskStep("appserver_install", "Install and start",
                        params=lambda v: {p.name: v[p.name] for p in APPSERVER_INSTALL_PARAMS})],
    ),
    Task(
        id="appserver_elm327",
        name="ELM327 websocket for PyPSADiag",
        category="Custom",
        description=(
            "Telecode with PyPSADiag through the NAC's Bluetooth ELM327. When on, the app service keeps "
            "the paired adapter connected (it switches Bluetooth on, pairs with the PIN, reconnects and "
            "repairs the link by itself) and serves ws://<NAC address>:<port>/ws with the bridge's "
            "diagnostic protocol; in PyPSADiag choose Websocket and enter <NAC address>:<port>. It stays "
            "on after a reboot until switched off here. Pair the adapter once first (ELM327 tab, F12), or "
            "give its address. While on, anyone on the NAC's Wi-Fi can reach the port (no login). Needs "
            "SSH and the app service."
        ),
        params=list(ELM327_PARAMS),
        load_values=load_elm327_values,
        steps=[TaskStep("appserver_elm327", "Write the setting and restart the service",
                        params=lambda v: {p.name: v.get(p.name, p.default) for p in ELM327_PARAMS})],
    ),
    Task(
        id="appserver_remove",
        name="App service: remove",
        category="Custom",
        description=("Stop nac-appserver and delete it, its start-up script and the app copy from the "
                     "NAC. The browser then loads the app from the bridge again."),
        params=list(APPSERVER_REMOVE_PARAMS),
        steps=[TaskStep("appserver_remove", "Stop and delete",
                        params=lambda v: {"keep_copy": v.get("keep_copy", False)})],
    ),
    Task(
        id="usbupdate_install",
        name="USB updates: install",
        category="Custom",
        description=(
            "Let the NAC install, update and remove apps from a USB stick, without SSH: copies the "
            "updater (start.d/40-usbupdate.sh) and starts it. It checks the sticks every 5 s for "
            "nac-update-<app>-<version>.tar.gz and nac-remove-<app>.txt (made with "
            "tools/make_usb_update.py) and writes nac-update-result.txt back to the stick. Only FAT32 "
            "sticks are seen. It starts at every boot once the boot hook is installed (Enable SSH access "
            "with 'Keep after reboot'). Anyone who can plug a stick into the car can then install "
            "programs on the NAC. See USB_UPDATE_PLAN.md."
        ),
        steps=[TaskStep("usbupdate_install", "Install and start the updater")],
    ),
    Task(
        id="usbupdate_packages",
        name="NAC packages: install or update",
        category="Custom",
        description=("Apply a NAC release, an individual package, a folder of packages or a speed limit map "
                     "(nac-speedmap-*.dat) over SSH. "
                     "A release installs or updates every app and keeps their settings; an app it "
                     "adds starts switched off, to be switched on from the NAC settings page. "
                     "For older updaters, run USB updates: install first."),
        params=PACKAGE_PARAMS,
        validate=package_source_errors,
        review=review_package_release,
        steps=[TaskStep("usbupdate_packages", "Upload and apply packages",
                        params=lambda v: {"source": v["source"]})],
    ),
    Task(
        id="usbupdate_remove",
        name="USB updates: remove",
        category="Custom",
        description=("Stop the USB updater and delete it: USB sticks are ignored again. The apps it "
                     "installed stay, and so do their records."),
        steps=[TaskStep("usbupdate_remove", "Stop and delete")],
    ),
    Task(
        id="browser_open_url",
        name="Browser: open a URL",
        category="Custom",
        description=(
            "Load a URL into the NAC's web browser (Connected Apps, the Portal Browser) and bring "
            "its screen up. The page stays until something else is loaded; the back arrow at the "
            "bottom left returns to the menus. The browser must have been started once (it is "
            "after a boot). Works for http(s) when the NAC has a network that reaches the site; "
            "data: pages need no network."
        ),
        params=[
            ActionParam("url", "URL (http://, https://, data:, file://)", presets=URL_PRESETS),
            ActionParam("show", "Bring up the browser screen", type="bool", required=False, default=True),
        ],
        validate=lambda v: {"url": p} if (p := check_url(v.get("url", ""))) else {},
        steps=[TaskStep("browser_open_url", "Load the URL and show the browser",
                        params=lambda v: {"url": v["url"], "show": v.get("show", True)})],
    ),
    Task(
        id="browser_reload",
        name="Browser: reload the page",
        category="Custom",
        description=(
            "Reload the page the NAC's web browser (Connected Apps) holds now, e.g. after it "
            "changed on the server or failed to load, and bring the browser screen up. The "
            "browser must have been started once (it is after a boot)."
        ),
        params=[
            ActionParam("show", "Bring up the browser screen", type="bool", required=False, default=True),
        ],
        steps=[TaskStep("browser_reload", "Reload the page and show the browser",
                        params=lambda v: {"show": v.get("show", True)})],
    ),
    Task(
        id="browser_restart",
        name="Browser: restart",
        category="Custom",
        description=(
            "Restart Connected Apps and its browser engine, e.g. after changing the browser's "
            "settings (Browser tab): they read them when they start. The page that was open is "
            "gone afterwards."
        ),
        steps=[TaskStep("browser_restart", "Restart Connected Apps and the engine")],
    ),
    Task(
        id="browser_settings_restore",
        name="Browser: restore original settings",
        category="Custom",
        description=(
            "Put back the browser's settings.ini as it was before the first save from the Browser "
            "tab (settings.ini.orig), and restart Connected Apps so it reads them. Edit the "
            "settings themselves in the Browser tab."
        ),
        steps=[TaskStep("brw_settings_restore", "Restore settings.ini.orig and restart the browser")],
    ),
    Task(
        id="read_file",
        name="Read a text file",
        category="Files",
        description="Show the first lines of a text file on the NAC. Read-only.",
        params=[
            ActionParam("path", "File path on the NAC"),
            ActionParam("max_lines", "Maximum lines", type="int", required=False, default=100),
        ],
        steps=[TaskStep("file_cat", "Read file",
                        params=lambda v: {"path": v["path"], "max_lines": v["max_lines"]})],
        read_only=True,
    ),
    Task(
        id="list_files",
        name="List a folder",
        category="Files",
        description="Show the files in a folder on the NAC (ls -la). Read-only. The Files tab browses folders too.",
        params=[ActionParam("path", "Folder on the NAC", required=False, default="/tmp")],
        steps=[TaskStep("file_ls", "List folder", params=lambda v: {"path": v["path"]})],
        read_only=True,
    ),
    Task(
        id="make_dir",
        name="Create a folder",
        category="Files",
        description="Create a folder (and its parents) on the NAC. It can be removed again from the Journal.",
        params=[ActionParam("path", "Folder to create on the NAC")],
        steps=[TaskStep("file_mkdir", "Create folder", params=lambda v: {"path": v["path"]})],
    ),
    Task(
        id="remove_file",
        name="Delete a file",
        category="Files",
        description="Delete one file on the NAC. This can't be undone.",
        params=[ActionParam("path", "File to delete on the NAC")],
        steps=[TaskStep("file_rm", "Delete file", params=lambda v: {"path": v["path"]})],
    ),
    Task(
        id="upload_file",
        name="Copy a file to the NAC",
        category="Files",
        description=(
            "Copy a file from this PC to the NAC over the network (BusyBox nc). The transfer port "
            "is opened for this PC only while copying. The Transfers and Files tabs do the same "
            "with a file picker and progress."
        ),
        params=[
            ActionParam("file", "File on this PC", type="path"),
            ActionParam("remote_dir", "Folder on the NAC", required=False, default="/tmp"),
            ActionParam("remote_name", "Name on the NAC (empty: same name)", required=False, default=""),
            _P_NAC_IP,
            _P_SOURCE_IP,
            _P_IFACE,
            ActionParam("port", "Transfer port (temporary)", type="int", required=False, default=9001),
        ],
        steps=[TaskStep("transfer_file", "Copy the file to the NAC",
                        params=lambda v: {"local_path": v["file"], "remote_dir": v["remote_dir"],
                                          "remote_name": v["remote_name"], "nac_ip": v["nac_ip"],
                                          "source_ip": v["source_ip"], "interface": v["interface"],
                                          "port": v["port"]})],
    ),
    Task(
        id="download_file",
        name="Copy a file from the NAC",
        category="Files",
        description=(
            "Copy a file from the NAC to this PC over the network (BusyBox nc), checked with "
            "SHA-256. The transfer port is opened for this PC only while copying; the file itself "
            "stays as it is. The Files tab does the same with a file browser."
        ),
        params=[
            ActionParam("remote_path", "File on the NAC"),
            ActionParam("save_to", "Save as (full path on this PC)"),
            _P_NAC_IP,
            _P_SOURCE_IP,
            _P_IFACE,
            ActionParam("port", "Transfer port (temporary)", type="int", required=False, default=9001),
        ],
        steps=[TaskStep("download_file", "Copy the file to this PC",
                        params=lambda v: {"remote_path": v["remote_path"], "local_path": v["save_to"],
                                          "nac_ip": v["nac_ip"], "source_ip": v["source_ip"],
                                          "interface": v["interface"], "port": v["port"]})],
    ),
    Task(
        id="firewall_rules",
        name="Show firewall rules",
        category="Network",
        description="Show the NAC's iptables INPUT and OUTPUT chains and their policies. Read-only. Also on the Firewall tab.",
        steps=[TaskStep("fw_list", "List firewall rules")],
        read_only=True,
    ),
    Task(
        id="firewall_snapshot",
        name="Save a firewall snapshot",
        category="Network",
        description="Record the NAC's full iptables ruleset in the Journal on this PC, to compare or restore later. Read-only on the NAC.",
        steps=[TaskStep("fw_snapshot", "Save the ruleset")],
        read_only=True,
    ),
    Task(
        id="firewall_remove_port",
        name="Close a firewall port",
        category="Network",
        description=(
            "Remove the INPUT and OUTPUT rules that allow a TCP port from one address (as Enable "
            "SSH access or a transfer adds them). Also on the Firewall tab."
        ),
        params=[
            ActionParam("port", "TCP port", type="int"),
            ActionParam("source_ip", "Allowed address to remove", type="ip"),
            _P_IFACE,
        ],
        steps=[TaskStep("fw_remove_port", "Remove the port rules",
                        params=lambda v: {"port": v["port"], "source_ip": v["source_ip"],
                                          "interface": v["interface"]})],
    ),
    Task(
        id="start_ftp",
        name="Start an FTP server",
        category="Services",
        description=(
            "Start BusyBox ftpd on the NAC (experimental: passive mode may not work). No login, "
            "and it is gone after a reboot. Stop it from the Services tab or with Stop a service."
        ),
        params=[
            ActionParam("port", "FTP control port", type="int", required=False, default=2121),
            ActionParam("root_dir", "Folder to serve", required=False, default="/tmp"),
        ],
        steps=[TaskStep("svc_ftp", "Start ftpd",
                        params=lambda v: {"port": v["port"], "root_dir": v["root_dir"]})],
    ),
    Task(
        id="start_nc_shell",
        name="Start a raw network shell",
        category="Services",
        description=(
            "Start a BusyBox nc listener that gives /bin/sh to anyone who connects to the port: "
            "no login, no terminal. For a bench without SSH only; prefer Enable SSH access. Gone "
            "after a reboot. Stop it from the Services tab or with Stop a service."
        ),
        params=[ActionParam("port", "TCP port", type="int", required=False, default=23)],
        steps=[TaskStep("svc_nc_shell", "Start the listener", params=lambda v: {"port": v["port"]})],
    ),
    Task(
        id="stop_service",
        name="Stop a service",
        category="Services",
        description=(
            "Stop a process on the NAC by its PID, after checking that its command line contains "
            "the expected name. The Services tab lists the services the manager started, with PIDs."
        ),
        params=[
            ActionParam("pid", "Process ID", type="int"),
            ActionParam("expected_name", "Expected name in its command line (empty: don't check)",
                        required=False, default=""),
        ],
        steps=[TaskStep("svc_stop", "Stop the process",
                        params=lambda v: {"pid": v["pid"], "expected_name": v["expected_name"]})],
    ),
    Task(
        id="run_command",
        name="Run a shell command",
        category="System",
        description=(
            "Run one shell command on the NAC and show its output. Nothing checks what it does: "
            "prefer read-only commands. The Console tab gives a full shell."
        ),
        params=[
            ActionParam("command", "Shell command"),
            ActionParam("timeout", "Timeout in seconds", type="float", required=False, default=10.0),
        ],
        steps=[TaskStep("run_command", "Run the command",
                        params=lambda v: {"command": v["command"], "timeout": v["timeout"]})],
    ),
    Task(
        id="chmod",
        name="Change file permissions",
        category="Files",
        description="chmod a file on the NAC. The original mode is recorded so it can be undone from the Journal.",
        params=[
            ActionParam("path", "File path on the NAC"),
            ActionParam("mode", "New mode, e.g. 755 or 644"),
        ],
        validate=lambda v: {} if re.fullmatch(r"[0-7]{3,4}", v["mode"]) else {"mode": "octal mode like 755"},
        steps=[TaskStep("file_chmod", "chmod",
                        params=lambda v: {"path": v["path"], "mode": v["mode"]})],
    ),
    Task(
        id="reboot",
        name="Reboot the NAC",
        category="System",
        description=(
            "Restart the head unit, the clean way (/sbin/reboot, the NAC's own nsm-reboot): the "
            "screen goes dark and it comes back in about a minute. Over SSH the app disconnects; "
            "connect again once it is up. SSH comes back only if it is kept after reboot (Enable "
            "SSH access > Keep after reboot); everything in /tmp is gone."
        ),
        steps=[TaskStep("nac_reboot", "Reboot")],
    ),
]


# Every registered action is a step of some task above, so the Tasks tab reaches
# it, or is listed here with the reason it can't be one (tests/test_tasks.py
# checks it). A new action therefore needs a Task (and its place in
# tui/task_navigation.py), or an entry here.
NO_TASK: dict[str, str] = {
    "brw_settings_save": "takes the whole settings.ini text from the Browser tab's editor",
}


def get_task(task_id: str) -> Task:
    for t in TASKS:
        if t.id == task_id:
            return t
    raise KeyError(task_id)
