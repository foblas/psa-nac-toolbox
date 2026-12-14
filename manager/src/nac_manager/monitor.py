"""System monitor: one shell command samples the NAC, Python does the maths.

Each sample reads /proc/stat (CPU per core), /proc/meminfo, the CPU
temperature, /proc/net/dev, df, the Wi-Fi link (iwconfig), and one line per process (pid, state,
CPU ticks, threads, RSS pages, name). Rates (CPU %, process CPU %,
network bytes/s) come from the difference between two samples.

A sample is ~10 KB: fine over SSH, about a second over the 115200-baud UART.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

CLK_TCK = 100  # jiffies per second (the NAC has no getconf; 100 on ARM Linux)
PAGE_KB = 4

# Process lines: "pid state ticks threads rss_pages name". The name is
# between the first "(" and the last ")" of /proc/<pid>/stat (it can contain
# spaces and parentheses); spaces in it become "_".
_PROCS = (
    "cat /proc/[0-9]*/stat 2>/dev/null | awk '{ o = index($0, \"(\"); c = 0; "
    "n = split($0, ch, \"\"); for (i = n; i > 0; i--) if (ch[i] == \")\") { c = i; break }; "
    "comm = substr($0, o + 1, c - o - 1); gsub(/ /, \"_\", comm); "
    "split(substr($0, c + 2), f, \" \"); print $1, f[1], f[12] + f[13], f[18], f[22], comm }'"
)

SAMPLE_COMMAND = "; ".join([
    "echo @@stat", "grep ^cpu /proc/stat",
    "echo @@mem", "cat /proc/meminfo",
    "echo @@misc", "cat /proc/uptime /proc/loadavg",
    "cat /sys/class/thermal/thermal_zone0/temp 2>/dev/null || echo -",
    "echo @@net", "tail -n +3 /proc/net/dev",
    # Every filesystem mounted right now from a real device (flash, eMMC, USB),
    # each device once, plus /tmp. Only mounted paths are looked at, so the
    # automounts (/media/nav: the maps on eMMC p4) aren't mounted by this.
    "echo @@df",
    "df -k / /tmp $(awk '$1 ~ /^(\\/dev\\/|ubi)/ && !seen[$1]++ { print $2 }' /proc/mounts) 2>/dev/null",
    # Wi-Fi link: ESSID, frequency, bit rate, signal and noise per interface
    # The NAC has wireless-tools' iwconfig but no iw, and no wpa_cli socket.
    "echo @@wifi", "iwconfig 2>/dev/null",
    "echo @@procs", _PROCS,
    "echo @@end",
])


@dataclass
class Proc:
    pid: int
    state: str
    ticks: int
    threads: int
    rss_kb: int
    name: str
    cpu: float = 0.0  # % of one core since the previous sample


@dataclass
class Disk:
    mount: str
    total_kb: int
    used_kb: int
    free_kb: int

    @property
    def percent(self) -> float:
        return 100.0 * self.used_kb / self.total_kb if self.total_kb else 0.0


@dataclass
class Wifi:
    iface: str
    essid: str = ""
    ap: str = ""
    freq_mhz: int = 0
    bitrate_mbps: float | None = None
    quality: tuple[int, int] | None = None  # e.g. (16, 40)
    signal_dbm: int | None = None
    noise_dbm: int | None = None

    @property
    def channel(self) -> int | None:
        f = self.freq_mhz
        if f == 2484:
            return 14
        if 2412 <= f < 2484:
            return (f - 2407) // 5
        if 5000 <= f < 5900:
            return (f - 5000) // 5
        return None

    @property
    def snr_db(self) -> int | None:
        if self.signal_dbm is None or self.noise_dbm is None:
            return None
        return self.signal_dbm - self.noise_dbm


@dataclass
class Sample:
    when: float
    cpu: dict[str, list[int]] = field(default_factory=dict)  # "cpu", "cpu0".. -> jiffies
    mem: dict[str, int] = field(default_factory=dict)  # kB
    uptime: float = 0.0
    load: tuple[float, float, float] = (0.0, 0.0, 0.0)
    temp_c: float | None = None
    net: dict[str, tuple[int, int]] = field(default_factory=dict)  # iface -> (rx, tx) bytes
    disks: list[Disk] = field(default_factory=list)
    wifi: list[Wifi] = field(default_factory=list)  # associated interfaces only
    procs: dict[int, Proc] = field(default_factory=dict)


def _sections(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        if line.startswith("@@"):
            current = line[2:].strip()
            out[current] = []
        elif current is not None and line.strip():
            out[current].append(line.rstrip())
    return out


_IW_FIELDS = {
    "essid": re.compile(r'ESSID:"([^"]*)"'),
    "ap": re.compile(r"Access Point:\s*([0-9A-Fa-f:]{17})"),
    "freq": re.compile(r"Frequency[:=]\s*([\d.]+)\s*GHz"),
    "rate": re.compile(r"Bit Rate[:=]\s*([\d.]+)\s*Mb/s"),
    "quality": re.compile(r"Link Quality[:=]\s*(\d+)/(\d+)"),
    "signal": re.compile(r"Signal level[:=]\s*(-?\d+)\s*dBm"),
    "noise": re.compile(r"Noise level[:=]\s*(-?\d+)\s*dBm"),
}


def parse_iwconfig(lines: list[str]) -> list[Wifi]:
    """Interfaces that are associated with an access point, from iwconfig.

    An interface block starts on an unindented line. One that isn't
    associated (no Access Point, empty ESSID) is left out: on the NAC
    unifi1 repeats unifi0's signal numbers without being connected.
    """
    blocks: list[tuple[str, str]] = []
    for line in lines:
        if line and not line[0].isspace():
            name, _, rest = line.partition(" ")
            blocks.append((name, rest))
        elif blocks:
            blocks[-1] = (blocks[-1][0], blocks[-1][1] + " " + line.strip())
    out: list[Wifi] = []
    for name, text in blocks:
        if "no wireless extensions" in text:
            continue
        m = {k: r.search(text) for k, r in _IW_FIELDS.items()}
        if not m["ap"] or not (m["essid"] and m["essid"].group(1)):
            continue
        w = Wifi(name, essid=m["essid"].group(1), ap=m["ap"].group(1).upper())
        if m["freq"]:
            w.freq_mhz = round(float(m["freq"].group(1)) * 1000)
        if m["rate"]:
            w.bitrate_mbps = float(m["rate"].group(1))
        if m["quality"]:
            w.quality = (int(m["quality"].group(1)), int(m["quality"].group(2)))
        if m["signal"]:
            w.signal_dbm = int(m["signal"].group(1))
        if m["noise"]:
            w.noise_dbm = int(m["noise"].group(1))
        out.append(w)
    return out


def parse_sample(text: str, when: float | None = None) -> Sample:
    sec = _sections(text)
    s = Sample(when=time.monotonic() if when is None else when)
    for line in sec.get("stat", []):
        parts = line.split()
        if parts and parts[0].startswith("cpu"):
            s.cpu[parts[0]] = [int(x) for x in parts[1:] if x.isdigit()]
    for line in sec.get("mem", []):
        name, _, rest = line.partition(":")
        value = rest.split()
        if value and value[0].isdigit():
            s.mem[name.strip()] = int(value[0])
    misc = sec.get("misc", [])
    if misc:
        try:
            s.uptime = float(misc[0].split()[0])
            la = misc[1].split()
            s.load = (float(la[0]), float(la[1]), float(la[2]))
        except (IndexError, ValueError):
            pass
        if len(misc) > 2 and misc[2].strip().lstrip("-").isdigit():
            raw = int(misc[2])
            s.temp_c = raw / 1000 if raw > 1000 else float(raw)
    for line in sec.get("net", []):
        name, _, rest = line.partition(":")
        f = rest.split()
        if len(f) >= 9 and f[0].isdigit():
            s.net[name.strip()] = (int(f[0]), int(f[8]))
    df = sec.get("df", [])
    joined: list[str] = []
    for line in df[1:]:  # BusyBox df wraps long device names onto two lines
        if joined and len(joined[-1].split()) == 1:
            joined[-1] += " " + line.strip()
        else:
            joined.append(line)
    seen = set()
    for line in joined:
        f = line.split()
        if len(f) >= 6 and f[1].isdigit() and f[5] not in seen:
            seen.add(f[5])
            s.disks.append(Disk(f[5], int(f[1]), int(f[2]), int(f[3])))
    s.wifi = parse_iwconfig(sec.get("wifi", []))
    for line in sec.get("procs", []):
        f = line.split(None, 5)
        if len(f) == 6 and f[0].isdigit():
            try:
                s.procs[int(f[0])] = Proc(int(f[0]), f[1], int(f[2]), int(f[3]), int(f[4]) * PAGE_KB, f[5])
            except ValueError:
                continue
    return s


@dataclass
class Snapshot:
    """What the Monitor tab shows: a sample plus rates against the previous one."""
    sample: Sample
    cpu_percent: dict[str, float] = field(default_factory=dict)  # "cpu" (all), "cpu0"..
    net_rates: dict[str, tuple[float, float]] = field(default_factory=dict)  # bytes/s
    interval: float = 0.0

    @property
    def mem_used_kb(self) -> int:
        m = self.sample.mem
        avail = m.get("MemAvailable", m.get("MemFree", 0) + m.get("Buffers", 0) + m.get("Cached", 0))
        return max(0, m.get("MemTotal", 0) - avail)

    @property
    def swap_used_kb(self) -> int:
        m = self.sample.mem
        return max(0, m.get("SwapTotal", 0) - m.get("SwapFree", 0))


def _busy_total(j: list[int]) -> tuple[int, int]:
    total = sum(j[:8])  # user nice system idle iowait irq softirq steal
    idle = j[3] + (j[4] if len(j) > 4 else 0)
    return total - idle, total


def compute(prev: Sample | None, cur: Sample) -> Snapshot:
    snap = Snapshot(cur)
    if prev is None:
        return snap
    dt = cur.when - prev.when
    snap.interval = dt
    for name, j in cur.cpu.items():
        if name in prev.cpu:
            b1, t1 = _busy_total(prev.cpu[name])
            b2, t2 = _busy_total(j)
            if t2 > t1:
                snap.cpu_percent[name] = 100.0 * (b2 - b1) / (t2 - t1)
    # Process CPU: ticks over the elapsed jiffies of one core (100% = one core)
    if "cpu" in prev.cpu and "cpu" in cur.cpu:
        cores = max(1, len([k for k in cur.cpu if k != "cpu"]))
        elapsed = (sum(cur.cpu["cpu"][:8]) - sum(prev.cpu["cpu"][:8])) / cores
    else:
        elapsed = dt * CLK_TCK
    for pid, p in cur.procs.items():
        before = prev.procs.get(pid)
        if before and before.name == p.name and elapsed > 0:
            p.cpu = max(0.0, 100.0 * (p.ticks - before.ticks) / elapsed)
    if dt > 0:
        for iface, (rx, tx) in cur.net.items():
            if iface in prev.net:
                prx, ptx = prev.net[iface]
                snap.net_rates[iface] = (max(0, rx - prx) / dt, max(0, tx - ptx) / dt)
    return snap


def human_kb(kb: float) -> str:
    for unit in ("KB", "MB", "GB"):
        if kb < 1024 or unit == "GB":
            return f"{kb:.0f} {unit}" if unit == "KB" else f"{kb:.1f} {unit}"
        kb /= 1024
    return f"{kb:.1f} GB"


def human_rate(bps: float) -> str:
    if bps < 1024:
        return f"{bps:.0f} B/s"
    if bps < 1024 * 1024:
        return f"{bps / 1024:.1f} KB/s"
    return f"{bps / 1024 / 1024:.2f} MB/s"


def human_uptime(seconds: float) -> str:
    s = int(seconds)
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    return (f"{d}d " if d else "") + f"{h:02d}:{m:02d}:{s:02d}"
