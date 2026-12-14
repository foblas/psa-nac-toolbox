"""Press NAC keys without the hardware: inject vuc_key messages through /dev/vuc_sim.

A key press from the VUC is four messages on channel 5, `01 <key> <state>`
with the states 00, 10, 05, 09 (00 = the press). Written to /dev/vuc_sim they
reach the HMI and AudioSystemAdapter exactly as a real press does (see
docs/research/VUC_SIM.md). The key codes are the HMI's `MyEnum::EHnetFlux` enum
(libHmiCommon): INFO_FMUX_* = the dashboard key panel of newer cars,
INFO_HDC_* = the steering-wheel / radio controls.
"""

from __future__ import annotations

from dataclasses import dataclass

SIM_DEVICE = "/dev/vuc_sim"
KEY_CHANNEL = 0x05
PRESS_STATES = (0x00, 0x10, 0x05, 0x09)
GAP_US = 30000  # between the four messages (the real knob: ~20-40 ms)


@dataclass(frozen=True)
class Key:
    code: int
    name: str      # the enum name, without INFO_
    label: str     # button text
    note: str = ""  # what it did on the bench (42.01.72.32)


# The dashboard key panel ("FMUX"). Verified on the bench unless noted.
PANEL_KEYS = [
    Key(0x00, "FMUX_CLIMATE", "Climate", "climate screen"),
    Key(0x01, "FMUX_NAV", "Nav", "navigation map"),
    Key(0x03, "FMUX_MEDIA", "Media", "current source"),
    Key(0x06, "FMUX_PHONE", "Phone", "phone"),
    Key(0x04, "FMUX_WEB", "Apps", "connectivity / Connected Apps"),
    Key(0x02, "FMUX_DRIVE", "Drive", "vehicle: driving functions"),
    Key(0x05, "FMUX_CONFIG", "Settings", "settings (profiles)"),
    Key(0x24, "FMUX_MENU", "Menu", "home menu"),
    Key(0x22, "FMUX_CLIMATE_OPTIONS", "Climate opt.", "climate options"),
    Key(0x21, "FMUX_HYBRID", "Hybrid", "energy flow"),
    Key(0x23, "FMUX_DARK", "Dark", "screen off; another key (e.g. Menu) wakes it"),
]

# Steering wheel / radio controls (HDC). The first six verified via 0x21F.
WHEEL_KEYS = [
    Key(0x0C, "HDC_VOLUME_UP", "Vol +", "volume up"),
    Key(0x0D, "HDC_VOLUME_DWN", "Vol -", "volume down"),
    Key(0x1B, "HDC_MUTE", "Mute", "mute"),
    Key(0x0A, "HDC_SEEK_UP", "Next", "seek up"),
    Key(0x0B, "HDC_SEEK_DWN", "Previous", "seek down"),
    Key(0x11, "HDC_SOURCE", "Source", "next source"),
    Key(0x0F, "HDC_LISTE", "List", "not tried"),
    Key(0x0E, "HDC_SOURCE_TEL", "Tel", "not tried"),
    Key(0x1E, "HDC_RECO_VOC", "Voice", "not tried"),
    Key(0x12, "HDC_OK_MENU", "OK", "not tried"),
    Key(0x13, "HDC_Escape", "Back", "not tried"),
]

ALL_KEYS = {k.code: k for k in PANEL_KEYS + WHEEL_KEYS}


def press_command(code: int, states: tuple[int, ...] = PRESS_STATES, gap_us: int = GAP_US) -> str:
    """A shell command (BusyBox, root) that presses key `code` once."""
    if not 0 <= code <= 0xFF:
        raise ValueError(f"key code out of range: {code}")
    writes = []
    for state in states:
        octal = "".join(f"\\{b:03o}" for b in (KEY_CHANNEL, 0x01, code, state))
        writes.append(f"printf '{octal}' > {SIM_DEVICE}")
    return f"; usleep {gap_us}; ".join(writes)
