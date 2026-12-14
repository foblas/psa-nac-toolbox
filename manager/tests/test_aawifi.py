"""Wireless Android Auto (nac/apps/aawifi/src/, docs/research/AA_WIRELESS.md): the settings
file, the commands, start.d/65-aanav.sh loading the wireless hook (run for real
in a local sh with a fake service), 66-aawifi.sh and the helper, and the Tasks."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from nac_manager import aanav as an
from nac_manager import aawifi as aw
from nac_manager import remote_files as rf
from nac_manager import usbupdate as uu

SH = shutil.which("sh")
needs_sh = pytest.mark.skipif(not SH or not shutil.which("sha256sum"), reason="no POSIX tools")


# --- the settings file ---------------------------------------------------------------

def test_repo_default_file_is_the_rendered_defaults():
    assert rf.read(aw.CONF) == aw.render_conf(aw.AawifiSettings())
    s = aw.AawifiSettings()
    assert s.WIRELESS == 0 and s.CLIENT_OFF == 1 and s.SSID == "NAC-AndroidAuto" and s.PORT == 5288


def test_parse_conf():
    custom = aw.AawifiSettings(WIRELESS=1, SSID="Car-AA", CLIENT_OFF=0, IDLE=60, PORT=6000, RESCUE=0, STUCK=120)
    assert aw.parse_conf(aw.render_conf(custom).decode()) == custom
    # comments after values, the last one wins, invalid values keep the default
    assert aw.parse_conf("WIRELESS=0\nWIRELESS=1   # on\nSSID=bad name\nIDLE=x\nPORT=7000\n") == \
        aw.AawifiSettings(WIRELESS=1, PORT=7000)
    assert aw.parse_conf("") == aw.AawifiSettings()


def test_rescue_settings():
    s = aw.AawifiSettings()
    assert s.RESCUE == 1 and s.STUCK == 90
    assert aw.parse_conf("RESCUE=0\nSTUCK=45\n") == aw.AawifiSettings(RESCUE=0, STUCK=45)
    assert aw.AawifiSettings(STUCK=20).errors() == {"STUCK": "30 to 600 seconds"}
    assert aw.AawifiSettings(RESCUE=2).errors() == {"RESCUE": "0 or 1"}


def test_errors():
    assert aw.AawifiSettings().errors() == {}
    errs = aw.AawifiSettings(WIRELESS=2, SSID="a b", IDLE=5, PORT=80).errors()
    assert set(errs) == {"WIRELESS", "SSID", "IDLE", "PORT"}
    assert "SSID" in aw.AawifiSettings(SSID="x" * 33).errors()
    assert "SSID" in aw.AawifiSettings(SSID="a'b").errors()  # never quoted into a shell or sed


# --- status and commands -------------------------------------------------------------------

def test_parse_status():
    st = aw.parse_status("AW_INSTALLED\nAW_SCRIPT\nAW_PATCHED\nAW_DAEMON=9\nAW_HOOKED=42\nAW_SESSION\n"
                         "AW_STATE=on: MIP port served\n")
    assert st.installed and st.script and st.patched and st.session
    assert st.daemon_pid == "9" and st.hooked_pid == "42" and st.state.startswith("on:")
    st = aw.parse_status("AW_STATE=off: WIRELESS=0\n")
    assert not (st.installed or st.patched or st.daemon_pid or st.hooked_pid)
    st = aw.parse_status("AW_WATCH=77\nAW_STATE=off: WIRELESS=0 in x; Wi-Fi client watch 77\n")
    assert st.watch_pid == "77" and not st.daemon_pid


@needs_sh
def test_status_tells_the_daemon_from_the_client_watch(tmp_path):
    """pidof lists both; their command lines (NUL-separated) tell them apart."""
    cmd = aw.status_command()
    part = cmd[cmd.index("for d in $(pidof nac-aawifi)"):cmd.index("done; ") + len("done; ")]
    for pid, args in (("11", ["nac-aawifi", "daemon", "/x/aawifi.conf"]),
                      ("12", ["nac-aawifi", "client-watch", "/x/aawifi.conf"])):
        (tmp_path / pid).mkdir()
        (tmp_path / pid / "cmdline").write_bytes(b"\0".join(a.encode() for a in args) + b"\0")
    script = ("pidof() { echo 11 12; }; " + part.replace("/proc/", tmp_path.as_posix() + "/"))
    r = subprocess.run([SH, "-c", script], capture_output=True, text=True)
    assert r.stdout.split() == ["AW_DAEMON=11", "AW_WATCH=12"], r.stdout + r.stderr


def test_commands():
    apply = aw.apply_command()
    assert apply.index(aw.AANAV_START) < apply.index(aw.START)  # the hook first, then the rest
    assert f"rm -f {aw.FAILED}" in apply and f"rm -f {aw.FAILED}" not in aw.apply_command(retry_failed=False)
    rm = aw.remove_command(keep_settings=True)
    assert "WIRELESS=0\\nRESCUE=0" in rm and aw.LIB in rm and aw.DAEMON in rm and aw.HELPER in rm
    assert aw.KEY not in rm and aw.KEY in aw.remove_command(keep_settings=False)
    assert f"rm -f {aw.AANAV_START}" not in rm  # 65-aanav.sh stays for turn-by-turn


def test_turn_by_turn_removal_keeps_the_shared_script_while_wireless_is_installed():
    rm = an.remove_command(keep_settings=True)
    keep, drop = rm.split("; else ", 1)
    assert an.WIRELESS_LIB == aw.LIB and keep.startswith(f"if [ -f {aw.LIB} ]")
    assert f"sh {an.START}" in keep and an.START not in keep.replace(f"sh {an.START}", "")
    assert an.START in drop and an.DROPIN in drop


def test_files():
    assert rf.is_binary(aw.LIB) and rf.is_binary(aw.DAEMON)
    for f in (aw.START, aw.HELPER, aw.AANAV_START):
        data = rf.read(f)
        assert data.startswith(b"#!/bin/sh\n") and b"\r" not in data, f
    assert set(uu.files_of("aawifi")) == {"bin/libnac-aawifi.so", "bin/nac-aawifi", "bin/aawifi-helper.sh",
                                          "start.d/66-aawifi.sh", "etc/aawifi.conf", "share/aawifi/settings"}
    assert "start.d/65-aanav.sh" in uu.files_of("aanav")  # loads the wireless hook too
    rm = aw.remove_command()
    assert aw.DESCRIPTION in rm and "rmdir /Data/mnt-wt/custom/share/aawifi" in rm


def test_settings_description():
    """share/aawifi/settings, what the NAC settings page shows (NAC_SETTINGS_PLAN.md): the
    WIRELESS switch with the manager's default, applied the way the manager applies it."""
    text = rf.read(aw.DESCRIPTION).decode("ascii")
    assert "\r" not in text
    lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    head = dict(line.split("=", 1) for line in lines if "=" in line)
    assert head == {"title": "Wireless Android Auto", "file": "etc/aawifi.conf",
                    "apply": "restart start.d/65-aanav.sh start.d/66-aawifi.sh"}
    assert aw.CONF.endswith("/" + head["file"])
    # the scripts in the order apply_command runs them
    scripts = [f"{aw.CUSTOM}/{s}" for s in head["apply"].split()[1:]]
    assert scripts == [aw.AANAV_START, aw.START]
    rows = [line.split(None, 4) for line in lines if "=" not in line]
    d = aw.AawifiSettings()
    assert [r[:4] for r in rows] == [["WIRELESS", "bool", "-", str(d.WIRELESS)],
                                     ["CLIENT_OFF", "bool", "-", str(d.CLIENT_OFF)],
                                     ["IDLE", "int", "10..3600", str(d.IDLE)],
                                     ["RESCUE", "bool", "-", str(d.RESCUE)],
                                     ["STUCK", "int", "30..600", str(d.STUCK)]]
    for r in rows:
        assert r[4].startswith('"') and r[4].endswith('"') and len(r[4]) - 2 < 128
    assert "Bluetooth" in rows[0][4]
    # the ranges are the manager's own limits
    for key, lo, hi in (("IDLE", 10, 3600), ("STUCK", 30, 600)):
        for v, ok in ((lo, True), (hi, True), (lo - 1, False), (hi + 1, False)):
            assert (key in aw.AawifiSettings(**{key: v}).errors()) is not ok


