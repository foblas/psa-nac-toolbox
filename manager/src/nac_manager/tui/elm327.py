"""ELM327 adapter setup and read-only diagnostic console."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from threading import Event

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Input, OptionList, RichLog, Static
from textual.widgets.option_list import Option

from nac_manager.app import NACManager
from nac_manager.elm327 import Elm327Console
from nac_manager.kwp import KwpReadError, load_kwp_profile, read_kwp_profile, run_emfc_b1_test
from nac_manager.nac_ssh import NacSsh
from nac_manager.tui.tasks import ConfirmScreen

_MAC = re.compile(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}")
_PROGRESS = {"scanning": "Scanning for Bluetooth devices…", "pairing": "Waiting for the Bluetooth PIN request…",
             "connecting": "Connecting to the adapter…"}


class Elm327Screen(Vertical):
    DEFAULT_CSS = """
    Elm327Screen { padding: 0 1; }
    #elm-command-row, #elm-profile-row, .elm-buttons { height: 3; }
    #elm-command, #elm-profile { width: 1fr; }
    #elm-send, #elm-read-profile, #elm-test-b1 { min-width: 8; margin-left: 1; }
    #elm-help { height: 2; color: $text-muted; }
    #elm-log { width: 1fr; border: solid $primary-darken-2; padding: 0 1; }
    #elm-sidebar { width: 36; height: 1fr; padding-left: 1; }
    #elm-sidebar Button { min-width: 0; width: 1fr; }
    #elm-status { min-height: 2; height: auto; margin-bottom: 1; }
    #elm-devices { height: 6; }
    #elm-pin-row { display: none; }
    #elm-pin { width: 2fr; }
    """

    def __init__(self, manager: NACManager) -> None:
        super().__init__()
        self.manager = manager
        self._target = ""
        self._session: Elm327Console | None = None
        self._ready = False
        self._adapter_ready = False
        self._busy = False
        self._pin_required = False
        self._profile_cancel: Event | None = None
        self._test_b1_active = False
        self._history: list[str] = []
        self._history_index = 0

    def compose(self) -> ComposeResult:
        with Horizontal(id="elm-command-row"):
            yield Input(placeholder="Diagnostic command, e.g. >7E0:7E8 or 22F190", id="elm-command", max_length=64)
            yield Button("Send", id="elm-send", variant="primary")
        with Horizontal(id="elm-profile-row"):
            yield Input(placeholder="Path to a PyPSADiag KWP HAB profile (.json)", id="elm-profile")
            yield Button("Read profile", id="elm-read-profile", variant="primary")
            yield Button("Test EMF-C B1", id="elm-test-b1", variant="warning")
        yield Static(">TX:RX selects an ECU   UDS 22DID   KWP 10C0, 21XX, 1081   ATI / ATRV checks the adapter", id="elm-help")
        with Horizontal(id="elm-body"):
            yield RichLog(id="elm-log", wrap=True, max_lines=2000)
            with VerticalScroll(id="elm-sidebar"):
                yield Static("Connect to the NAC over SSH on the Dashboard.", id="elm-status", markup=False)
                with Horizontal(classes="elm-buttons"):
                    yield Button("Open session", id="elm-open", variant="primary")
                    yield Button("Close", id="elm-close")
                with Horizontal(classes="elm-buttons"):
                    yield Button("Paired", id="elm-list")
                    yield Button("Scan", id="elm-scan")
                yield OptionList(id="elm-devices")
                yield Input(placeholder="Bluetooth address", id="elm-address", max_length=17)
                with Horizontal(classes="elm-buttons"):
                    yield Button("Connect", id="elm-connect", variant="primary")
                    yield Button("Pair by address", id="elm-pair")
                with Horizontal(id="elm-pin-row", classes="elm-buttons"):
                    yield Input(placeholder="Bluetooth PIN", id="elm-pin", password=True, max_length=16)
                    yield Button("Send PIN", id="elm-submit-pin", variant="primary")
                yield Button("Disconnect adapter", id="elm-disconnect")

    def on_mount(self) -> None:
        self._update_target()
        self._sync_controls()
        self.set_interval(1, self._update_target)

    def on_unmount(self) -> None:
        if self._profile_cancel:
            self._profile_cancel.set()
        if self._session:
            self._session.close()
            self._session = None

    def _update_target(self) -> None:
        runner = self.manager.runner
        target = runner.ssh_target if self.manager.connected and runner else ""
        if target == self._target:
            return
        if self._session:
            self._close_session("NAC connection changed")
        self._target = target
        self._status("Open a diagnostic session." if target else "Connect to the NAC over SSH on the Dashboard.")
        self._sync_controls()

    def _status(self, message: str) -> None:
        self.query_one("#elm-status", Static).update(message)

    def _log(self, direction: str, message: str) -> None:
        line = Text(datetime.now().strftime("%H:%M:%S.%f")[:-3] + "  ", style="dim")
        style = {">": "cyan", "<": "green", "!": "yellow"}[direction]
        line.append(f"{direction} {message}", style=style)
        self.query_one("#elm-log", RichLog).write(line)

    def _sync_controls(self) -> None:
        idle = self._ready and not self._busy
        self.query_one("#elm-command", Input).disabled = not self._ready or self._pin_required
        for widget_id in ("elm-send", "elm-list", "elm-scan", "elm-address", "elm-devices",
                          "elm-connect", "elm-pair", "elm-disconnect"):
            self.query_one(f"#{widget_id}").disabled = not idle or (self._pin_required and widget_id != "elm-list")
        self.query_one("#elm-open", Button).disabled = not self._target or self._session is not None
        self.query_one("#elm-close", Button).disabled = (
            self._session is None or self._profile_cancel is not None or self._test_b1_active
        )
        can_read = idle and self._adapter_ready and not self._pin_required
        self.query_one("#elm-profile", Input).disabled = not can_read
        self.query_one("#elm-test-b1", Button).disabled = not can_read
        read_button = self.query_one("#elm-read-profile", Button)
        read_button.label = "Cancel read" if self._profile_cancel else "Read profile"
        read_button.disabled = self._profile_cancel.is_set() if self._profile_cancel else not can_read
        self.query_one("#elm-pin-row").display = self._pin_required
        self.query_one("#elm-pin", Input).disabled = not idle
        self.query_one("#elm-submit-pin", Button).disabled = not idle

    def _open_session(self) -> None:
        self._update_target()
        if not self._target or self._session:
            return
        user, _, endpoint = self._target.rpartition("@")
        host, _, port = endpoint.rpartition(":")
        if not host or not port.isdecimal():
            self._log("!", "The Dashboard did not provide a usable SSH address")
            return
        self._session = Elm327Console(NacSsh(host, int(port), user or "root", timeout=75))
        self._busy = True
        self._status("Starting the temporary diagnostic service…")
        self._log("!", f"Opening a diagnostic session on {host}:{port}")
        self._sync_controls()
        self._run(self._session, "list", opening=True)

    def _close_session(self, reason: str) -> None:
        session, self._session = self._session, None
        if session:
            session.close()
        if self._profile_cancel:
            self._profile_cancel.set()
            self._profile_cancel = None
        self._ready = self._adapter_ready = self._busy = self._pin_required = False
        self._test_b1_active = False
        self.query_one("#elm-pin", Input).value = ""
        self.query_one("#elm-address", Input).value = ""
        self.query_one("#elm-devices", OptionList).clear_options()
        self._status("Diagnostic session closed.")
        self._log("!", reason)
        self._sync_controls()

    def _send(self, command: str, *, secret: bool = False) -> bool:
        if not command or not self._session or not self._ready or self._busy:
            return False
        if not secret and command.split(maxsplit=1)[0].casefold() == "pin":
            self._log("!", "Enter the PIN in the Bluetooth PIN field")
            return False
        self._busy = True
        self._log(">", "PIN submitted" if secret else command)
        self._sync_controls()
        self._run(self._session, command)
        return True

    def _progress(self, session: Elm327Console, state: str) -> None:
        if self._session is session:
            description = _PROGRESS.get(state, state)
            self._status(description)
            self._log("!", description)

    def _reply(self, session: Elm327Console, result: str | dict, opening: bool) -> None:
        if self._session is not session:
            return
        if opening:
            self._ready = True
            self._status("Session open. Select a paired adapter or scan.")
        self._busy = False
        if isinstance(result, str):
            self._log("!" if result.startswith("ERR") else "<", result)
        elif "devices" in result:
            options = []
            for device in result["devices"]:
                name = device["name"] or device["address"]
                label = f'{name} · {"paired" if device["paired"] else "nearby"}'
                options.append(Option(Text(label), id=device["address"]))
            self.query_one("#elm-devices", OptionList).clear_options().add_options(options)
            scope = "paired" if result["state"] == "paired-devices" else "nearby"
            self._log("<", f"{len(options)} {scope} Bluetooth devices")
            if not self._pin_required and not opening and scope == "nearby":
                self._status("Select an adapter from the scan." if options else
                             "No devices found. Scan again or pair by address.")
        else:
            state = str(result.get("state", ""))
            message = str(result.get("message") or state.replace("-", " ").capitalize())
            self._pin_required = state == "pin-required"
            if state in {"ready", "disconnected", "connecting", "pin-required"}:
                self._adapter_ready = state == "ready"
            self._status(message)
            self._log("!" if state == "error" else "<", message)
        self._sync_controls()

    def _failed(self, session: Elm327Console, error: str) -> None:
        if self._session is session:
            self._close_session(error)

    @work(thread=True, exit_on_error=False)
    def _run(self, session: Elm327Console, command: str, *, opening: bool = False) -> None:
        try:
            if opening:
                session.open()
            reply = session.request(command, lambda state: self.app.call_from_thread(self._progress, session, state))
            self.app.call_from_thread(self._reply, session, reply, opening)
        except (OSError, RuntimeError, ValueError) as exc:
            session.close()
            try:
                self.app.call_from_thread(self._failed, session, str(exc))
            except RuntimeError:
                pass  # The app may be shutting down.

    def _submit_command(self) -> None:
        field = self.query_one("#elm-command", Input)
        command = field.value.strip()
        if self._send(command):
            self._history.append(command)
            self._history_index = len(self._history)
            field.value = ""
            field.focus()

    def _submit_profile(self) -> None:
        if self._profile_cancel:
            self._profile_cancel.set()
            self._status("Finishing the current request and closing the ECU session…")
            self._sync_controls()
            return
        if not self._session or not self._adapter_ready or self._busy or self._pin_required:
            return
        path = self.query_one("#elm-profile", Input).value.strip().strip('"')
        if not path:
            self._log("!", "Enter a PyPSADiag profile path")
            return
        self._profile_cancel = Event()
        self._busy = True
        self._status("Opening the KWP profile…")
        self._sync_controls()
        self._run_profile(self._session, Path(path), self._profile_cancel)

    def _profile_log(self, session: Elm327Console, direction: str, message: str) -> None:
        if self._session is session:
            self._log(direction, message)

    def _batch_done(self, session: Elm327Console, summary: str, error: bool) -> None:
        if self._session is session:
            self._profile_cancel = None
            self._test_b1_active = False
            self._busy = False
            self._status(summary)
            self._log("!" if error else "<", summary)
            self._sync_controls()

    def _batch_request(self, session: Elm327Console, command: str) -> str | dict:
        self.app.call_from_thread(self._profile_log, session, ">", command)
        reply = session.request(command, lambda state: self.app.call_from_thread(self._progress, session, state))
        self.app.call_from_thread(self._profile_log, session, "<", str(reply))
        return reply

    @work(thread=True, exit_on_error=False)
    def _run_profile(self, session: Elm327Console, path: Path, cancel: Event) -> None:
        try:
            profile = load_kwp_profile(path.expanduser())
        except (OSError, RuntimeError, ValueError) as exc:
            self.app.call_from_thread(self._batch_done, session, str(exc), True)
            return
        try:
            self.app.call_from_thread(self._profile_log, session, "!", f"Reading {profile.name}")
            reads = read_kwp_profile(profile, lambda command: self._batch_request(session, command), cancel.is_set)
        except KwpReadError as exc:
            self.app.call_from_thread(self._batch_done, session, str(exc), True)
        except (OSError, RuntimeError, ValueError) as exc:
            session.close()
            try:
                self.app.call_from_thread(self._failed, session, str(exc))
            except RuntimeError:
                pass
        else:
            count = sum(read.data is not None for read in reads)
            action = "Read cancelled" if cancel.is_set() else "Read complete"
            self.app.call_from_thread(self._batch_done, session,
                                      f"{action} · {count}/{len(profile.zones)} zones returned data", False)

    def _confirm_b1(self, confirmed: bool) -> None:
        if not confirmed or not self._session or not self._adapter_ready or self._busy or self._pin_required:
            return
        self._test_b1_active = self._busy = True
        self._status("Testing the EMF-C temperature setting…")
        self._sync_controls()
        self._run_b1_test(self._session)

    @work(thread=True, exit_on_error=False)
    def _run_b1_test(self, session: Elm327Console) -> None:
        try:
            result = run_emfc_b1_test(lambda command: self._batch_request(session, command))
        except KwpReadError as exc:
            self.app.call_from_thread(self._batch_done, session, str(exc), True)
        except (OSError, RuntimeError, ValueError) as exc:
            session.close()
            try:
                self.app.call_from_thread(self._failed, session, str(exc))
            except RuntimeError:
                pass
        else:
            self.app.call_from_thread(self._batch_done, session, result, result.startswith("ERR"))

    def _submit_pin(self) -> None:
        field = self.query_one("#elm-pin", Input)
        pin = field.value.strip()
        if not self._pin_required or not re.fullmatch(r"[0-9]{1,16}", pin):
            self._log("!", "Enter the Bluetooth PIN using 1 to 16 digits")
            return
        if self._send(f"pin {pin}", secret=True):
            field.value = ""

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.id == "elm-devices" and event.option.id:
            self.query_one("#elm-address", Input).value = event.option.id

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "elm-command":
            self._submit_command()
        elif event.input.id == "elm-profile":
            self._submit_profile()
        elif event.input.id == "elm-pin":
            self._submit_pin()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button = event.button.id
        if button == "elm-open":
            self._open_session()
        elif button == "elm-close":
            self._close_session("Diagnostic session closed")
        elif button == "elm-send":
            self._submit_command()
        elif button == "elm-read-profile":
            self._submit_profile()
        elif button == "elm-test-b1":
            # A double press would stack a second confirmation behind the first.
            if isinstance(self.app.screen, ConfirmScreen):
                return
            self.app.push_screen(ConfirmScreen(
                "Run on the bench EMF-C. The test changes the temperature unit, checks the result, "
                "then restores and verifies the original value. Keep the display and adapter powered."
            ), self._confirm_b1)
        elif button == "elm-submit-pin":
            self._submit_pin()
        elif button in {"elm-connect", "elm-pair"}:
            address = self.query_one("#elm-address", Input).value.strip()
            if _MAC.fullmatch(address):
                operation = "connect" if button == "elm-connect" else "pair"
                self._send(f"{operation} {address.upper()}")
            else:
                self._log("!", "Select an adapter or enter its Bluetooth address")
        elif button in {"elm-list", "elm-scan", "elm-disconnect"}:
            self._send(button.removeprefix("elm-"))

    def on_key(self, event) -> None:
        field = self.query_one("#elm-command", Input)
        if field.has_focus and self._history and event.key in {"up", "down"}:
            offset = -1 if event.key == "up" else 1
            self._history_index = max(0, min(len(self._history), self._history_index + offset))
            field.value = self._history[self._history_index] if self._history_index < len(self._history) else ""
            field.cursor_position = len(field.value)
            event.prevent_default()
            event.stop()
