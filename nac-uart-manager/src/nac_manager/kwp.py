"""Read a PyPSADiag KWP HAB profile through the NAC diagnostic console."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

KEEP_ALIVE_INTERVAL = 2.0


class KwpReadError(RuntimeError):
    """The adapter or ECU rejected a step in the profile read."""


@dataclass(frozen=True)
class KwpProfile:
    name: str
    tx_id: str
    rx_id: str
    zones: tuple[str, ...]


@dataclass(frozen=True)
class KwpZoneRead:
    zone: str
    reply: str

    @property
    def data(self) -> str | None:
        prefix = "61" + self.zone
        if self.reply.startswith(prefix) and re.fullmatch(r"(?:[0-9A-F]{2})+", self.reply[len(prefix):]):
            return self.reply[len(prefix):]
        return None


def load_kwp_profile(path: Path) -> KwpProfile:
    profile = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(profile, dict) or str(profile.get("protocol")).lower() != "kwp_hab":
        raise ValueError("Select a PyPSADiag profile with protocol kwp_hab")
    if str(profile.get("bus") or "DIAG").upper() != "DIAG":
        raise ValueError("This workflow supports the DIAG bus")
    tx_id = str(profile.get("tx_id", "")).upper()
    rx_id = str(profile.get("rx_id", "")).upper()
    if (not all(re.fullmatch("[0-7][0-9A-F]{2}", can_id) for can_id in (tx_id, rx_id)) or
            tx_id == rx_id or "7DF" in (tx_id, rx_id)):
        raise ValueError("The profile must specify two distinct physical 11-bit CAN IDs")
    definitions = profile.get("zones")
    if not isinstance(definitions, dict) or not definitions:
        raise ValueError("The profile must contain zones")
    zones = tuple(zone.upper() for zone in definitions)
    if len(set(zones)) != len(zones) or any(not re.fullmatch("[0-9A-F]{2}", zone) for zone in zones):
        raise ValueError("The profile must use unique two-digit hexadecimal zone IDs")
    return KwpProfile(str(profile.get("name") or path.stem), tx_id, rx_id, zones)


def read_kwp_profile(
    profile: KwpProfile,
    exchange: Callable[[str], str | dict],
    cancelled: Callable[[], bool],
) -> list[KwpZoneRead]:
    """Read zones in profile order and close an opened session before returning."""

    def send(command: str) -> str:
        reply = exchange(command)
        if not isinstance(reply, str):
            raise KwpReadError(f"Unexpected reply to {command}")
        return reply

    def expect(command: str, *accepted: str) -> None:
        reply = send(command)
        if reply not in accepted:
            raise KwpReadError(f"{command} returned {reply}")

    if cancelled():
        return []
    expect(f">{profile.tx_id}:{profile.rx_id}", "OK")
    if cancelled():
        return []
    expect("10C0", "50C0")
    reads: list[KwpZoneRead] = []
    finished = False
    try:
        next_keep_alive = 0.0
        for zone in profile.zones:
            if cancelled():
                break
            if monotonic() >= next_keep_alive:
                next_keep_alive = monotonic() + KEEP_ALIVE_INTERVAL
                expect("3E", "7E")
                if cancelled():
                    break
            reply = send("21" + zone)
            reads.append(KwpZoneRead(zone, reply))
            if reply.startswith(("ERR connect first", "ERR adapter disconnected", "ERR select an ECU")) or "reconnect" in reply:
                raise KwpReadError(f"Zone {zone} returned {reply}")
        finished = True
    finally:
        try:
            expect("1081", "5081")
        except (OSError, RuntimeError, ValueError):
            if finished:
                raise
    return reads


def run_emfc_b1_test(exchange: Callable[[str], str | dict]) -> str:
    """Capture B1 before asking the NAC to write and restore its temperature bit."""
    profile = KwpProfile("EMF-C", "765", "665", ("B1",))
    saved = read_kwp_profile(profile, exchange, lambda: False)[0].data
    if saved is None or len(saved) != 2:
        raise KwpReadError("The EMF-C did not return a one-byte B1 value")
    try:
        reply = exchange(f"test-emfc-b1 {saved}")
    except (OSError, RuntimeError, ValueError) as exc:
        raise RuntimeError(f"B1 test result lost. Original B1 was {saved}. Verify it before retrying.") from exc
    if not isinstance(reply, str):
        raise KwpReadError(f"Unexpected B1 test result. Original B1 was {saved}.")
    return reply