def test_patch_constants_agree():
    """66-aawifi.sh's hashes and nac-aawifi patch-spp's bytes describe the same patch."""
    script = rf.read(aw.START).decode()
    c = (Path(__file__).resolve().parents[2] / "nac" / "apps" / "aawifi" / "src" / "aawifi.c").read_text(encoding="utf-8")
    pairs = re.findall(r"([0-9a-f]{64})\)\s*#[^\n]*\n\s*echo ([0-9a-f]{64})", script)
    assert pairs == [
        ("0a18694f26a4e3e40b36da3cb907cbc424de9bfb2f1927b75f9e23199773a8e7",
         "405630aee9d47b8c4ae0294cb63518e7b09d3626d8fd7696aca14798060f7865"),
        ("8003855095e3a8af117b721b7515dfb31b770ec8f5bacc4f36d2dcb4ca17768a",
         "f6a3e739b539f749b99570c94cdc6655f65780f3accbc6ee7041e25334beb662"),
    ]
    assert "patch-spp" in script
    assert "0x4d, 0xe1, 0x7a, 0x00, 0x52, 0xcb, 0x11, 0xe6" in c  # 4de17a00-52cb-11e6-...
    assert "{127044, 0x19efe, 0x1d3a8, 0," in c
    assert "{127140, 0x19f1e, 0x1d3c8, 0xe440," in c


