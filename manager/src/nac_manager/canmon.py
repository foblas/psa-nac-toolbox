"""CAN monitor: the CAN frames the NAC receives, from /dev/vuc_spy.

The VUC (the car-side microcontroller) passes CAN data to the NAC over a
serial link. The NAC's vuc driver puts a copy of every link frame, both
directions, into /dev/vuc_spy while it is open; reading it takes nothing
away from SensorFramework (the normal reader of /dev/vuc_can). The program
nac-vucspy streams those copies as hex lines (see nac/tools/vucspy/ and
docs/research/VUC_SIM.md). This module decodes them and keeps a table per CAN ID.

One spy copy:
    byte 0     1 = from the VUC, 0 = to the VUC
    byte 1     link (1 = main)
    byte 4..7  time, ms, little-endian (NAC uptime)
    byte 8..   the link frame: aa aa, seq, length, payload, checksum
The payload is a channel byte and that channel's message. Channel 2 is
/dev/vuc_can:
    02 03|04 <VUC ms, 4 bytes BE> <ID, 2 BE> <len> <data>   (with timestamp)
    02 01    <ID, 2 BE> <len> <data>                        (without)
    02 06|07|08|09|0a|0b|0c|0e ...                          status messages
Channel 7 is the VUC's text log.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Callable

BIN = "/Data/mnt-wt/custom/bin/nac-vucspy"
STREAM_COMMAND = f"killall nac-vucspy 2>/dev/null; exec {BIN} -t 0 -k"

CAN_CHANNEL = 0x02
KEY_CHANNEL = 0x05
LOG_CHANNEL = 0x07

# Steering-wheel radio controls: CAN 0x21F (AEE2004). The VUC doesn't pass it on
# to vuc_can; it turns each button press into vuc_key messages
# "01 <key> 00 / 10 / 05 / 09" (state 00 = the press). Verified on the bench
# with the VAN/CAN bridge's virtual presses (see docs/research/VUC_SIM.md).
STEERING_WHEEL_ID = 0x21F
# (name, byte, mask, vuc_key code); the first match wins (mute = both volume bits)
STEERING_KEYS = [
    ("mute", 0, 0x0C, 0x1B),
    ("volume +", 0, 0x08, 0x0C),
    ("volume -", 0, 0x04, 0x0D),
    ("next", 0, 0x80, 0x0A),
    ("previous", 0, 0x40, 0x0B),
    ("source", 2, 0x40, 0x11),
]
KEY_NAMES = {code: name for name, _, _, code in STEERING_KEYS}


def steering_key(data: bytes) -> tuple[str, int] | None:
    """The button pressed in a 0x21F payload, as (name, vuc_key code), or None."""
    for name, i, mask, code in STEERING_KEYS:
        if len(data) > i and data[i] & mask == mask:
            return name, code
    return None
STATUS_TYPES = {0x06, 0x07, 0x08, 0x09, 0x0A, 0x0B, 0x0C, 0x0E}
RECENT_S = 2.0      # a byte that changed within this long is shown as recently changed
MAX_CHANGES = 2000  # change log entries kept
MAX_VALUES = 1024   # distinct payloads remembered per ID (for "only new values")
MAX_MESSAGE = 64    # bytes of a channel message kept for the channel view

# /dev/vuc_<name> per channel (low 6 bits of the channel byte; see VUC_SIM.md).
# Messages to the VUC have flag bits set in the channel byte (e.g. 0x42 for
# vuc_can, 0x81 for vuc_sys).
CHANNELS = {0x01: "sys", 0x02: "can", 0x04: "amp", 0x05: "key", 0x06: "pers", 0x07: "tra",
            0x09: "swl", 0x0B: "engsnd", 0x0F: "lvds", 0x10: "dia", 0x11: "pro", 0x12: "sel",
            0x13: "usbvbus", 0x15: "ecnr", 0x16: "lcevent", 0x21: "aud", 0x22: "rad",
            0x23: "blu", 0x25: "dab", 0x26: "spy", 0x27: "canspy", 0x30: "dabserv",
            0x31: "key2", 0x32: "test", 0x33: "key3"}
FROM_VUC = 0x100  # channel-view keys: FROM_VUC | channel byte, or the channel byte alone (to the VUC)


def channel_key(spy: "SpyFrame") -> int:
    return (FROM_VUC if spy.from_vuc else 0) | (spy.channel or 0)


def channel_name(key: int) -> str:
    """'vuc_key' for a channel-view key (from the low 6 bits of the channel byte)."""
    ch = key & 0xFF
    name = CHANNELS.get(ch & 0x3F)
    return f"vuc_{name}" if name else "?"


@dataclass
class SpyFrame:
    from_vuc: bool
    time_ms: int
    channel: int | None   # None: an ack (no payload)
    payload: bytes


@dataclass
class CanFrame:
    time_ms: int          # NAC time (spy header)
    can_id: int
    data: bytes


def parse_line(line: str) -> bytes | None:
    """One nac-vucspy line ("<ms> <len>: <hex> ...") -> the bytes; None for
    keep-alive lines ("# ...") and anything else."""
    head, sep, rest = line.partition(":")
    if not sep or head.lstrip().startswith("#"):
        return None
    try:
        return bytes(int(x, 16) for x in rest.split())
    except ValueError:
        return None


def parse_spy(raw: bytes) -> SpyFrame | None:
    """A spy copy -> direction, time and payload; None if it isn't a link frame."""
    if len(raw) < 12 or raw[8:10] != b"\xaa\xaa":
        return None
    length = raw[11]
    payload = raw[12:12 + length]
    return SpyFrame(raw[0] == 1, int.from_bytes(raw[4:8], "little"),
                    payload[0] if payload else None, payload[1:] if payload else b"")


