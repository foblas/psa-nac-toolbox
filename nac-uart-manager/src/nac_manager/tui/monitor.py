"""Monitor tab: CPU, memory, temperature, network, Wi-Fi, disks and processes.

Samples the NAC every few seconds while the tab is open (see
nac_manager.monitor). Over the UART the interval is at least
UART_MIN_INTERVAL seconds, since a sample takes about a second there.
"""

from __future__ import annotations

import threading
import time

from rich.markup import escape
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, DataTable, Input, Label, Select, Static, TabbedContent

from nac_manager.app import NACManager
from nac_manager.monitor import (
    SAMPLE_COMMAND,
    Sample,
    Snapshot,
    Wifi,
    compute,
    human_kb,
    human_rate,
    human_uptime,
    parse_sample,
)
from nac_manager.tui.worker_errors import WorkerErrorMixin

UART_MIN_INTERVAL = 5.0
SORTS = [("CPU", "cpu"), ("Memory", "mem"), ("PID", "pid"), ("Name", "name")]
STATES = {"R": "running", "S": "sleeping", "D": "waiting (I/O)", "Z": "zombie", "T": "stopped"}


DISK_LABELS = {
    "/": "root fs",
    "/tmp": "RAM",
    "/Data/mnt-wt": "app data",
    "/mnt/oip_rw_data": "/var,/opt",
    "/mnt/mmc_ovip": "eMMC p2",
    "/mnt/mmc_ovip_rw": "eMMC p3",
    "/media/nav": "maps",
}


def disk_label(mount: str) -> str:
    if mount in DISK_LABELS:
        return DISK_LABELS[mount]
    return "USB" if mount.startswith("/media/") else ""


def bar(percent: float, width: int = 20) -> str:
    filled = max(0, min(width, round(percent / 100 * width)))
    color = "green" if percent < 60 else ("yellow" if percent < 85 else "red")
    return f"[{color}]{'█' * filled}[/][dim]{'░' * (width - filled)}[/]"


def signal_bars(dbm: int) -> str:
    """Four bars, coloured by strength: -60 dBm and up is good, below -75 weak."""
    level = 4 if dbm >= -55 else 3 if dbm >= -65 else 2 if dbm >= -75 else 1 if dbm >= -85 else 0
    color = "green" if dbm >= -60 else ("yellow" if dbm >= -70 else "red")
    return f"[{color}]{'▂▄▆█'[:level]}[/][dim]{'▂▄▆█'[level:]}[/]"


def wifi_line(w: Wifi) -> str:
    parts = [f"{escape(w.iface)} [bold]{escape(w.essid)}[/]"]
    if w.signal_dbm is not None:
        snr = f" (SNR {w.snr_db} dB)" if w.snr_db is not None else ""
        parts.append(f"{signal_bars(w.signal_dbm)} {w.signal_dbm} dBm{snr}")
    if w.quality:
        parts.append(f"quality {w.quality[0]}/{w.quality[1]}")
    if w.bitrate_mbps is not None:
        parts.append(f"{w.bitrate_mbps:g} Mb/s")
    if w.freq_mhz:
        ch = f" ch {w.channel}" if w.channel else ""
        parts.append(f"{w.freq_mhz / 1000:g} GHz{ch}")
    return "   ".join(parts)