@needs_sh
@pytest.mark.parametrize("path", [aw.START, aw.HELPER, aw.AANAV_START])
def test_scripts_parse(path, tmp_path):
    f = tmp_path / "s.sh"
    f.write_bytes(rf.read(path))
    assert subprocess.run([SH, "-n", f.as_posix()], capture_output=True).returncode == 0


# --- the helper's hotspot start ----------------------------------------------------------------

# wifimgr: the ApEnable numbered $T/ok_at (or none) starts the hotspot; the others fail and log it
FAKE_DBUS = r"""#!/bin/sh
for a in "$@"; do m=$a; done
echo "${m##*.}" >> "$T/calls"
case "$m" in
  *.ApEnable)
    n=$(grep -c ApEnable "$T/calls")
    if [ "$n" = "$(cat "$T/ok_at")" ]; then : > "$T/master"; else
      printf 'x wifimgr[1]: ERR .shim |P2P OUI matched\nx wifimgr[1]: BSS-START FAIL\n' > "$T/journal"; fi ;;
  *.ApDisable) rm -f "$T/master" "$T/journal" ;;
esac
exit 0
"""
HELPER_FAKES = (
    ("dbus-send", FAKE_DBUS),
    ("iwconfig", '#!/bin/sh\n[ -f "$T/master" ] && echo "unifi1 Mode:Master"\nexit 0\n'),
    ("ip", '#!/bin/sh\n[ -f "$T/master" ] && echo "    inet 172.31.254.1/24 scope global unifi1"\nexit 0\n'),
    ("journalctl", '#!/bin/sh\ncat "$T/journal" 2>/dev/null\nexit 0\n'),
    ("mount", "#!/bin/sh\nexit 0\n"),
    ("umount", "#!/bin/sh\nexit 0\n"),
    ("sleep", "#!/bin/sh\nexit 0\n"),
)


def helper_script(tmp: Path, conf: Path) -> str:
    p = lambda x: x.as_posix()  # noqa: E731
    script = (rf.read(aw.HELPER).decode()
              .replace("R=/run/nac-aawifi", f"R={p(tmp / 'run')}")
              .replace("C=/Data/mnt-wt/public/efs/wifi/shim-hostapd.conf", f"C={p(conf)}")
              .replace(f"EVENTS={aw.EVENTS}", f"EVENTS={p(tmp / 'var' / 'events.log')}"))
    assert script.count(p(tmp)) == 3, "the helper's paths changed: update the test"
    # from a file, as on the NAC: a long script through sh -c gets its quotes mangled on Windows
    f = tmp / "helper.sh"
    f.write_text(script, encoding="utf-8", newline="\n")
    return p(f)


def events(tmp: Path) -> list[str]:
    """The event log's lines without their date and uptime"""
    lines = (tmp / "var" / "events.log").read_text().splitlines()
    assert all(len(line.split(" ", 4)) == 5 and line.split(" ")[2] == "up" for line in lines), lines
    return [line.split(" ", 4)[4] for line in lines]


def run_ap_on(tmp: Path, ok_at: str) -> tuple[subprocess.CompletedProcess, list[str]]:
    b = tmp / "bin"
    b.mkdir()
    for name, body in HELPER_FAKES:
        (b / name).write_text(body, newline="\n")
        (b / name).chmod(0o755)
    (tmp / "ok_at").write_text(ok_at + "\n")
    (tmp / "calls").write_text("")
    conf = tmp / "shim-hostapd.conf"
    conf.write_text("ssid=System_Name\nhw_mode=g\nwpa_passphrase=old\n")
    key = tmp / "key"
    key.write_text("0123456789abcdef\n")
    p = lambda x: x.as_posix()  # noqa: E731
    script = helper_script(tmp, conf)
    r = subprocess.run([SH, script, "ap-on", "NAC-AndroidAuto", p(key)], capture_output=True,
                       text=True, env={"PATH": f"{p(b)}:/usr/bin:/bin", "T": p(tmp)})
    return r, (tmp / "calls").read_text().split()


