"""VUC tab: live traffic between the NAC and the VUC, with changes highlighted.

Streams nac-vucspy (a copy of the VUC link, /dev/vuc_spy) over SSH; see
nac_manager.canmon. /dev/vuc_spy has one reader queue, so both views share
one stream:

- CAN: one row per CAN ID (vuc_can, channel 2): count, period, the data.
- Channels: one row per VUC channel and direction (from / to the VUC): count,
  period, the last message.
- Bridge <-> NAC (with "Bridge" on): what the PSA VAN/CAN bridge ([bridge] host
  in config.toml) sends on the NAC's CAN bus next to what the NAC received
  (0x21F, the steering-wheel buttons, is followed into the vuc_key presses the
  VUC makes of it):
  per ID the status, how the VUC forwards it (periodic / on change / not
  forwarded), both data with the differing bytes in red, and for each change
  the bridge made, whether and how fast the NAC got it (nac_manager.bridge,
  canmon.LinkCompare). The bridge's monitor runs a little behind, so a
  negative latency means the NAC's copy reached the PC first.
- Keys: buttons that press the key panel (FMUX) and steering-wheel keys as if
  from the car, through /dev/vuc_sim (nac_manager.vuckeys). Doesn't need Start.

In both, bytes that just changed are highlighted (yellow background), bytes
that have changed before are yellow, new rows green. Each view has a change
log ("Only new values": only payloads not seen before for that row, so
cycling or multiplexed messages don't flood it); the VUC's own text log can
be added.
"""

from __future__ import annotations

import hashlib
import threading
import time

from rich.markup import escape
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import (Button, Checkbox, DataTable, Input, RichLog, Static, TabbedContent,
                             TabPane)

from nac_manager import bridge, canmon, remote_files
from nac_manager.app import NACManager
from nac_manager import vuckeys
from nac_manager.nac_ssh import NacSsh
from nac_manager.shell.quoting import shell_quote
from nac_manager.tui.worker_errors import WorkerErrorMixin

NEW_S = 5.0          # a row seen for the first time within this long is shown as new
MESSAGE_BYTES = 24   # bytes of a channel message shown in the table
# Channels whose changes stay out of the Channels log (only their first message
# is logged): vuc_can from the VUC (the CAN view; every message differs by its
# timestamp) and the VUC's text log ("VUC log").
SHOWN_ELSEWHERE = {canmon.FROM_VUC | canmon.CAN_CHANNEL, canmon.FROM_VUC | canmon.LOG_CHANNEL}


def _plain(value: object) -> str:
    return value.plain if isinstance(value, Text) else str(value)


def data_text(st: canmon.IdState, now: float, limit: int = 0) -> Text:
    t = Text()
    data = st.data[:limit] if limit else st.data
    for i, b in enumerate(data):
        if i:
            t.append(" ")
        at = st.changed_at[i] if i < len(st.changed_at) else 0.0
        style = ("bold black on yellow" if at and now - at < canmon.RECENT_S else
                 "yellow" if at else "")
        t.append(f"{b:02X}", style=style)
    if limit and len(st.data) > limit:
        t.append(f" â€¦+{len(st.data) - limit}", style="dim")
    return t


def change_text(ch: canmon.Change, label: str | None = None) -> Text:
    """A change-log line; *label* names the row (default: the CAN ID)."""
    name = label if label is not None else canmon.fmt_id(ch.can_id)
    t = Text(f"{ch.time_ms / 1000:10.3f}  ", style="dim")
    if ch.first:
        t.append(f"NEW {name}  ", style="bold green")
        t.append(canmon.fmt_data(ch.new))
        return t
    t.append(f"    {name}  ", style="bold")
    changed = set(ch.changed_bytes())
    for i in range(max(len(ch.old), len(ch.new))):
        if i:
            t.append(" ")
        b = ch.new[i:i + 1]
        t.append(f"{b[0]:02X}" if b else "--", style="bold black on yellow" if i in changed else "")
    t.append("   was ", style="dim")
    t.append(canmon.fmt_data(ch.old), style="dim")
    return t


