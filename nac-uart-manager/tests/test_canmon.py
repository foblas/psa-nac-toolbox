"""CAN monitor: decoding nac-vucspy lines (copies of the VUC link), the
per-ID table with change tracking, and the CAN tab."""

from __future__ import annotations

from nac_manager import canmon
from tests.conftest import settle

# Real lines from the bench (nac-vucspy on /dev/vuc_spy)
E6 = "     0  30: 01 01 00 00 48 3b 2a 00 aa aa 05 11 02 03 00 2a 3f 55 00 e6 08 00 ff ff ff ff 00 00 00 19"
ACK = "     0  13: 00 01 00 00 48 3b 2a 00 aa aa 25 00 29"
F120 = "    24  26: 01 01 00 00 92 3c 2a 00 aa aa 0b 0d 02 01 01 20 08 bc 00 00 00 00 00 00 00 01"
STATUS = "    10  16: 01 01 00 00 18 3b 2a 00 aa aa 04 03 02 07 69 c9"
LOG = ("   638  89: 01 01 00 00 fa 3e 2a 00 aa aa 14 4c 07 02 00 02 46 00 3c 33 3e 30 30 68 34 36 6d 30 39 73 "
       "34 38 30 7e 4d 31 32 7e 45 52 52 7e 5b 54 4d 50 5d 20 56 65 68 69 63 75 6c 65 20 4e 6f 69 73 65 20 "
       "43 6f 6e 74 65 78 74 20 69 73 20 73 65 74 20 74 6f 20 48 49 47 48 20 0d 0a 59")


def line(time_ms: int, can_id: int, data: bytes, with_ts: bool = True) -> str:
    """A spy line for a CAN frame from the VUC, at NAC time *time_ms*."""
    if with_ts:
        payload = bytes([0x02, 0x03]) + (time_ms & 0xFFFFFFFF).to_bytes(4, "big") + can_id.to_bytes(2, "big") \
            + bytes([len(data)]) + data
    else:
        payload = bytes([0x02, 0x01]) + can_id.to_bytes(2, "big") + bytes([len(data)]) + data
    raw = bytes([1, 1, 0, 0]) + time_ms.to_bytes(4, "little") + b"\xaa\xaa\x05" + bytes([len(payload)]) \
        + payload + b"\x00"
    return f"{0:6d} {len(raw):3d}: " + " ".join(f"{b:02x}" for b in raw)


def test_decoding():
    spy = canmon.parse_spy(canmon.parse_line(E6))
    assert spy is not None and spy.from_vuc and spy.channel == 0x02 and spy.time_ms == 0x002A3B48
    f = canmon.can_frame(spy)
    assert f is not None and f.can_id == 0x0E6 and f.data == bytes.fromhex("00ffffffff000000")

    f = canmon.can_frame(canmon.parse_spy(canmon.parse_line(F120)))  # no timestamp
    assert f is not None and f.can_id == 0x120 and f.data == bytes.fromhex("bc00000000000000")

    ack = canmon.parse_spy(canmon.parse_line(ACK))
    assert ack is not None and not ack.from_vuc and ack.channel is None and canmon.can_frame(ack) is None
    assert canmon.can_frame(canmon.parse_spy(canmon.parse_line(STATUS))) is None  # status, not CAN
    assert canmon.parse_line("# 12000") is None and canmon.parse_line("rubbish") is None
    assert canmon.parse_spy(bytes(5)) is None


def test_table_tracks_changes_and_periods():
    t = canmon.CanTable()
    for line_ in (E6, ACK, F120, STATUS, LOG, "# 1000"):
        t.feed_line(line_, 100.0)
    assert sorted(t.ids) == [0x0E6, 0x120] and t.other == 1
    lines, _ = t.log_since(0)
    assert lines == ["<3>00h46m09s480~M12~ERR~[TMP] Vehicule Noise Context is set to HIGH "]

    t = canmon.CanTable()
    t.feed_line(line(1000, 0x0F6, bytes.fromhex("3eff38310fffff00")), 10.0)
    t.feed_line(line(1100, 0x0F6, bytes.fromhex("3eff38310fffff00")), 10.1)
    t.feed_line(line(1200, 0x0F6, bytes.fromhex("3eff39310fffff00")), 10.2)  # byte 2 changes
    t.feed_line(line(1300, 0x036, bytes.fromhex("0e00"), with_ts=False), 10.3)
    st = {s.can_id: s for s in t.snapshot()}
    f6 = st[0x0F6]
    assert f6.count == 3 and round(f6.period_ms) == 100 and f6.changes == 1
    assert f6.changed_at[2] == 10.2 and f6.changed_at[0] == 0.0 and f6.last_change == 10.2
    changes, seq = t.changes_since(0)
    assert [(c.can_id, c.first) for c in changes] == [(0x0F6, True), (0x0F6, False), (0x036, True)]
    assert changes[1].changed_bytes() == [2]
    assert t.changes_since(seq) == ([], seq)