@needs_sh
def test_ap_on_tries_again_at_once(tmp_path):
    """The chip fails some hotspot starts (bench 2026-12-09): the helper switches it off and on
    again itself, without waiting the full 25 s once wifimgr logged the failure."""
    r, calls = run_ap_on(tmp_path, "2")
    assert r.returncode == 0, r.stdout + r.stderr
    assert calls == ["ApEnable", "ApDisable", "ApEnable"]
    assert "try 1: unifi1 got no address" in r.stdout and "inet 172.31.254.1 (try 2, " in r.stdout
    # the event log: each try, and after a failure wifimgr's own lines without its noise
    ev = events(tmp_path)
    assert [e.split(" (")[0] for e in ev] == [
        "ap-on: try 1: unifi1 got no address", "  | x wifimgr[1]: BSS-START FAIL",
        "ap-on: inet 172.31.254.1"]
    # the hotspot's own settings: the SSID and key in the copy, not in wifimgr's file
    assert "ssid=NAC-AndroidAuto" in (tmp_path / "run" / "shim-hostapd.conf").read_text()
    assert "ssid=System_Name" in (tmp_path / "shim-hostapd.conf").read_text()


@needs_sh
def test_ap_on_works_at_once(tmp_path):
    r, calls = run_ap_on(tmp_path, "1")
    assert r.returncode == 0 and calls == ["ApEnable"] and "(try 1, " in r.stdout and not r.stderr
    assert [e.split(" (")[0] for e in events(tmp_path)] == ["ap-on: inet 172.31.254.1"]


@needs_sh
def test_ap_on_gives_up_after_two_tries(tmp_path):
    """Then the daemon calls ap-off, resets the Wi-Fi chip (RESCUE=1) and tries ap-on once more."""
    r, calls = run_ap_on(tmp_path, "none")
    assert r.returncode == 1
    assert calls.count("ApEnable") == 2 and calls.count("ApDisable") == 1
    assert "try 2: unifi1 got no address" in r.stdout
    assert sum(e.startswith("ap-on: try") for e in events(tmp_path)) == 2


def test_daemon_resets_the_wifi_chip_when_the_hotspot_wont_start():
    """After a failed ap-on: with RESCUE=1, at most every 10 minutes, never during a session, any
    Android Auto session, a call or ringing: restart wifi.service and ap-on once more."""
    c = (Path(__file__).resolve().parents[2] / "nac" / "apps" / "aawifi" / "src" / "aawifi.c").read_text(encoding="utf-8")
    assert "if (!ap_on && st.rescue && wifi_reset_allowed(&bus, watch.last_wifi_reset))" in c
    assert '#define WIFI_RESET_EVERY 600' in c and 'system("systemctl restart wifi.service")' in c
    allowed = c[c.index("static int wifi_reset_allowed"):c.index("static void reset_wifi")]
    assert "session_running() || aa_session_any(bus)" in allowed and "|| busy)" in allowed


@needs_sh
def test_ap_lost_leaves_the_nacs_own_hotspot_alone(tmp_path):
    """The hotspot went away without the daemon: only our config out, no ApDisable (a hotspot
    there now would be the NAC's own)."""
    b = tmp_path / "bin"
    b.mkdir()
    for name, body in HELPER_FAKES:
        (b / name).write_text(body, newline="\n")
        (b / name).chmod(0o755)
    (tmp_path / "calls").write_text("")
    (tmp_path / "run").mkdir()
    (tmp_path / "run" / "shim-hostapd.conf").write_text("ssid=NAC-AndroidAuto\n")
    p = lambda x: x.as_posix()  # noqa: E731
    script = helper_script(tmp_path, tmp_path / "shim-hostapd.conf")
    r = subprocess.run([SH, script, "ap-lost", "NAC-AndroidAuto", "key"], capture_output=True,
                       text=True, env={"PATH": f"{p(b)}:/usr/bin:/bin", "T": p(tmp_path)})
    assert r.returncode == 0, r.stdout + r.stderr
    assert (tmp_path / "calls").read_text() == ""  # no wifimgr call at all
    assert not (tmp_path / "run" / "shim-hostapd.conf").exists()
    assert events(tmp_path) == ["ap-lost: the hotspot was gone; our config taken out of wifimgr's way"]