CMP_WIDTHS = {"status": 12, "fwd": 13, "bdata": 23, "ndata": 23, "counts": 17, "ok": 9, "missed": 6,
              "lat": 10}
STATUS_STYLE = {"same": "green", "differs": "bold yellow", "not seen yet": "dim", "NAC only": "cyan",
                "as keys": "green"}


def diff_text(data: bytes | None, other: bytes | None) -> Text:
    """*data* as hex, bytes that differ from *other* in red."""
    t = Text()
    if data is None:
        return t
    for i, b in enumerate(data):
        if i:
            t.append(" ")
        differs = other is not None and other[i:i + 1] != data[i:i + 1]
        t.append(f"{b:02X}", style="bold red" if differs else "")
    return t


def delivery_text(d: canmon.Delivery) -> Text:
    """A log line for a bridge change and whether the NAC got it."""
    t = Text(f"{time.strftime('%H:%M:%S', time.localtime(d.wall))}  ", style="dim")
    t.append(f"{canmon.fmt_id(d.can_id)}  ", style="bold")
    if d.key:  # a steering-wheel press, followed into vuc_key
        t.append(f"{d.key} pressed ({canmon.fmt_data(d.new)})", style="bold black on yellow")
        t.append(f"   -> vuc_key {d.key_code:02X}:", style="dim")
        if d.latency_ms is None:
            t.append("   NOT received by the NAC", style="bold red")
        elif d.latency_ms < 0:
            t.append(f"   got it ({-d.latency_ms:.0f} ms before the bridge's report)", style="green")
        else:
            t.append(f"   got it after {d.latency_ms:.0f} ms", style="green")
        return t
    changed = {i for i in range(max(len(d.old), len(d.new))) if d.old[i:i + 1] != d.new[i:i + 1]}
    for i, b in enumerate(d.new):
        if i:
            t.append(" ")
        t.append(f"{b:02X}", style="bold black on yellow" if i in changed else "")
    t.append("   was ", style="dim")
    t.append(canmon.fmt_data(d.old), style="dim")
    if d.latency_ms is None:
        t.append("   NOT received by the NAC", style="bold red")
    elif d.latency_ms < 0:
        t.append(f"   NAC: got it ({-d.latency_ms:.0f} ms before the bridge's report)", style="green")
    else:
        t.append(f"   NAC: got it after {d.latency_ms:.0f} ms", style="green")
    return t


def _key_tip(key: vuckeys.Key) -> str:
    return f"vuc_key {key.code:02X} = INFO_{key.name}: {key.note}"


def channel_label(key: int) -> str:
    """'from 05 vuc_key' / 'to   42 vuc_can'."""
    direction = "from" if key & canmon.FROM_VUC else "to  "
    return f"{direction} {key & 0xFF:02X} {canmon.channel_name(key)}"


def parse_filter(text: str) -> set[int]:
    """'0F6 120, 1a1' -> {0x0F6, 0x120, 0x1A1}; empty or unreadable: no filter."""
    ids = set()
    for part in text.replace(",", " ").split():
        try:
            ids.add(int(part, 16))
        except ValueError:
            continue
    return ids


def channel_matches(key: int, wanted: set[int]) -> bool:
    """The filter for the channel view: the channel byte, or its low 6 bits."""
    ch = key & 0xFF
    return ch in wanted or (ch & 0x3F) in wanted