def test_change_log_is_trimmed_without_losing_track(monkeypatch):
    monkeypatch.setattr(canmon, "MAX_CHANGES", 5)
    t = canmon.CanTable()
    t.feed_line(line(0, 0x100, b"\x00"), 1.0)
    _, seq = t.changes_since(0)
    for i in range(1, 9):
        t.feed_line(line(i * 10, 0x100, bytes([i])), 1.0 + i)
    changes, seq2 = t.changes_since(seq)
    assert seq2 == 9 and [c.new for c in changes] == [bytes([i]) for i in range(4, 9)]  # 5 kept


def test_repeating_values_are_not_novel():
    t = canmon.CanTable()
    for i, b in enumerate((0xFC, 0x7C, 0xBC, 0xFC, 0x7C, 0x3C)):  # cycles, then something new
        t.feed_line(line(i * 1000, 0x120, bytes([b, 0])), float(i))
    changes, _ = t.changes_since(0)
    assert [(c.new[0], c.novel) for c in changes if not c.first] == [
        (0x7C, True), (0xBC, True), (0xFC, False), (0x7C, False), (0x3C, True)]


def test_filter_and_change_text():
    from nac_manager.tui.can import change_text, parse_filter
    assert parse_filter("0F6 120, 1a1 zz") == {0x0F6, 0x120, 0x1A1} and parse_filter("") == set()
    ch = canmon.Change(1.0, 1234, 0x0F6, bytes.fromhex("3eff38"), bytes.fromhex("3eff39"))
    text = change_text(ch)
    assert "0F6" in text.plain and "3E FF 39" in text.plain and "was 3E FF 38" in text.plain
    assert any(span.style == "bold black on yellow" for span in text.spans)


def test_channel_view_tracks_every_channel():
    t = canmon.spy_monitor()
    for line_ in (E6, ACK, F120, STATUS, LOG):
        t.feed_line(line_, 1.0)
    # a key frame from the VUC (channel 05) and a message to it (0x42 = vuc_can, flagged)
    key = "     0  16: 01 01 00 00 00 10 00 00 aa aa 06 04 05 01 0c 10 00"
    to_vuc = "     0  15: 00 01 00 00 10 10 00 00 aa aa 07 03 42 0f 01 00"
    t.feed_line(key, 2.0)
    t.feed_line(to_vuc, 2.0)
    keys = {s.can_id: s for s in t.channels.snapshot()}
    assert set(keys) == {0x102, 0x107, 0x105, 0x042}  # acks have no channel: not listed
    assert keys[0x102].count == 3 and keys[0x105].data == bytes.fromhex("010c10")
    assert canmon.channel_name(0x105) == "vuc_key" and canmon.channel_name(0x042) == "vuc_can"
    assert canmon.channel_name(0x0FF) == "?"
    assert sorted(t.ids) == [0x0E6, 0x120]  # the CAN view is unchanged


async def test_can_tab_shows_the_table(tmp_path):
    from textual.widgets import DataTable, RichLog, Static
    from nac_manager.config import AppConfig
    from nac_manager.tui.app import NACManagerApp

    cfg = AppConfig()
    cfg.journal.path = str(tmp_path / "j.db")
    app = NACManagerApp(cfg)
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.press("f11")
        screen = app.query_one("VucScreen")
        assert screen.is_running  # Textual's own flag: our state must not reuse its name
        await pilot.click("#can-toggle")  # not connected: says so, doesn't start
        await pilot.pause(0.5)
        assert "SSH" in str(app.query_one("#can-status", Static).render())
        assert not screen._streaming

        for i, data in enumerate(("3eff38", "3eff38", "3eff39")):
            screen.table.feed_line(line(1000 + 100 * i, 0x0F6, bytes.fromhex(data)), 50.0 + i)
        screen.table.feed_line(line(1500, 0x0E6, bytes.fromhex("00ff")), 53.0)
        screen._refresh(force=True)
        await pilot.pause()
        table = app.query_one("#can-table", DataTable)
        assert table.row_count == 2
        assert [str(table.get_row_at(i)[0]) for i in range(2)] == ["0E6", "0F6"]  # sorted by ID
        assert str(table.get_row("0F6")[4]) == "1"  # one change
        log = "\n".join(strip.text for strip in app.query_one("#can-log", RichLog).lines)
        assert "NEW 0F6" in log and "3E FF 39" in log

        # the Channels view: one row per channel and direction
        channels = app.query_one("#ch-table", DataTable)
        assert channels.row_count == 1 and str(channels.get_row("102")[2]) == "vuc_can"
        app.query_one("#vuc-views").active = "vuc-ch"  # a hidden RichLog shows its lines once visible
        ch_rich = app.query_one("#ch-log", RichLog)
        await settle(pilot, lambda: bool(ch_rich.lines))  # a layout pass or more
        ch_log = " | ".join(s.text for s in ch_rich.lines)
        assert "NEW from 02 vuc_can" in ch_log

        # the filter keeps only the IDs asked for
        screen._filter = {0x0E6}
        screen._rebuild()
        await pilot.pause()
        assert table.row_count == 1