# connman: $T/services lists the services in range (the best first); $T/svc/NAME holds its
# State, $T/svc/NAME.fav marks it saved, $T/svc/NAME.ok makes a Connect bring it online
FAKE_CONNMAN = r"""#!/bin/sh
m=""; path=""; val=""
for a in "$@"; do
  case "$a" in
    net.connman.*.*) m=$a ;;
    variant:*) val=${a##*:} ;;
    --*|string:*) ;;
    *) [ -z "$m" ] && path=$a ;;
  esac
done
if [ "${m##*.}" = SetProperty ]; then
  echo "SetProperty ${path##*/} AutoConnect=$val" >> "$T/calls"
else
  echo "${m##*.} ${path##*/}" >> "$T/calls"
fi
case "$m" in
  *.GetServices) for s in $(cat "$T/services"); do echo "  object path \"/net/connman/service/$s\""; done ;;
  *.GetProperties)
    n=${path##*/}
    echo '  string "State"'; echo "  variant string \"$(cat "$T/svc/$n")\""
    echo '  string "Favorite"'; [ -f "$T/svc/$n.fav" ] && echo '  variant boolean true' || echo '  variant boolean false' ;;
  *.Connect) n=${path##*/}; [ -f "$T/svc/$n.ok" ] && echo online > "$T/svc/$n" || echo failure > "$T/svc/$n" ;;
  *.Disconnect) echo idle > "$T/svc/${path##*/}" ;;
esac
exit 0
"""


def run_client_check(tmp: Path, services: dict[str, tuple[str, bool, bool]],
                     command: str = "client-check") -> tuple[int, list[str]]:
    """services: name -> (State, saved, a Connect works), in connman's order; runs the
    helper's command (client-check by default)"""
    b = tmp / "bin"
    b.mkdir(exist_ok=True)
    for name, body in (("dbus-send", FAKE_CONNMAN), ("sleep", "#!/bin/sh\nexit 0\n")):
        (b / name).write_text(body, newline="\n")
        (b / name).chmod(0o755)
    (tmp / "svc").mkdir(exist_ok=True)
    (tmp / "services").write_text("\n".join(services) + "\n", newline="\n")
    for name, (state, fav, ok) in services.items():
        (tmp / "svc" / name).write_text(state + "\n", newline="\n")
        if fav:
            (tmp / "svc" / f"{name}.fav").write_text("")
        if ok:
            (tmp / "svc" / f"{name}.ok").write_text("")
    (tmp / "calls").write_text("")
    p = lambda x: x.as_posix()  # noqa: E731
    r = subprocess.run([SH, helper_script(tmp, tmp / "shim-hostapd.conf"), command],
                       capture_output=True, text=True, env={"PATH": f"{p(b)}:/usr/bin:/bin", "T": p(tmp)})
    assert not r.stderr, r.stderr
    return r.returncode, [c for c in (tmp / "calls").read_text().splitlines() if not c.startswith("Get")]


@needs_sh
def test_client_check_leaves_a_connected_client_alone(tmp_path):
    rc, connects = run_client_check(tmp_path, {"wifi_home": ("online", True, True),
                                               "wifi_other": ("idle", True, True)})
    assert rc == 0 and connects == [] and not (tmp_path / "var" / "events.log").exists()


@needs_sh
def test_client_check_connects_the_first_saved_network_in_range(tmp_path):
    """The bench's morning: the client off its network for an hour, the network in range."""
    rc, connects = run_client_check(tmp_path, {"wifi_neighbour": ("idle", False, True),
                                               "wifi_home": ("idle", True, True),
                                               "wifi_old": ("idle", True, True)})
    assert rc == 0 and connects == ["Connect wifi_home"]
    assert events(tmp_path) == ["client-check: not on a network; connected wifi_home: online"]


@needs_sh
def test_client_check_reports_a_connect_that_fails(tmp_path):
    rc, connects = run_client_check(tmp_path, {"wifi_home": ("idle", True, False)})
    assert rc == 1 and connects == ["Connect wifi_home"]
    assert events(tmp_path) == ["client-check: not on a network; connected wifi_home: failure"]


@needs_sh
def test_client_check_does_nothing_without_a_saved_network(tmp_path):
    """The usual case in a car: nothing saved in range, nothing to do, nothing logged."""
    rc, connects = run_client_check(tmp_path, {"wifi_neighbour": ("idle", False, True)})
    assert rc == 2 and connects == [] and not (tmp_path / "var" / "events.log").exists()


@needs_sh
def test_client_off_takes_autoconnect_away_until_client_on(tmp_path):
    """A Disconnect alone lasted seconds: connman's AutoConnect brought the client back onto
    the radio the hotspot uses, and every session stalled (2026-12-09)."""
    services = {"wifi_home": ("online", True, True), "wifi_other": ("idle", True, True)}
    rc, calls = run_client_check(tmp_path, services, "client-off")
    assert rc == 0 and calls == ["SetProperty wifi_home AutoConnect=false", "Disconnect wifi_home"]
    keep = tmp_path / "var" / "aawifi-client.off"
    assert keep.read_text().split() == ["/net/connman/service/wifi_home"]
    rc, calls = run_client_check(tmp_path, services, "client-on")
    assert rc == 0 and calls[:2] == ["SetProperty wifi_home AutoConnect=true", "Connect wifi_home"]
    assert not keep.exists() and not (tmp_path / "run" / "client.services").exists()