class VucScreen(WorkerErrorMixin, Vertical):
    DEFAULT_CSS = """
    VucScreen { height: 1fr; }
    #can-filter { width: 26; }
    #can-status { width: 1fr; padding: 0 1; height: 3; content-align: left middle; }
    #can-controls > Checkbox { width: auto; }
    """

    CAN_COLUMNS = (("ID", "id"), ("Count", "count"), ("Period ms", "period"), ("Data", "data"),
                   ("Changes", "changes"), ("Last change", "last"))
    CH_COLUMNS = (("Direction", "dir"), ("Ch", "ch"), ("Device", "name"), ("Count", "count"),
                  ("Period ms", "period"), ("Last message", "data"), ("Changes", "changes"),
                  ("Last change", "last"))
    CMP_COLUMNS = (("ID", "id"), ("Status", "status"), ("Forwarding", "fwd"), ("Bridge sends", "bdata"),
                   ("NAC has", "ndata"), ("Bridge/NAC frames", "counts"), ("Delivered", "ok"),
                   ("Missed", "missed"), ("Latency ms", "lat"))

    def __init__(self, manager: NACManager) -> None:
        super().__init__()
        self.manager = manager
        self.table = canmon.spy_monitor()
        assert self.table.channels is not None
        self.channels = self.table.channels
        self._stop = threading.Event()
        self._streaming = False
        self._seq = {"can": 0, "ch": 0, "log": 0, "cmp": 0}
        self._filter: set[int] = set()
        self._rows: dict[str, set[str]] = {"can": set(), "ch": set(), "cmp": set()}
        self.link = canmon.LinkCompare(self.table)
        self._bridge: bridge.BridgeMonitor | None = None
        self._bridge_status = ""
        self._status = "Stopped. Press Start (needs SSH)."
        self._rate = 0.0

    def compose(self) -> ComposeResult:
        with Horizontal(id="can-controls"):
            yield Button("Start", id="can-toggle", variant="primary")
            yield Button("Clear", id="can-clear")
            yield Input(placeholder="only IDs / channels (hex)", id="can-filter")
            yield Checkbox("Only new values", value=True, id="can-novel")
            yield Checkbox("VUC log", id="can-vuclog")
            yield Checkbox("Bridge", id="can-bridge")
            yield Static(self._status, id="can-status")
        with TabbedContent(id="vuc-views", initial="vuc-can"):
            with TabPane("CAN", id="vuc-can"):
                table = DataTable(id="can-table", cursor_type="row", zebra_stripes=True)
                for label, key in self.CAN_COLUMNS:
                    table.add_column(label, key=key)
                yield table
                yield RichLog(id="can-log", wrap=False, markup=False, max_lines=2000)
            with TabPane("Channels", id="vuc-ch"):
                table = DataTable(id="ch-table", cursor_type="row", zebra_stripes=True)
                for label, key in self.CH_COLUMNS:
                    table.add_column(label, key=key)
                yield table
                yield RichLog(id="ch-log", wrap=False, markup=False, max_lines=2000)
            with TabPane("Bridge ↔ NAC", id="vuc-cmp"):
                table = DataTable(id="cmp-table", cursor_type="row", zebra_stripes=True)
                for label, key in self.CMP_COLUMNS:
                    # fixed widths: these cells start empty, and a column doesn't grow afterwards
                    table.add_column(label, key=key, width=CMP_WIDTHS.get(key))
                yield table
                yield RichLog(id="cmp-log", wrap=False, markup=False, max_lines=2000)
            with TabPane("Keys", id="vuc-keys"):
                yield Static("Press a key as if from the car (injected through /dev/vuc_sim, "
                             "nothing reaches the car). Needs root on the NAC.", classes="keys-hint")
                yield Static("Key panel (FMUX)", classes="keys-title")
                with Horizontal(classes="keys-row"):
                    for key in vuckeys.PANEL_KEYS:
                        yield Button(key.label, id=f"key-{key.code:02x}", tooltip=_key_tip(key))
                yield Static("Steering wheel", classes="keys-title")
                with Horizontal(classes="keys-row"):
                    for key in vuckeys.WHEEL_KEYS:
                        yield Button(key.label, id=f"key-{key.code:02x}", tooltip=_key_tip(key))
                yield Static("", id="keys-status")

    def on_mount(self) -> None:
        self.set_interval(0.25, self._refresh)

    def on_unmount(self) -> None:
        self._stop.set()
        self._stop_bridge()

    # --- controls ----------------------------------------------------------------

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "can-toggle":
            if self._streaming:
                self._stop.set()
            else:
                self._start()
        elif event.button.id and event.button.id.startswith("key-"):
            self._press_key(int(event.button.id[4:], 16))
        elif event.button.id == "can-clear":
            self.table.clear()
            self.link.clear()
            self._rebuild()
            for log in ("#can-log", "#ch-log", "#cmp-log"):
                self.query_one(log, RichLog).clear()

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if event.checkbox.id == "can-bridge":
            if event.value:
                self._start_bridge()
            else:
                self._stop_bridge()

    # --- keys ---------------------------------------------------------------------

    def _press_key(self, code: int) -> None:
        key = vuckeys.ALL_KEYS[code]
        status = self.query_one("#keys-status", Static)
        if not self.manager.connected or self.manager.runner is None:
            status.update("[yellow]Not connected to the NAC (Dashboard)[/]")
            return
        status.update(f"Pressing {escape(key.label)} ({code:02X})...")
        self._send_key(key)

    @work(thread=True, exit_on_error=False, group="keys")
    def _send_key(self, key: vuckeys.Key) -> None:
        try:
            result = self.manager.runner.run(vuckeys.press_command(key.code), timeout=10.0)
            if result.success:
                text = f"[green]Pressed {escape(key.label)}[/] (vuc_key {key.code:02X}, {key.name})"
            else:
                text = f"[red]{escape(key.label)} failed: {escape(result.stdout.strip()[-160:])}[/]"
        except Exception as e:  # noqa: BLE001  shown in the tab
            text = f"[red]{escape(key.label)} failed: {escape(str(e))[:160]}[/]"
        self.app.call_from_thread(self.query_one("#keys-status", Static).update, text)

    # --- the bridge's monitor ------------------------------------------------------

    def _start_bridge(self) -> None:
        if self._bridge is not None:
            return
        host = getattr(getattr(self.manager.config, "bridge", None), "host", "")
        if not host:
            self._bridge_status = "[yellow]no bridge: set " + escape("[bridge]") + " host in config.toml[/]"
            self.query_one("#can-bridge", Checkbox).value = False
            return
        self._bridge = bridge.BridgeMonitor(
            host, lambda f, t: self.link.bridge_frame(f.can_id, f.data, t), self._set_bridge_status)
        self._bridge_status = f"bridge {escape(host)}: connecting"
        self._bridge.start()

    def _stop_bridge(self) -> None:
        mon, self._bridge = self._bridge, None
        if mon is not None:
            # switching the monitor off on the bridge takes an HTTP call: not on the UI thread
            threading.Thread(target=mon.stop, daemon=True).start()

    def _set_bridge_status(self, text: str) -> None:
        self._bridge_status = escape(text)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "can-filter":
            self._filter = parse_filter(event.value)
            self._rebuild()

    def _set_streaming(self, streaming: bool) -> None:
        self._streaming = streaming
        button = self.query_one("#can-toggle", Button)
        button.label = "Stop" if streaming else "Start"
        button.variant = "error" if streaming else "primary"

    def _set_status(self, text: str) -> None:
        self._status = text

    # --- streaming (worker thread) -------------------------------------------------

    def _start(self) -> None:
        runner = self.manager.runner
        target = getattr(runner, "ssh_target", "") if runner else ""
        if not self.manager.connected or not target or getattr(runner, "channel", "") != "ssh":
            self._status = "[yellow]Needs an SSH connection to the NAC (Dashboard)[/]"
            return
        self._stop.clear()
        self._set_streaming(True)
        self._stream(target)

    @work(thread=True, exit_on_error=False, group="can")
    def _stream(self, target: str) -> None:
        try:
            self._ensure_program()
            user_host, _, port = target.rpartition(":")
            host = user_host.split("@", 1)[-1]
            ssh = NacSsh(host, int(port))
            self._set_status(f"Streaming from {escape(host)}...")
            proc = ssh.popen(canmon.STREAM_COMMAND)
            reader = threading.Thread(target=self._read, args=(proc,), daemon=True)
            reader.start()
            while not self._stop.wait(0.2):
                if proc.poll() is not None:
                    err = (proc.stderr.read() if proc.stderr else b"").decode(errors="replace").strip()
                    self._set_status(f"[red]Stream ended{': ' + escape(err[-120:]) if err else ''}[/]")
                    break
            else:
                self._set_status("Stopped.")
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except Exception:  # noqa: BLE001
                    proc.kill()
        except Exception as e:  # noqa: BLE001  shown in the tab, not a crash
            self._set_status(f"[red]{escape(str(e))[:160]}[/]")
        finally:
            self.app.call_from_thread(self._set_streaming, False)

    def _read(self, proc) -> None:
        last, count = time.monotonic(), 0
        assert proc.stdout is not None
        for raw in proc.stdout:
            self.table.feed_line(raw.decode("ascii", "replace"), time.time())
            count += 1
            now = time.monotonic()
            if now - last >= 1.0:
                self._rate, last, count = count / (now - last), now, 0

    def _ensure_program(self) -> None:
        """Copy nac-vucspy to the NAC if it isn't there or is a different build."""
        data = remote_files.read(canmon.BIN)
        runner = self.manager.runner
        want = hashlib.sha256(data).hexdigest()
        have = runner.run(f"sha256sum {shell_quote(canmon.BIN)} 2>/dev/null | cut -c1-64", timeout=10.0).stdout
        if want in have:
            return
        self._set_status("Copying nac-vucspy to the NAC...")
        runner.run("mkdir -p /Data/mnt-wt/custom/bin", timeout=10.0)
        remote_files.copy(runner, canmon.BIN, data, "755", uploader=runner, binary=True)

    # --- display (UI thread) ---------------------------------------------------------

    def _visible(self) -> bool:
        try:
            return self.app.query_one("TabbedContent").active == "vuc"  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            return True

    def _rebuild(self) -> None:
        for name in ("can", "ch", "cmp"):
            self.query_one(f"#{name}-table", DataTable).clear()
            self._rows[name].clear()
        self._refresh(force=True)

    def _refresh(self, force: bool = False) -> None:
        with self.table.lock:
            frames, ids = self.table.frames, len(self.table.ids)
        with self.channels.lock:
            channels = len(self.channels.ids)
        state = (f"{frames} CAN frames, {ids} IDs, {channels} channels, {self._rate:.0f} msg/s"
                 if (frames or channels or self._streaming) else "")
        bridge_state = f"   {self._bridge_status}" if self._bridge_status else ""
        self.query_one("#can-status", Static).update(
            Text.from_markup(self._status + (f"   {state}" if state else "") + bridge_state))
        now = time.time()
        self.link.sweep(now)
        self._write_logs()
        if not force and not self._visible():
            return
        self._fill("can", self.table.snapshot(), now)
        self._fill("ch", self.channels.snapshot(), now)
        self._fill_compare()

    def _fill_compare(self) -> None:
        table = self.query_one("#cmp-table", DataTable)
        rows = self._rows["cmp"]
        added = False
        for r in self.link.rows():
            if self._filter and r.can_id not in self._filter:
                continue
            row = canmon.fmt_id(r.can_id)
            b, n = r.bridge, r.nac
            cells = {
                "id": Text(row, style="bold"),
                "status": Text(r.status, style=STATUS_STYLE.get(r.status, "")),
                "fwd": Text(r.forwarding, style="bold red" if r.forwarding == "not forwarded" else ""),
                "bdata": diff_text(b.data if b else None, n.data if n else None),
                "ndata": diff_text(n.data if n else None, b.data if b else None),
                "counts": f"{b.count if b else 0} / {n.count if n else 0}",
                "ok": str(r.delivered) if r.delivered else "",
                "missed": Text(str(r.missed), style="bold red") if r.missed else "",
                "lat": f"{r.last_latency_ms:.0f}" if r.last_latency_ms is not None else "",
            }
            if row in rows:
                for key, value in cells.items():
                    table.update_cell(row, key, value)
            else:
                table.add_row(*cells.values(), key=row)
                rows.add(row)
                added = True
        if added:
            table.sort("id", key=_plain)

    def _fill(self, view: str, states: list[canmon.IdState], now: float) -> None:
        table = self.query_one(f"#{view}-table", DataTable)
        rows = self._rows[view]
        added = False
        for st in states:
            if self._filter:
                if view == "can" and st.can_id not in self._filter:
                    continue
                if view == "ch" and not channel_matches(st.can_id, self._filter):
                    continue
            new = st.seen_at and now - st.seen_at < NEW_S
            common = {
                "count": str(st.count),
                "period": f"{st.period_ms:.0f}" if st.period_ms else "",
                "changes": str(st.changes) if st.changes else "",
                "last": f"{now - st.last_change:.0f} s ago" if st.last_change else "",
            }
            if view == "can":
                row = canmon.fmt_id(st.can_id)
                cells = {"id": Text(row, style="bold green" if new else "bold"), "count": common["count"],
                         "period": common["period"], "data": data_text(st, now),
                         "changes": common["changes"], "last": common["last"]}
            else:
                row = f"{st.can_id:03X}"
                style = "bold green" if new else ""
                cells = {"dir": Text("from VUC" if st.can_id & canmon.FROM_VUC else "to VUC", style=style),
                         "ch": Text(f"{st.can_id & 0xFF:02X}", style=style or "bold"),
                         "name": canmon.channel_name(st.can_id), "count": common["count"],
                         "period": common["period"], "data": data_text(st, now, MESSAGE_BYTES),
                         "changes": common["changes"], "last": common["last"]}
            if row in rows:
                for key, value in cells.items():
                    table.update_cell(row, key, value)
            else:
                table.add_row(*cells.values(), key=row)
                rows.add(row)
                added = True
        if added:
            if view == "can":
                table.sort("id", key=_plain)
            else:
                table.sort("dir", "ch", key=lambda cells: tuple(_plain(c) for c in cells))

    def _write_logs(self) -> None:
        novel_only = self.query_one("#can-novel", Checkbox).value
        can_log = self.query_one("#can-log", RichLog)
        changes, self._seq["can"] = self.table.changes_since(self._seq["can"])
        for ch in changes:
            if (not self._filter or ch.can_id in self._filter) and (ch.novel or not novel_only):
                can_log.write(change_text(ch))

        ch_log = self.query_one("#ch-log", RichLog)
        changes, self._seq["ch"] = self.channels.changes_since(self._seq["ch"])
        for ch in changes:
            if ch.can_id in SHOWN_ELSEWHERE and not ch.first:
                continue  # every message is new (timestamps, text); they have their own views
            if (not self._filter or channel_matches(ch.can_id, self._filter)) and (ch.novel or not novel_only):
                ch_log.write(change_text(ch, channel_label(ch.can_id)))

        cmp_log = self.query_one("#cmp-log", RichLog)
        deliveries, self._seq["cmp"] = self.link.deliveries_since(self._seq["cmp"])
        for d in deliveries:
            if (not self._filter or d.can_id in self._filter) and (d.novel or not novel_only
                                                                 or d.latency_ms is None):
                cmp_log.write(delivery_text(d))  # missed changes are always logged

        lines, self._seq["log"] = self.table.log_since(self._seq["log"])
        if self.query_one("#can-vuclog", Checkbox).value:
            for line in lines:
                for log in (can_log, ch_log):
                    log.write(Text("VUC  " + line, style="cyan"))
