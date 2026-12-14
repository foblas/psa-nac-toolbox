"""Monitor: parsing a real NAC sample, rates between samples, the tab."""

from __future__ import annotations

import copy
import shutil
import subprocess
from pathlib import Path

import pytest

from nac_manager.monitor import (
    SAMPLE_COMMAND,
    compute,
    human_kb,
    human_rate,
    human_uptime,
    parse_iwconfig,
    parse_sample,
)

SAMPLE = (Path(__file__).parent / "data" / "monitor_sample.txt").read_text()


def test_parse_real_nac_sample():
    s = parse_sample(SAMPLE, when=0.0)
    assert set(s.cpu) == {"cpu", "cpu0", "cpu1", "cpu2", "cpu3"}
    assert s.mem["MemTotal"] == 2073236 and "SwapTotal" in s.mem
    assert s.temp_c is not None and 20 < s.temp_c < 100
    assert s.uptime > 0 and len(s.load) == 3
    assert "unifi0" in s.net
    mounts = [d.mount for d in s.disks]
    assert mounts[0] == "/" and "/Data/mnt-wt" in mounts and len(mounts) == len(set(mounts))
    assert len(s.procs) > 200
    names = {p.name for p in s.procs.values()}
    assert {"brsCore", "dlt-daemon", "top"} <= names
    assert all(p.state in "RSDZTtWXxKP" for p in s.procs.values())


def test_rates_between_two_samples():
    a = parse_sample(SAMPLE, when=0.0)
    b = copy.deepcopy(a)
    b.when = 2.0
    # 2 s on 4 cores = 800 jiffies, a quarter of them busy
    b.cpu["cpu"] = [x + d for x, d in zip(a.cpu["cpu"], [150, 0, 50, 600, 0, 0, 0, 0, 0, 0])]
    for i in range(4):
        b.cpu[f"cpu{i}"] = [x + d for x, d in zip(a.cpu[f"cpu{i}"], [40, 0, 10, 150, 0, 0, 0, 0, 0, 0])]
    pid = next(p.pid for p in a.procs.values() if p.name == "brsCore")
    b.procs[pid].ticks += 100  # one core for half of the 2 s
    rx, tx = a.net["unifi0"]
    b.net["unifi0"] = (rx + 2048, tx + 4096)
    snap = compute(a, b)
    assert snap.cpu_percent["cpu"] == pytest.approx(25.0)
    assert snap.cpu_percent["cpu2"] == pytest.approx(25.0)
    assert b.procs[pid].cpu == pytest.approx(50.0)
    assert snap.net_rates["unifi0"] == (1024.0, 2048.0)
    assert compute(None, b).cpu_percent == {}  # first sample: no rates yet
    assert 0 < snap.mem_used_kb < b.mem["MemTotal"]


def test_a_reused_pid_is_not_a_cpu_spike():
    a = parse_sample(SAMPLE, when=0.0)
    b = copy.deepcopy(a)
    b.when = 2.0
    p = next(iter(b.procs.values()))
    p.name, p.ticks = "other", p.ticks + 10_000
    compute(a, b)
    assert p.cpu == 0.0


IWCONFIG = (Path(__file__).parent / "data" / "iwconfig_nac.txt").read_text()


def test_wifi_from_real_iwconfig():
    """unifi0 is connected; unifi1 repeats its numbers but isn't, so it's left out."""
    wifi = parse_iwconfig(IWCONFIG.splitlines())
    assert len(wifi) == 1
    w = wifi[0]
    assert (w.iface, w.essid, w.ap) == ("unifi0", "BlueOysterBar", "EC:75:0C:C9:64:1B")
    assert (w.freq_mhz, w.channel, w.bitrate_mbps) == (2442, 7, 72.0)
    assert (w.signal_dbm, w.noise_dbm, w.snr_db, w.quality) == (-57, -73, 16, (16, 40))
    assert parse_iwconfig(["lo        no wireless extensions."]) == []
    s = parse_sample(SAMPLE.replace("@@procs", "@@wifi\n" + IWCONFIG + "\n@@procs"), when=0.0)
    assert [w.iface for w in s.wifi] == ["unifi0"] and len(s.procs) > 200


def test_formatting():
    assert human_kb(512) == "512 KB" and human_kb(2048) == "2.0 MB" and human_kb(3 * 1024 * 1024) == "3.0 GB"
    assert human_rate(100) == "100 B/s" and human_rate(2048) == "2.0 KB/s"
    assert human_uptime(90061) == "1d 01:01:01"


@pytest.mark.skipif(not shutil.which("sh") or not shutil.which("awk"), reason="no POSIX tools")
def test_process_lines_with_awkward_names():
    """The awk program copes with spaces and parentheses in process names."""
    stat = "42 (my (odd) name) S 1 42 42 0 -1 0 0 0 0 0 7 5 0 0 20 0 3 0 100 1000 25 0 0"
    cmd = SAMPLE_COMMAND.split("echo @@procs; ")[1].split("; echo @@end")[0]
    cmd = cmd.replace("cat /proc/[0-9]*/stat 2>/dev/null", f"echo '{stat}'")
    out = subprocess.run(["sh", "-c", cmd], capture_output=True, text=True).stdout.split()
    assert out == ["42", "S", "12", "3", "25", "my_(odd)_name"]


async def test_monitor_tab_shows_a_snapshot(tmp_path):
    from textual.widgets import DataTable, Input, Static

    from nac_manager.config import AppConfig
    from nac_manager.tui.app import NACManagerApp

    cfg = AppConfig()
    cfg.journal.path = str(tmp_path / "j.db")
    app = NACManagerApp(cfg)
    async with app.run_test(size=(170, 50)) as pilot:
        await pilot.press("f9")
        await pilot.pause()
        screen = app.query_one("MonitorScreen")
        a = parse_sample(SAMPLE, when=0.0)
        b = copy.deepcopy(a)
        b.when = 2.0
        b.cpu["cpu"] = [x + 200 for x in a.cpu["cpu"]]
        b.wifi = parse_iwconfig(IWCONFIG.splitlines())
        screen._show(compute(a, b), 0.5)
        await pilot.pause()
        summary = str(app.query_one("#mon-summary", Static).render())
        assert "Memory" in summary
        assert "BlueOysterBar" in summary and "-57 dBm (SNR 16 dB)" in summary and "ch 7" in summary
        table = app.query_one("#mon-procs", DataTable)
        assert table.row_count == len(b.procs)
        app.query_one("#mon-filter", Input).value = "dlt-daemon"
        await pilot.pause()
        assert table.row_count == 1 and table.get_row_at(0)[1] == "dlt-daemon"