@needs_sh
def test_client_restore_gives_autoconnect_back_after_a_reboot(tmp_path):
    """/run is gone after a reboot, the record on /Data isn't: AutoConnect back, once."""
    services = {"wifi_home": ("online", True, True)}
    run_client_check(tmp_path, services, "client-off")
    (tmp_path / "run" / "client.services").unlink()  # the reboot
    rc, calls = run_client_check(tmp_path, services, "client-restore")
    assert rc == 0 and calls == ["SetProperty wifi_home AutoConnect=true"]
    assert not (tmp_path / "var" / "aawifi-client.off").exists()
    rc, calls = run_client_check(tmp_path, services, "client-restore")
    assert rc == 0 and calls == []


def test_66_restores_the_client_after_a_reboot():
    s = rf.read(aw.START).decode()
    assert '[ -f "$R/client.services" ] || sh "$BIN/aawifi-helper.sh" client-restore' in s
    assert s.index("client-restore") < s.index('if [ "$WIRELESS" != 1 ]')


def test_daemon_watches_the_client_while_idle():
    c = (Path(__file__).resolve().parents[2] / "nac" / "apps" / "aawifi" / "src" / "aawifi.c").read_text(encoding="utf-8")
    assert "if (st.rescue && !ap_on && !client_off && !session && !last)\n            client_watch_step(" in c
    assert "now - w->started < CLIENT_CHECK_AFTER || now - w->last_check < CLIENT_CHECK_EVERY" in c
    assert 'helper_rc(st, "client-check")' in c
    assert 'reset_wifi("the NAC\'s Wi-Fi client doesn\'t get back on its network")' in c
    # the same check alone, while wireless is off
    assert '!strcmp(argv[1], "client-watch")' in c and "client_watch_step(&st, &bus, &w, time(NULL))" in c
    assert "#define CLIENT_CHECK_EVERY 300" in c and "#define CLIENT_FAILURES 2" in c


def test_66_watches_the_client_while_wireless_is_off():
    s = rf.read(aw.START).decode()
    off = s[s.index('if [ "$WIRELESS" != 1 ]'):s.index("# --- the Bluetooth patch ---")]
    assert 'if [ "$RESCUE" != 0 ] && [ -x "$BIN/nac-aawifi" ]; then\n        start_supervisor client-watch' in off
    assert off.index("stop_daemon") < off.index("start_supervisor client-watch")
    assert "start_supervisor daemon" in s
    assert 'RESCUE=$(setting RESCUE); RESCUE=${RESCUE:-1}' in s


def test_daemon_checks_the_hotspot_itself():
    """The daemon checks unifi1 (Master mode and an address) before a handshake and every
    5 s, instead of trusting its own ap_on (nac/apps/aawifi/src/aawifi.c)."""
    c = (Path(__file__).resolve().parents[2] / "nac" / "apps" / "aawifi" / "src" / "aawifi.c").read_text(encoding="utf-8")
    assert "if (ap_on && !hotspot_up())\n                    hotspot_lost(" in c
    assert 'helper(st, "ap-lost")' in c and "0x8B07 /* SIOCGIWMODE */" in c


