"""Browse local NAC update archives and folders from the Tasks form."""

from __future__ import annotations

import os
from pathlib import Path
from string import ascii_uppercase

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, OptionList, Static
from textual.widgets.option_list import Option

from nac_manager.bundle import home
from nac_manager.usbupdate import MAP_NAME, PACKAGE_NAME, RELEASE_NAME, select_packages

PACKAGE_BUILD_DIR = home(up=1) / "dist"


def _starting_directory(source: str) -> Path:
    if source.strip():
        try:
            path = Path(source.strip().strip('"')).expanduser().absolute()
            directory = path if path.is_dir() else path.parent
            if directory.is_dir():
                return directory
        except (OSError, RuntimeError, ValueError):
            pass
    return PACKAGE_BUILD_DIR if PACKAGE_BUILD_DIR.is_dir() else Path.home()


def _windows_drives() -> list[Path]:
    from ctypes import windll

    mask = windll.kernel32.GetLogicalDrives()
    return [Path(f"{letter}:/") for bit, letter in enumerate(ascii_uppercase) if mask & (1 << bit)]


class PackagePicker(ModalScreen[Path | None]):
    BINDINGS = [Binding("escape", "cancel", show=False, description="Cancel"),
                Binding("backspace", "up", show=False, description="Up")]
    DEFAULT_CSS = """
    PackagePicker { align: center middle; }
    #package-picker-box {
        width: 86; max-width: 95%; height: 75%; min-height: 12;
        border: round $primary; background: $surface; padding: 1 2;
    }
    #package-picker-title { text-style: bold; color: $accent; }
    #package-picker-list { height: 1fr; }
    #package-picker-message { height: auto; color: $warning; }
    #package-picker-actions { height: auto; }
    #package-picker-actions Button { margin-right: 1; }
    """

    def __init__(self, source: str) -> None:
        super().__init__()
        self._directory: Path | None = _starting_directory(source)
        self._entries: list[tuple[Path, bool]] = []
        self._location = Static(id="package-picker-location", markup=False)
        self._listing = OptionList(id="package-picker-list")
        self._message = Static(id="package-picker-message", markup=False)
        self._up = Button("Up", id="package-picker-up")
        self._use_folder = Button("Use this folder", id="package-picker-folder", variant="primary")

    def compose(self) -> ComposeResult:
        with Vertical(id="package-picker-box"):
            yield Static("Select NAC packages", id="package-picker-title")
            yield self._location
            yield self._listing
            yield self._message
            with Horizontal(id="package-picker-actions"):
                yield self._up
                yield self._use_folder
                yield Button("Cancel", id="package-picker-cancel")

    def on_mount(self) -> None:
        self._refresh_listing()

    def _refresh_listing(self) -> None:
        directory = self._directory
        entries = []
        message = ""
        try:
            if directory is None:
                entries = [(path, True) for path in _windows_drives()]
            else:
                with os.scandir(directory) as children:
                    for child in children:
                        try:
                            if child.is_dir():
                                entries.append((Path(child.path), True))
                            elif (any(p.fullmatch(child.name) for p in (PACKAGE_NAME, RELEASE_NAME, MAP_NAME))
                                  and child.is_file()):
                                entries.append((Path(child.path), False))
                        except OSError:
                            continue
        except OSError as exc:
            message = f"Could not read this location: {exc.strerror or exc}"
        if not entries and not message:
            message = "No update packages or subfolders here."

        self._entries = sorted(entries, key=lambda entry: (not entry[1], entry[0].name.casefold()))
        self._location.update(str(directory) if directory else "Drives")
        self._message.update(message)
        self._listing.clear_options().add_options(
            Option(Text((path.name + ("/" if is_dir else "")) if path.name else str(path)))
            for path, is_dir in self._entries
        )
        self._listing.highlighted = 0 if self._entries else None
        self._up.disabled = directory is None or (
            directory.parent == directory and os.name != "nt"
        )
        self._use_folder.disabled = not any(
            not is_dir and PACKAGE_NAME.fullmatch(path.name) for path, is_dir in self._entries
        )
        self.call_after_refresh(self._listing.focus)

    def action_up(self) -> None:
        directory = self._directory
        if directory is None:
            return
        if directory.parent != directory:
            self._directory = directory.parent
        elif os.name == "nt":
            self._directory = None
        self._refresh_listing()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        path, is_dir = self._entries[event.option_index]
        if is_dir:
            self._directory = path
            self._refresh_listing()
        else:
            self._select(path)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "package-picker-up":
            self.action_up()
        elif event.button.id == "package-picker-folder" and self._directory is not None:
            self._select(self._directory)
        elif event.button.id == "package-picker-cancel":
            self.action_cancel()

    def _select(self, path: Path) -> None:
        try:
            select_packages(str(path))
        except (OSError, ValueError) as exc:
            self._message.update(str(exc))
            return
        self.dismiss(path)