class MonitorScreen(WorkerErrorMixin, Vertical):
    DEFAULT_CSS = """
    MonitorScreen { height: 1fr; }
    #mon-controls { height: auto; }
    #mon-interval { width: 10; }
    #mon-sort { width: 18; }
    #mon-filter { width: 24; }
    #mon-status { width: 1fr; padding: 0 1; content-align: left middle; height: 3; }
    #mon-top { height: auto; }
    #mon-summary { width: 1fr; height: auto; padding: 0 1; }
    #mon-disks { width: 82; height: auto; padding: 0 1; }
    #mon-procs { height: 1fr; }
    """

    def __init__(self, manager: NACManager) -> None:
        super().__init__()
        self.manager = manager
        self._sampling = threading.Event()
        self._mon_wake = threading.Event()
        self._mon_prev: Sample | None = None
        self._mon_snap: Snapshot | None = None
        self._mon_started = False

    def compose(self) -> ComposeResult:
        with Horizontal(id="mon-controls"):
            yield Button("Pause", id="mon-toggle", variant="primary")
            yield Label("every")
            yield Input(value="2", id="mon-interval")
            yield Label("s   sort")
            yield Select(SORTS, value="cpu", allow_blank=False, id="mon-sort")
            yield Input(placeholder="filter by name", id="mon-filter")
            yield Static("", id="mon-status")
        with Horizontal(id="mon-top"):
            yield Static("Not connected", id="mon-summary")
            yield Static("", id="mon-disks")
        table = DataTable(id="mon-procs", cursor_type="row", zebra_stripes=True)
        table.add_columns("PID", "Name", "State", "CPU %", "Memory", "Threads")
        yield table

    def on_mount(self) -> None:
        self._sampling.set()
        if not self._mon_started:
            self._mon_started = True
            self._loop()

    def on_unmount(self) -> None:
        self._sampling.clear()
        self._mon_wake.set()

    # --- controls ----------------------------------------------------------------

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id != "mon-toggle":
            return
        if self._sampling.is_set():
            self._sampling.clear()
            event.button.label = "Resume"
            self._set_status("[yellow]Paused[/]")
        else:
            self._sampling.set()
            event.button.label = "Pause"
            self._mon_wake.set()

    def on_select_changed(self, event: Select.Changed) -> None:
        self._show_procs()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "mon-filter":
            self._show_procs()
        elif event.input.id == "mon-interval":
            self._mon_wake.set()

    def _interval(self) -> float:
        try:
            value = max(1.0, float(self.query_one("#mon-interval", Input).value))
        except ValueError:
            value = 2.0
        if self.manager.channel != "ssh":
            value = max(value, UART_MIN_INTERVAL)
        return value

    def _visible(self) -> bool:
        try:
            return self.app.query_one(TabbedContent).active == "monitor"
        except Exception:
            return False

    def _set_status(self, text: str) -> None:
        self.query_one("#mon-status", Static).update(text)

    # --- sampling ----------------------------------------------------------------

    @work(thread=True, exit_on_error=False, group="monitor")
    def _loop(self) -> None:
        while self.is_attached:
            self._mon_wake.clear()
            interval = 2.0
            if self._sampling.is_set() and self._visible() and self.manager.connected and self.manager.runner:
                interval = self._interval()
                start = time.monotonic()
                try:
                    r = self.manager.runner.run(SAMPLE_COMMAND, timeout=30.0)
                    cur = parse_sample(r.stdout)
                    if not cur.cpu:
                        raise ValueError(r.stdout[-200:] or "no answer")
                    snap = compute(self._mon_prev, cur)
                    self._mon_prev = cur
                    took = time.monotonic() - start
                    self.app.call_from_thread(self._show, snap, took)
                except Exception as e:  # keep sampling; show what went wrong
                    self.app.call_from_thread(self._set_status, f"[red]{escape(str(e))[:120]}[/]")
            elif not self.manager.connected:
                self._mon_prev = None
                self.app.call_from_thread(self._show_disconnected)
            self._mon_wake.wait(interval)

    # --- display -----------------------------------------------------------------

    def _show_disconnected(self) -> None:
        self.query_one("#mon-summary", Static).update("Not connected. Connect on the Dashboard.")
        self.query_one("#mon-disks", Static).update("")
        self._set_status("")

    def _show(self, snap: Snapshot, took: float) -> None:
        self._mon_snap = snap
        s = snap.sample
        lines = [
            f"Uptime {human_uptime(s.uptime)}   load {s.load[0]:.2f} {s.load[1]:.2f} {s.load[2]:.2f}"
            + (f"   CPU temp {s.temp_c:.1f} °C" if s.temp_c is not None else ""),
        ]
        if snap.cpu_percent:
            total = snap.cpu_percent.get("cpu", 0.0)
            lines.append(f"CPU    {bar(total)} {total:5.1f} %")
            cores = sorted(k for k in snap.cpu_percent if k != "cpu")
            lines.append("       " + "   ".join(f"{c[3:]}: {snap.cpu_percent[c]:4.0f}%" for c in cores))
        else:
            lines.append("CPU    [dim](needs two samples)[/]")
        total_kb = s.mem.get("MemTotal", 0)
        if total_kb:
            used = snap.mem_used_kb
            lines.append(f"Memory {bar(100 * used / total_kb)} {human_kb(used)} of {human_kb(total_kb)}")
        if s.mem.get("SwapTotal"):
            lines.append(f"Swap   {bar(100 * snap.swap_used_kb / s.mem['SwapTotal'])} "
                         f"{human_kb(snap.swap_used_kb)} of {human_kb(s.mem['SwapTotal'])}")
        nets = [f"{i}: ↓{human_rate(rx)} ↑{human_rate(tx)}" for i, (rx, tx) in sorted(snap.net_rates.items())
                if i != "lo" and (rx or tx)]
        lines.append("Net    " + ("   ".join(nets) if nets else "[dim]idle[/]"))
        lines.append("Wi-Fi  " + ("\n       ".join(wifi_line(w) for w in s.wifi) if s.wifi
                                  else "[dim]not connected[/]"))
        counts: dict[str, int] = {}
        for p in s.procs.values():
            counts[p.state] = counts.get(p.state, 0) + 1
        lines.append(f"Procs  {len(s.procs)}: " + ", ".join(
            f"{n} {STATES.get(st, st)}" for st, n in sorted(counts.items(), key=lambda x: -x[1])))
        self.query_one("#mon-summary", Static).update("\n".join(lines))

        disk_lines = ["[bold]Filesystems[/]"]
        for d in s.disks:
            disk_lines.append(f"{escape(d.mount[:18]):18} {disk_label(d.mount):9} {bar(d.percent, 12)} "
                              f"{d.percent:3.0f}%  {human_kb(d.free_kb)} free of {human_kb(d.total_kb)}")
        if not any(d.mount == "/media/nav" for d in s.disks):
            disk_lines.append("[dim]/media/nav         maps      not mounted now (mounts when used)[/]")
        self.query_one("#mon-disks", Static).update("\n".join(disk_lines))
        via = "SSH" if self.manager.channel == "ssh" else "UART"
        self._set_status(f"[dim]sampled over {via} in {took:.1f}s[/]")
        self._show_procs()

    def _show_procs(self) -> None:
        snap = self._mon_snap
        table = self.query_one("#mon-procs", DataTable)
        if snap is None:
            table.clear()
            return
        key = self.query_one("#mon-sort", Select).value
        text = self.query_one("#mon-filter", Input).value.strip().lower()
        procs = [p for p in snap.sample.procs.values() if text in p.name.lower()]
        order = {
            "cpu": lambda p: (-p.cpu, -p.rss_kb),
            "mem": lambda p: (-p.rss_kb, -p.cpu),
            "pid": lambda p: p.pid,
            "name": lambda p: (p.name.lower(), p.pid),
        }[str(key)]
        procs.sort(key=order)
        selected = None
        if table.row_count and table.cursor_row is not None:
            try:
                selected = table.get_row_at(table.cursor_row)[0]
            except Exception:
                selected = None
        table.clear()
        for p in procs:
            state = Text(p.state, style="yellow") if p.state == "D" else p.state
            table.add_row(str(p.pid), p.name, state, f"{p.cpu:5.1f}", human_kb(p.rss_kb) if p.rss_kb else "-",
                          str(p.threads), key=str(p.pid))
        if selected is not None:
            try:
                table.move_cursor(row=table.get_row_index(str(selected)))
            except Exception:
                pass