@needs_sh
def test_event_log_moves_to_dot_1_at_64_kb(tmp_path):
    conf = tmp_path / "shim-hostapd.conf"
    script = helper_script(tmp_path, conf)
    log = tmp_path / "var" / "events.log"

    def event(text: str) -> None:
        r = subprocess.run([SH, script, "event", text], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr

    event("first")  # makes the folder
    assert events(tmp_path) == ["first"]
    log.write_bytes(b"x" * 65537 + b"\n")
    event("66-aawifi.sh: on: MIP port served")
    assert events(tmp_path) == ["66-aawifi.sh: on: MIP port served"]
    assert (tmp_path / "var" / "events.log.1").stat().st_size == 65538


def test_the_events_go_with_the_app():
    rm = aw.remove_command(keep_settings=True)
    assert aw.EVENTS in rm and aw.EVENTS + ".1" in rm
    assert aw.EVENTS.startswith(aw.CUSTOM + "/var/")


def test_66_copies_the_daemons_decisions_to_the_event_log():
    script = rf.read(aw.START).decode()
    assert "aawifi-helper.sh event \\\"\\$l\\\"" in script
    assert "*' daemon: '*|*' rfcomm: done'*)" in script
    assert 'state() { echo "$*" > "$STATE"; echo "$*"; sh "$BIN/aawifi-helper.sh" event' in script


# --- 65-aanav.sh with the wireless hook -----------------------------------------------------

# Restarting maps every library of the drop-in's LD_PRELOAD into the new pid
FAKE_SYSTEMCTL = r"""#!/bin/sh
echo "systemctl $*" >> "$T/calls"
case "$1" in
  restart)
    p=$(( $(cat "$T/pid") + 1 )); echo $p > "$T/pid"; mkdir -p "$T/proc/$p"; : > "$T/proc/$p/maps"
    if [ -f "$T/dropin/50-aanav.conf" ]; then
      sed -n 's/^Environment=LD_PRELOAD=//p' "$T/dropin/50-aanav.conf" | tr ':' '\n' > "$T/proc/$p/maps"
    fi ;;
  is-active) echo active ;;
esac
exit 0
"""


class Nac:
    def __init__(self, tmp: Path):
        self.t = tmp
        b = tmp / "bin"
        b.mkdir()
        for name, body in (("systemctl", FAKE_SYSTEMCTL), ("pidof", '#!/bin/sh\ncat "$T/pid"\n'),
                           ("sleep", "#!/bin/sh\nexit 0\n")):
            (b / name).write_text(body, newline="\n")
            (b / name).chmod(0o755)
        (tmp / "pid").write_text("100\n")
        (tmp / "proc" / "100").mkdir(parents=True)
        (tmp / "proc" / "100" / "maps").write_text("")
        self.lib = tmp / "libnac-aanav.so"
        self.wlib = tmp / "libnac-aawifi.so"
        self.conf = tmp / "aanav.conf"
        self.wconf = tmp / "aawifi.conf"
        self.state = tmp / "state"
        self.dropin = tmp / "dropin" / "50-aanav.conf"
        p = lambda x: x.as_posix()  # noqa: E731
        self.script = (rf.read(an.START).decode()
                       .replace("L=/Data/mnt-wt/custom/bin/libnac-aanav.so", f"L={p(self.lib)}")
                       .replace("C=/Data/mnt-wt/custom/etc/aanav.conf", f"C={p(self.conf)}")
                       .replace("AW=/Data/mnt-wt/custom/bin/libnac-aawifi.so", f"AW={p(self.wlib)}")
                       .replace("AWC=/Data/mnt-wt/custom/etc/aawifi.conf", f"AWC={p(self.wconf)}")
                       .replace("FAILED=/Data/mnt-wt/custom/etc/aanav.failed", f"FAILED={p(tmp / 'failed')}")
                       .replace("D=/run/systemd/system/oip-pi-androidauto.service.d", f"D={p(tmp / 'dropin')}")
                       .replace("STATE=/tmp/nac-aanav.state", f"STATE={p(self.state)}")
                       .replace("PROC=/proc", f"PROC={p(tmp / 'proc')}"))
        assert self.script.count(p(tmp)) >= 8, "the script's paths changed: update the test"
        self.env = {"PATH": f"{p(b)}:/usr/bin:/bin", "T": p(tmp)}

    def run(self) -> subprocess.CompletedProcess:
        (self.t / "calls").write_text("")
        return subprocess.run([SH, "-c", self.script], capture_output=True, text=True, env=self.env)

    def restarts(self) -> int:
        return sum(1 for c in (self.t / "calls").read_text().splitlines() if c.startswith("systemctl restart"))


@needs_sh
def test_65_loads_the_wireless_hook(tmp_path):
    nac = Nac(tmp_path)
    nac.lib.write_bytes(b"\x7fELF aanav")
    nac.wlib.write_bytes(b"\x7fELF aawifi")
    p = lambda x: x.as_posix()  # noqa: E731

    # wireless off (no file): only turn-by-turn (switched on: off by default), as before
    nac.conf.write_text("ENABLED=1\n")
    r = nac.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "aawifi" not in nac.dropin.read_text() and nac.restarts() == 1

    # WIRELESS=1: both libraries in the one drop-in, AAWIFI_PORT, one restart, hooked
    nac.wconf.write_text("WIRELESS=1   # on\nPORT=6000\n")
    r = nac.run()
    assert r.returncode == 0, r.stdout + r.stderr
    text = nac.dropin.read_text()
    assert f"Environment=LD_PRELOAD={p(nac.lib)}:{p(nac.wlib)}\n" in text
    assert "Environment=NAC_AANAV_IMAGE=1" in text and "Environment=AAWIFI_PORT=6000" in text
    assert nac.restarts() == 1 and nac.state.read_text().startswith("on: hooked")
    nac.run()
    assert nac.restarts() == 0  # nothing changed

    # turn-by-turn off, wireless on: only the wireless hook, none of turn-by-turn's settings
    nac.conf.write_text("ENABLED=0\n")
    nac.run()
    text = nac.dropin.read_text()
    assert f"Environment=LD_PRELOAD={p(nac.wlib)}\n" in text and "NAC_AANAV" not in text
    assert nac.restarts() == 1 and nac.state.read_text().startswith("on:")

    # turn-by-turn removed (its library gone) while wireless stays: the same
    nac.conf.write_text("ENABLED=1\n")
    nac.lib.unlink()
    nac.run()
    assert f"Environment=LD_PRELOAD={p(nac.wlib)}\n" in nac.dropin.read_text()

    # both off: no drop-in, a restart without the hooks
    nac.wconf.write_text("WIRELESS=0\n")
    r = nac.run()
    assert not nac.dropin.exists() and nac.restarts() == 1 and r.returncode == 0


# --- the Tasks -------------------------------------------------------------------------

def test_tasks_are_wired():
    import nac_manager.app  # noqa: F401  registers the actions
    from nac_manager.tasks import coerce_values, get_task

    assert [s.action_id for s in get_task("aawifi_install").steps] == ["aawifi_install"]
    settings = get_task("aawifi_settings")
    assert settings.load_values is not None
    values, errors = coerce_values(settings, {"wireless": True, "ssid": "Car-AA", "client_off": False,
                                              "idle": "60", "port": "5288"})
    assert errors == {}
    plan = settings.plans(values, None)[0][1]  # type: ignore[arg-type]
    for want in ("WIRELESS=1", "SSID=Car-AA", "CLIENT_OFF=0", "IDLE=60"):
        assert any(want in c for c in plan.nac_commands), want
    assert get_task("aawifi_remove").steps[0].action_id == "aawifi_remove"

    from nac_manager.actions.aawifi import _settings_from
    assert "SSID" in _settings_from({"ssid": "no spaces please"}).errors()
    assert "PORT" in _settings_from({"port": "abc"}).errors()


def test_settings_are_read_from_the_nac():
    from nac_manager.actions.aawifi import load_settings_values
    from nac_manager.models import CommandResult

    class Runner:
        def __init__(self, out):
            self.out = out

        def run(self, *a, **k):
            return CommandResult(command="", stdout=self.out, exit_code=0)

    values, note = load_settings_values(Runner("AW_CONF\nWIRELESS=1\nSSID=Car-AA\nCLIENT_OFF=0\n"))
    assert values == {"wireless": True, "ssid": "Car-AA", "client_off": False, "idle": "120", "port": "5288",
                      "rescue": True, "stuck": "90"}
    assert "loaded" in note
    values, note = load_settings_values(Runner("AW_NO_CONF\n"))
    assert values is None and "defaults" in note


def test_parse_events_splits_the_log_from_the_state():
    out = "2026-12-09 12:07:01 up 4148 daemon: the phone opened MIP\r\nline 2\r\nAW_STATE session=0 daemon=2903\r\n"
    assert aw.parse_events(out) == ("2026-12-09 12:07:01 up 4148 daemon: the phone opened MIP\nline 2",
                                    "session=0 daemon=2903")
    assert aw.parse_events("AW_NO_EVENTS\nAW_STATE session= daemon=\n") == ("", "session= daemon=")


@needs_sh
def test_events_command_reads_the_rotated_log_first(tmp_path):
    log = tmp_path / "events.log"
    (tmp_path / "events.log.1").write_text("old 1\nold 2\n", newline="\n")
    log.write_text("new 1\nnew 2\n", newline="\n")
    cmd = aw.events_command(3).replace(aw.EVENTS, log.as_posix())
    r = subprocess.run([SH, "-c", cmd], capture_output=True, text=True)
    events, state = aw.parse_events(r.stdout)
    assert events == "old 2\nnew 1\nnew 2" and state.startswith("session=")
    assert aw.parse_events(subprocess.run([SH, "-c", aw.events_command(3).replace(
        aw.EVENTS, (tmp_path / "none.log").as_posix())], capture_output=True, text=True).stdout)[0] == ""


def test_events_task_is_read_only_and_listed():
    from nac_manager.actions.aawifi import AawifiEvents
    from nac_manager.models import Reversibility
    from nac_manager.tasks import TASKS
    from nac_manager.tui.task_navigation import TEXT as TASK_TEXT
    assert AawifiEvents.reversibility is Reversibility.READ_ONLY
    assert AawifiEvents(None).check(lines=0) == ["lines: 1 to 2000"]
    assert any(t.id == "aawifi_events" for t in TASKS) and "aawifi_events" in TASK_TEXT