def can_frame(spy: SpyFrame) -> CanFrame | None:
    """The CAN frame in a channel-2 message from the VUC, if it is one."""
    if not spy.from_vuc or spy.channel != CAN_CHANNEL or not spy.payload:
        return None
    p, kind = spy.payload, spy.payload[0]
    if kind in (0x03, 0x04):
        if len(p) < 8:
            return None
        cid, n = int.from_bytes(p[5:7], "big"), p[7]
        return CanFrame(spy.time_ms, cid, p[8:8 + n])
    if kind in STATUS_TYPES or kind >= 0x80 or len(p) < 4:
        return None
    cid, n = int.from_bytes(p[1:3], "big"), p[3]
    return CanFrame(spy.time_ms, cid, p[4:4 + n])


@dataclass
class IdState:
    can_id: int
    count: int = 0
    data: bytes = b""
    first_ms: int = 0
    last_ms: int = 0
    period_ms: float = 0.0     # running average of the gaps
    changes: int = 0           # times the data changed
    changed_at: list[float] = field(default_factory=list)  # per byte: wall time it last changed
    last_change: float = 0.0   # wall time of the last change (0: never)
    seen_at: float = 0.0       # wall time it was first seen
    values: set[bytes] = field(default_factory=set)  # payloads seen so far (up to MAX_VALUES)


@dataclass
class Change:
    wall: float
    time_ms: int
    can_id: int
    old: bytes
    new: bytes
    first: bool = False        # a new ID
    novel: bool = True         # a payload this ID hasn't had before (cycling/multiplexed
                               # frames repeat old ones)

    def changed_bytes(self) -> list[int]:
        n = max(len(self.old), len(self.new))
        return [i for i in range(n) if (self.old[i:i + 1] != self.new[i:i + 1])]


class CanTable:
    """Per-ID state and a change log; fed from the reader thread, read from
    the UI thread (all under one lock).

    The table the stream feeds (spy_monitor()) also keeps .channels: the same
    tracking per VUC channel and direction, for the channel view."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.ids: dict[int, IdState] = {}
        self.changes: list[Change] = []
        self.change_seq = 0              # changes ever logged (the log keeps the last MAX_CHANGES)
        self.frames = 0
        self.log_lines: list[str] = []   # VUC text log (channel 7)
        self.log_seq = 0
        self.other = 0                   # other messages from the VUC
        # every channel, both directions: key = channel_key(), data = the message
        # (the same tracking as for CAN IDs; created only for the top-level table)
        self.channels: CanTable | None = None
        # called with each CAN frame fed in (e.g. LinkCompare.nac_frame)
        self.listener: Callable[[CanFrame, float], None] | None = None
        # called with each key message from the VUC: (key code, state, wall)
        self.key_listener: Callable[[int, int, float], None] | None = None

    def clear(self) -> None:
        with self.lock:
            self.ids.clear()
            self.changes.clear()
            self.log_lines.clear()
            self.frames = self.other = 0
            # the sequence numbers keep counting, so readers just see nothing new
        if self.channels is not None:
            self.channels.clear()

    def feed_line(self, line: str, wall: float) -> CanFrame | None:
        raw = parse_line(line)
        if raw is None:
            return None
        spy = parse_spy(raw)
        if spy is None:
            return None
        if self.channels is not None and spy.channel is not None:
            self.channels.add(CanFrame(spy.time_ms, channel_key(spy), spy.payload[:MAX_MESSAGE]), wall)
        if (spy.from_vuc and spy.channel == KEY_CHANNEL and len(spy.payload) >= 3 and spy.payload[0] == 0x01
                and self.key_listener is not None):
            self.key_listener(spy.payload[1], spy.payload[2], wall)
        if spy.from_vuc and spy.channel == LOG_CHANNEL:
            text = spy.payload.split(b"\x0d")[0]
            # the log message starts after a small binary header, at '<'
            start = text.find(b"<")
            with self.lock:
                self.log_lines.append(text[start if start >= 0 else 0:].decode("latin-1", "replace"))
                self.log_seq += 1
                del self.log_lines[:-500]
            return None
        frame = can_frame(spy)
        if frame is None:
            if spy.from_vuc and spy.channel is not None:
                with self.lock:
                    self.other += 1
            return None
        self.add(frame, wall)
        if self.listener is not None:
            self.listener(frame, wall)
        return frame

    def add(self, f: CanFrame, wall: float) -> None:
        with self.lock:
            self.frames += 1
            st = self.ids.get(f.can_id)
            if st is None:
                st = self.ids[f.can_id] = IdState(f.can_id, first_ms=f.time_ms, seen_at=wall,
                                                  changed_at=[0.0] * len(f.data))
                st.count, st.data, st.last_ms = 1, f.data, f.time_ms
                st.values.add(f.data)
                self._log(Change(wall, f.time_ms, f.can_id, b"", f.data, first=True))
                return
            gap = f.time_ms - st.last_ms
            if gap > 0:
                st.period_ms = gap if not st.period_ms else st.period_ms * 0.8 + gap * 0.2
            st.count += 1
            st.last_ms = f.time_ms
            if f.data != st.data:
                ch = Change(wall, f.time_ms, f.can_id, st.data, f.data, novel=f.data not in st.values)
                if len(st.values) < MAX_VALUES:
                    st.values.add(f.data)
                if len(st.changed_at) < len(f.data):
                    st.changed_at += [0.0] * (len(f.data) - len(st.changed_at))
                for i in ch.changed_bytes():
                    if i < len(st.changed_at):
                        st.changed_at[i] = wall
                st.data, st.changes, st.last_change = f.data, st.changes + 1, wall
                self._log(ch)

    def _log(self, ch: Change) -> None:
        self.changes.append(ch)
        self.change_seq += 1
        del self.changes[:-MAX_CHANGES]

    def snapshot(self) -> list[IdState]:
        """Copies of the per-ID states, sorted by ID."""
        with self.lock:
            return [IdState(s.can_id, s.count, s.data, s.first_ms, s.last_ms, s.period_ms, s.changes,
                            list(s.changed_at), s.last_change, s.seen_at, set())
                    for _, s in sorted(self.ids.items())]

    def changes_since(self, seq: int) -> tuple[list[Change], int]:
        """Change-log entries logged after *seq* (a value returned before; 0 at
        first), and the new value. Entries already trimmed are skipped."""
        with self.lock:
            new = min(self.change_seq - seq, len(self.changes))
            return (self.changes[-new:] if new > 0 else []), self.change_seq

    def log_since(self, seq: int) -> tuple[list[str], int]:
        with self.lock:
            new = min(self.log_seq - seq, len(self.log_lines))
            return (self.log_lines[-new:] if new > 0 else []), self.log_seq


def spy_monitor() -> CanTable:
    """The table for a nac-vucspy stream: CAN IDs, and .channels for all channels."""
    t = CanTable()
    t.channels = CanTable()
    return t


def fmt_id(can_id: int) -> str:
    return f"{can_id:03X}"


def fmt_data(data: bytes) -> str:
    return " ".join(f"{b:02X}" for b in data)


# --- the bridge compared with the NAC -------------------------------------------------

DELIVERY_TIMEOUT_S = 5.0   # a bridge change not seen at the NAC within this long: not delivered
EARLY_S = 0.5              # the NAC's copy may reach the PC before the bridge's report (the
                           # bridge batches its monitor over Wi-Fi, ~20-60 ms behind): look
                           # this far back. Short, as counters repeat their values.
PERIODIC_TOLERANCE = 0.35  # NAC period within this fraction of the bridge's: forwarded periodically


@dataclass
class Delivery:
    """A change the bridge sent, and whether (and how fast) the NAC got it."""
    wall: float                # when the bridge sent it (PC time)
    can_id: int
    old: bytes
    new: bytes
    latency_ms: float | None   # None: not delivered (yet); < 0: the NAC's copy reached the PC first
    done: bool = False         # delivered or given up
    overtaken: bool = False    # a newer value reached the NAC first (not counted as missed)
    novel: bool = True         # a value the bridge hadn't sent for this ID before
    key: str = ""              # a steering-wheel press (0x21F): the button, e.g. "volume +"
    key_code: int | None = None  # ... and the vuc_key code it should arrive as


@dataclass
class CompareRow:
    can_id: int
    bridge: IdState | None
    nac: IdState | None
    status: str                # "same", "differs", "not seen yet", "NAC only", "as keys"
    forwarding: str            # "periodic", "on change", "as vuc_key", "not forwarded", ""
    delivered: int = 0
    missed: int = 0
    overtaken: int = 0
    last_latency_ms: float | None = None


class LinkCompare:
    """What the bridge sends (its monitor, destination/outgoing) next to
    what the NAC receives (the VUC tab's CAN table). Both are timed on the
    PC, so latencies include the two network paths (roughly)."""

    def __init__(self, nac: CanTable) -> None:
        self.nac = nac
        self.bridge = CanTable()
        self.lock = threading.Lock()
        self._pending: dict[int, list[Delivery]] = {}
        self.deliveries: list[Delivery] = []   # finished ones, for the log
        self.delivery_seq = 0
        self._stats: dict[int, list] = {}      # id -> [delivered, missed, last latency, overtaken]
        self._recent_nac: dict[int, list[tuple[float, bytes]]] = {}  # id -> (wall, data), last EARLY_S
        self._pending_keys: list[Delivery] = []           # 0x21F presses waiting for their vuc_key
        self._recent_keys: list[tuple[float, int]] = []   # (wall, key code) pressed at the NAC, last EARLY_S
        nac.listener = self.nac_frame
        nac.key_listener = self.nac_key

    def clear(self) -> None:
        self.bridge.clear()
        with self.lock:
            self._pending.clear()
            self.deliveries.clear()
            self._stats.clear()
            self._recent_nac.clear()
            self._pending_keys.clear()
            self._recent_keys.clear()

    def bridge_frame(self, can_id: int, data: bytes, wall: float) -> None:
        with self.bridge.lock:
            prev = self.bridge.ids.get(can_id)
            old = prev.data if prev else None
            novel = prev is None or data not in prev.values
        self.bridge.add(CanFrame(int(wall * 1000), can_id, data), wall)
        if can_id == STEERING_WHEEL_ID:
            self._steering_wheel(old, data, wall)
            return  # never on vuc_can: followed as key presses instead
        if old is not None and old != data:  # a change (not the first sight)
            d = Delivery(wall, can_id, old, data, None, novel=novel)
            with self.lock:
                # the NAC's copy may already be here
                for t, nac_data in reversed(self._recent_nac.get(can_id, [])):
                    if nac_data == data and wall - t <= EARLY_S:
                        d.latency_ms, d.done = (t - wall) * 1000, True
                        self._finish(d)
                        return
                self._pending.setdefault(can_id, []).append(d)

    def nac_frame(self, f: CanFrame, wall: float) -> None:
        with self.lock:
            recent = self._recent_nac.setdefault(f.can_id, [])
            recent.append((wall, f.data))
            while recent and wall - recent[0][0] > EARLY_S:
                recent.pop(0)
            waiting = self._pending.get(f.can_id)
            if not waiting:
                return
            for i, d in enumerate(waiting):
                if d.new == f.data:
                    d.latency_ms, d.done = (wall - d.wall) * 1000, True
                    # older changes of this ID were overtaken: the NAC got a newer value
                    for older in waiting[:i]:
                        older.done = older.overtaken = True
                        self._finish(older)
                    self._finish(d)
                    del waiting[:i + 1]
                    return

    def _steering_wheel(self, old: bytes | None, data: bytes, wall: float) -> None:
        """A 0x21F press (a button pressed now that wasn't before): it should
        arrive at the NAC as that button's vuc_key code."""
        key = steering_key(data)
        if key is None or key == (steering_key(old) if old else None):
            return
        name, code = key
        d = Delivery(wall, STEERING_WHEEL_ID, old or b"", data, None, key=name, key_code=code)
        with self.lock:
            for t, got in reversed(self._recent_keys):  # the key event may already be here
                if got == code and wall - t <= EARLY_S:
                    d.latency_ms, d.done = (t - wall) * 1000, True
                    self._recent_keys.remove((t, got))
                    self._finish(d)
                    return
            self._pending_keys.append(d)

    def nac_key(self, code: int, state: int, wall: float) -> None:
        """A key message from the VUC; state 0 is the press."""
        if state != 0:
            return
        with self.lock:
            for i, d in enumerate(self._pending_keys):
                if d.key_code == code:
                    d.latency_ms, d.done = (wall - d.wall) * 1000, True
                    del self._pending_keys[i]
                    self._finish(d)
                    return
            self._recent_keys.append((wall, code))
            while self._recent_keys and wall - self._recent_keys[0][0] > EARLY_S:
                self._recent_keys.pop(0)

    def sweep(self, now: float) -> None:
        """Give up on changes the NAC didn't get within DELIVERY_TIMEOUT_S."""
        with self.lock:
            while self._pending_keys and now - self._pending_keys[0].wall > DELIVERY_TIMEOUT_S:
                d = self._pending_keys.pop(0)
                d.done = True
                self._finish(d)
            for waiting in self._pending.values():
                while waiting and now - waiting[0].wall > DELIVERY_TIMEOUT_S:
                    d = waiting.pop(0)
                    d.done = True
                    self._finish(d)

    def _finish(self, d: Delivery) -> None:
        st = self._stats.setdefault(d.can_id, [0, 0, None, 0])
        if d.overtaken:
            st[3] += 1
            return  # not logged: a newer value got through
        if d.latency_ms is not None:
            st[0] += 1
            st[2] = d.latency_ms
        else:
            st[1] += 1
        self.deliveries.append(d)
        self.delivery_seq += 1
        del self.deliveries[:-MAX_CHANGES]

    def deliveries_since(self, seq: int) -> tuple[list[Delivery], int]:
        with self.lock:
            new = min(self.delivery_seq - seq, len(self.deliveries))
            return (self.deliveries[-new:] if new > 0 else []), self.delivery_seq

    def rows(self) -> list[CompareRow]:
        b = {s.can_id: s for s in self.bridge.snapshot()}
        n = {s.can_id: s for s in self.nac.snapshot()}
        with self.lock:
            stats = {k: list(v) for k, v in self._stats.items()}
        out = []
        for can_id in sorted(set(b) | set(n)):
            bs, ns = b.get(can_id), n.get(can_id)
            if bs and ns:
                status = "same" if bs.data == ns.data else "differs"
            elif bs:
                status = "not seen yet"  # on-change IDs only show up at the NAC when they change
            else:
                status = "NAC only"
            st = stats.get(can_id, [0, 0, None, 0])
            forwarding = ""
            if bs and ns and bs.period_ms and ns.count > 2:
                periodic = ns.period_ms and abs(ns.period_ms - bs.period_ms) <= PERIODIC_TOLERANCE * bs.period_ms
                forwarding = "periodic" if periodic else "on change"
            elif bs and ns:
                forwarding = "on change"
            if can_id == STEERING_WHEEL_ID and bs and not ns:
                status = "as keys"            # the VUC turns it into vuc_key presses
                forwarding = "as vuc_key" if st[0] else ""
            if bs and st[1] and not st[0]:
                forwarding = "not forwarded"  # changed at the bridge, never got through
            out.append(CompareRow(can_id, bs, ns, status, forwarding, delivered=st[0], missed=st[1],
                                  overtaken=st[3], last_latency_ms=st[2]))
        return out
