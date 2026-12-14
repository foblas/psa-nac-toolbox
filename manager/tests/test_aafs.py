"""Android Auto full screen (nac/apps/aafs/src/, docs/research/AA_FULLSCREEN.md): the settings
file, the commands, start.d/64-aafs.sh (run for real in a local sh with fake
services), the library's patch words and the Tasks."""

from __future__ import annotations

import hashlib
import re
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from nac_manager import aafs as af
from nac_manager import remote_files as rf
from nac_manager import usbupdate as uu

SH = shutil.which("sh")
needs_sh = pytest.mark.skipif(not SH or not shutil.which("sha256sum"), reason="no POSIX tools")
NAC_SRC = Path(__file__).resolve().parents[2] / "nac"


# --- the settings file -----------------------------------------------------------------

def test_repo_default_file_is_the_rendered_defaults():
    assert rf.read(af.CONF) == af.render_conf(af.AafsSettings())
    assert af.AafsSettings().FULLSCREEN == 0


def test_parse_conf_and_errors():
    assert af.parse_conf(af.render_conf(af.AafsSettings(FULLSCREEN=1)).decode()) == af.AafsSettings(FULLSCREEN=1)
    assert af.parse_conf("FULLSCREEN=1\nFULLSCREEN=0  # off\n").FULLSCREEN == 0
    assert af.parse_conf("FULLSCREEN=yes\n") == af.AafsSettings()
    assert af.AafsSettings(FULLSCREEN=2).errors() == {"FULLSCREEN": "0 or 1"}
    assert af.AafsSettings().HIDE_COLUMNS == 1
    assert af.parse_conf("FULLSCREEN=1\nHIDE_COLUMNS=0\n") == af.AafsSettings(FULLSCREEN=1, HIDE_COLUMNS=0)


# --- status and commands -------------------------------------------------------------------

def test_parse_status():
    st = af.parse_status("AF_INSTALLED\nAF_SCRIPT\nAF_DROPIN\nAF_MOUNTED\nAF_PATCHED=77\nAF_STATE=on: x\n")
    assert st.installed and st.script and st.dropin and st.mounted and st.patched_pid == "77"
    assert st.anything_on and st.state == "on: x"
    st = af.parse_status("AF_INSTALLED\nAF_SCRIPT\nAF_STATE=off: FULLSCREEN=0\n")
    assert not st.anything_on
    st = af.parse_status("AF_COLUMNS\n")
    assert st.columns and st.anything_on


def test_commands():
    apply = af.apply_command()
    assert f"rm -f {af.FAILED}" in apply and af.START in apply
    assert f"rm -f {af.FAILED}" not in af.apply_command(retry_failed=False)
    rm = af.remove_command(keep_settings=True)
    assert "FULLSCREEN=0" in rm and af.LIB in rm and af.DESCRIPTION in rm
    assert rm.index("sh " + af.START) < rm.index("rm -f " + af.LIB)  # switched off before deleting
    assert f"{af.CONF}.keep" in rm and af.CONF in af.remove_command(keep_settings=False).split("rm -f ", 2)[-1]


def test_files():
    assert rf.is_binary(af.LIB)
    data = rf.read(af.START)
    assert data.startswith(b"#!/bin/sh\n") and b"\r" not in data
    assert set(uu.files_of("aafs")) == {"bin/libnac-aafs.so", "start.d/64-aafs.sh", "etc/aafs.conf",
                                        "share/aafs/settings"}


def test_settings_description():
    text = rf.read(af.DESCRIPTION).decode("ascii")
    assert "\r" not in text
    lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    head = dict(line.split("=", 1) for line in lines if "=" in line)
    assert head == {"title": "Android Auto full screen", "file": "etc/aafs.conf",
                    "apply": "restart start.d/64-aafs.sh"}
    assert af.CONF.endswith("/" + head["file"]) and af.START.endswith(head["apply"].split()[1])
    rows = [line.split(None, 4) for line in lines if "=" not in line]
    assert [r[:4] for r in rows] == [["FULLSCREEN", "bool", "-", "0"], ["HIDE_COLUMNS", "bool", "-", "1"]]


def test_patch_words_agree():
    """The library patches the words AA_FULLSCREEN.md describes, and 64-aafs.sh checks
    for the firmware they were read from."""
    tables = _patch_tables()
    area = tables["visible_area"]
    assert [w[1] for w in area if w[0] >= 0xa0] == [0x9a000005, 0xe2437e4b, 0xe3a0ce4b, 0xe1a0300c,
                                                     0xe584c02c, 0xe08220a7, 0xe5842024]
    assert [w[2] for w in area if w[0] >= 0xa0] == [0xe3a03d1e, 0xe3a02000, 0xe584302c, 0xe5842024,
                                                     NOP, NOP, NOP]
    assert (0x84, 0xe3530e4b, 0xe3530e4b) in area  # the 1200 cap, only checked
    # the fallbacks: 720p gets height margin 240 (r3), 480p 160 (r2), at [sp, #0xc]
    fb = {w[0]: w for w in tables["fallbacks"]}
    assert fb[0xec][2] == 0xe58d300c and fb[0x118][2] == 0xe58d200c and fb[0xfc][2] == NOP
    assert fb[0xe8][1:] == (0xe3a030f0, 0xe3a030f0) and fb[0x10c][1:] == (0xe3a020a0, 0xe3a020a0)
    # the 720p crop: source right/bottom 1280/600, target 0,180,1920,900, stored with one stm
    crop = [w[2] for w in tables["crop720"] if w[1] != w[2]]
    assert crop == [0xe3a01c05, 0xe3a02f96, 0xe3a03000, 0xe3a050b4, 0xe3a0bd1e, 0xe3a0cfe1,
                    0xe28defe5, 0xe88e182e]
    # touches: x * k, (y - 180) * k, k = 0xaaab/65536 for a 1280 wide frame, else 0x10000/65536
    touch = [w[2] for w in tables["touch_y"] if w[1] != w[2]]
    assert touch == [0xe5980000, 0xe5981004, 0xe35e0c05, 0x030acaab, 0x13a0c801, 0xe24110b4,
                     0xe0000c90, 0xe0010c91, 0xe1a00840, 0xe1a01841, 0xe589003c, 0xe5891040, NOP]
    assert (1919 * 0xaaab) >> 16 == 1279 and ((899 - 180) * 0xaaab) >> 16 == 479
    c = (NAC_SRC / "apps" / "aafs" / "src" / "aafs.c").read_text(encoding="utf-8")
    assert "_ZN20AAutoHMIUIFwkAdaptor14getVisibleAreaEv" in c
    assert "CAAPVideoScreenSize39getListOfAllPossibleVideoConfigurationsEv" in c
    assert "HMI_SHA=b7d3a29c64d4fb2ab88f6a12c273b569d6dbbd72233124801c684c9622a8a270" in rf.read(af.START).decode()


NOP = 0xe1a00000
FIRMWARE = NAC_SRC.parent / "42.01.72.32_NAC-r0_extracted"


def _patch_tables() -> dict[str, list[tuple[int, int, int]]]:
    """aafs.c's tables of {offset, stock word, patched word}, by name."""
    c = (NAC_SRC / "apps" / "aafs" / "src" / "aafs.c").read_text(encoding="utf-8")
    out = {}
    for name, body in re.findall(r"static const struct word (\w+)\[\] = \{(.*?)\n\};", c, re.S):
        out[name] = [(int(a, 16), int(b, 16), NOP if d == "NOP" else int(d, 16))
                     for a, b, d in re.findall(r"\{(0x[0-9a-f]+), (0x[0-9a-f]+), (0x[0-9a-f]+|NOP)\}", body)]
    assert set(out) == {"visible_area", "fallbacks", "crop720", "touch_y"}
    return out


def _words_at(lib, vaddr: int, offsets) -> list[int]:
    """Words of a prelinked ARM ELF at vaddr + each offset, through its section headers."""
    d = lib.read_bytes()
    shoff, = struct.unpack_from("<I", d, 0x20)
    shentsize, shnum = struct.unpack_from("<HH", d, 0x2e)
    secs = [struct.unpack_from("<IIIIIIIIII", d, shoff + i * shentsize) for i in range(shnum)]

    def offset(v):
        return next(v - s[3] + s[4] for s in secs if s[3] and s[1] != 8 and s[3] <= v < s[3] + s[5])
    return [struct.unpack_from("<I", d, offset(vaddr + o))[0] for o in offsets]


@pytest.mark.skipif(not FIRMWARE.is_dir(), reason="the extracted 42.01.72.32 firmware isn't here")
def test_stock_words_are_the_firmwares():
    tables = _patch_tables()
    for name, lib, fn in (("visible_area", "usr/lib/ovip/AAuto/libAAutoHMILib.so.1.0.0", 0x2ef49a14),
                          ("fallbacks", "usr/lib/ovip/Android/libAndroidAutoAppLogic.so", 0x2ee57d80),
                          ("crop720", "usr/bin/conn_AndroidAutoProjection.out", 0x762c4),
                          ("touch_y", "usr/bin/conn_AndroidAutoProjection.out", 0x78638)):
        words = tables[name]
        assert _words_at(FIRMWARE / lib, fn,[w[0] for w in words]) == [w[1] for w in words], name


@needs_sh
def test_script_parses(tmp_path):
    f = tmp_path / "s.sh"
    f.write_bytes(rf.read(af.START))
    assert subprocess.run([SH, "-n", f.as_posix()], capture_output=True).returncode == 0


# --- 64-aafs.sh with fake services -------------------------------------------------------

# Restarting AndroidAutoApp gives a new pid; with the drop-in it maps the library and
# reports "patched" (or "mismatch" when $T/broken exists, like a firmware it doesn't fit)
FAKE_SYSTEMCTL = r"""#!/bin/sh
echo "systemctl $*" >> "$T/calls"
case "$1 $2" in
  "restart ovip-sys-connsrv-androidauto.service")
    p=$(( $(cat "$T/pid") + 1 )); echo $p > "$T/pid"; mkdir -p "$T/proc/$p"; : > "$T/proc/$p/maps"
    if [ -f "$T/dropin/50-aafs.conf" ]; then
      echo "2ef00000 r-xp /x/libnac-aafs.so" > "$T/proc/$p/maps"
      if [ -f "$T/broken" ]; then echo "pid=$p mismatch 0x2ef49ab4" >> "$T/log"
      else echo "pid=$p patched 0x2ef49ab4" >> "$T/log"; fi
    fi ;;
esac
case "$1" in is-active) exit 0 ;; esac
exit 0
"""
FAKE_MOUNT = r"""#!/bin/sh
echo "mount $*" >> "$T/calls"
echo "tmpfs $3 tmpfs rw 0 0" >> "$T/proc/mounts"
"""
FAKE_UMOUNT = r"""#!/bin/sh
echo "umount $*" >> "$T/calls"
grep -v " $2 " "$T/proc/mounts" > "$T/m.new"; mv "$T/m.new" "$T/proc/mounts"
"""


class Nac:
    def __init__(self, tmp: Path):
        self.t = tmp
        b = tmp / "bin"
        b.mkdir()
        for name, body in (("systemctl", FAKE_SYSTEMCTL), ("mount", FAKE_MOUNT), ("umount", FAKE_UMOUNT),
                           ("pidof", '#!/bin/sh\ncat "$T/pid"\n'), ("sleep", "#!/bin/sh\nexit 0\n"),
                           ("flock", "#!/bin/sh\nexit 0\n")):
            (b / name).write_text(body, newline="\n")
            (b / name).chmod(0o755)
        (tmp / "pid").write_text("100\n")
        (tmp / "proc" / "100").mkdir(parents=True)
        (tmp / "proc" / "100" / "maps").write_text("")
        (tmp / "proc" / "mounts").write_text("ubi0_51 / ubifs ro 0 0\n")
        self.home = tmp / "home"
        self.home.mkdir()
        (self.home / ".asoundrc").write_text("pcm\n")
        self.lib = tmp / "libnac-aafs.so"
        self.lib.write_bytes(b"\x7fELF aafs")
        self.hmi = tmp / "libAAutoHMILib.so"
        self.hmi.write_bytes(b"\x7fELF hmi 42.01")
        self.conf = tmp / "aafs.conf"
        self.qml = tmp / "qml"
        self.qml.mkdir()
        for name, body in (("LWHDScreenUILogicZ5.qml", "Item {\n    height: 720\n    width: 320\n}\n"),
                           ("RWHDScreenUILogicZ5.qml", "Item {\n    width: 320\n    x: 1600\n}\n")):
            (self.qml / name).write_text(body, newline="\n")
        self.state = tmp / "state"
        self.failed = tmp / "failed"
        self.dropin = tmp / "dropin" / "50-aafs.conf"
        p = lambda x: x.as_posix()  # noqa: E731
        sha = hashlib.sha256(self.hmi.read_bytes()).hexdigest()
        script = rf.read(af.START).decode()
        script = re.sub(r"(?m)^HMI_SHA=[0-9a-f]{64}", f"HMI_SHA={sha}", script)
        for side in ("L", "R"):
            qsha = hashlib.sha256((self.qml / f"{side}WHDScreenUILogicZ5.qml").read_bytes()).hexdigest()
            script = re.sub(rf"(?m)^Q{side}_SHA=[0-9a-f]{{64}}", f"Q{side}_SHA={qsha}", script)
        for old, new in (("C=/Data/mnt-wt/custom/etc/aafs.conf", f"C={p(self.conf)}"),
                         ("L=/Data/mnt-wt/custom/bin/libnac-aafs.so", f"L={p(self.lib)}"),
                         ("FAILED=/Data/mnt-wt/custom/etc/aafs.failed", f"FAILED={p(self.failed)}"),
                         ("HMILIB=/usr/lib/ovip/AAuto/libAAutoHMILib.so.1.0.0", f"HMILIB={p(self.hmi)}"),
                         ("D=/run/systemd/system/ovip-sys-connsrv-androidauto.service.d", f"D={p(tmp / 'dropin')}"),
                         ("R=/run/nac-aafs", f"R={p(tmp / 'run')}"),
                         ("H=/home/root", f"H={p(self.home)}"),
                         ("STATE=/tmp/nac-aafs.state", f"STATE={p(self.state)}"),
                         ("LOG=/tmp/nac-aafs.log", f"LOG={p(tmp / 'log')}"),
                         ("LOCK=/run/nac-aa.lock", f"LOCK={p(tmp / 'lock')}"),
                         ("PROC=/proc", f"PROC={p(tmp / 'proc')}"),
                         ("QD=/media/datastore/ui/HMIApplications/UIFramework/UIFwkApplications/"
                          "HMIInternalApplication/qml/StatusBar", f"QD={p(self.qml)}")):
            assert script.count(old) == 1, f"the script's paths changed: update the test ({old})"
            script = script.replace(old, new)
        self.script = script
        self.env = {"PATH": f"{p(b)}:/usr/bin:/bin", "T": p(tmp)}

    def run(self) -> subprocess.CompletedProcess:
        (self.t / "calls").write_text("")
        # from a file: Windows mangles quotes in a long "sh -c" argument
        f = self.t / "64-aafs.sh"
        f.write_text(self.script, newline="\n")
        return subprocess.run([SH, f.as_posix()], capture_output=True, text=True, env=self.env)

    def calls(self) -> list[str]:
        return (self.t / "calls").read_text().splitlines()

    def restarts(self) -> list[str]:
        return [c.split()[2] for c in self.calls() if c.startswith("systemctl restart")]

    def mounted(self) -> bool:
        return f" {self.home.as_posix()} " in (self.t / "proc" / "mounts").read_text()

    def columns(self) -> int:
        text = (self.t / "proc" / "mounts").read_text()
        return sum(f" {(self.qml / n).as_posix()} " in text
                   for n in ("LWHDScreenUILogicZ5.qml", "RWHDScreenUILogicZ5.qml"))


ALL_THREE = ["ovip-sys-connsrv-androidauto.service", "bluetooth.service", "oip-pi-androidauto.service"]
COLUMNS = "ovip-sys-hmi-uifwkappprocess.service"


@needs_sh
def test_64_off_by_default_touches_nothing(tmp_path):
    nac = Nac(tmp_path)
    r = nac.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert nac.restarts() == [] and not nac.mounted() and not nac.dropin.exists()
    assert nac.state.read_text().startswith("off: FULLSCREEN=0")


@needs_sh
def test_64_on_then_off(tmp_path):
    nac = Nac(tmp_path)
    nac.conf.write_text("FULLSCREEN=1  # on\n")
    r = nac.run()
    assert r.returncode == 0, r.stdout + r.stderr
    # the app first, then Bluetooth (stuck otherwise), then the projection service, then the columns
    assert nac.restarts() == ALL_THREE + [COLUMNS]
    assert nac.columns() == 2
    copy = (tmp_path / "run" / "qml" / "RWHDScreenUILogicZ5.qml").read_text()
    assert copy.index("    width: 320\n") < copy.index('statusBarState === "SMALL"') < copy.index("    x: 1600")
    assert copy.count("aafsHide") == 3
    assert nac.mounted() and nac.dropin.read_text() == f"[Service]\nEnvironment=LD_PRELOAD={nac.lib.as_posix()}\n"
    cfg = (tmp_path / "run" / "home" / "cfg").read_text()
    assert "videoResolution=1080p" in cfg and "screenHeight=1080" in cfg and "heigthMargin=360" in cfg
    assert (tmp_path / "run" / "home" / ".asoundrc").read_text() == "pcm\n"  # the rest of /home/root kept
    assert nac.state.read_text().startswith("on: AndroidAutoApp pid 101 patched")

    nac.run()  # nothing changed: nothing restarted
    assert nac.restarts() == [] and nac.state.read_text().startswith("on:")

    nac.conf.write_text("FULLSCREEN=0\n")
    r = nac.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert nac.restarts() == ALL_THREE + [COLUMNS] and not nac.mounted() and not nac.dropin.exists()
    assert nac.columns() == 0 and not (tmp_path / "run" / "qml").exists()
    assert not (tmp_path / "run" / "home").exists() and nac.state.read_text().startswith("off:")
    nac.run()
    assert nac.restarts() == []


@needs_sh
def test_64_side_columns_follow_their_setting(tmp_path):
    nac = Nac(tmp_path)
    nac.conf.write_text("FULLSCREEN=1\nHIDE_COLUMNS=0\n")
    assert nac.run().returncode == 0
    assert nac.restarts() == ALL_THREE and nac.columns() == 0
    assert "side columns as they came" in nac.state.read_text()

    nac.conf.write_text("FULLSCREEN=1\nHIDE_COLUMNS=1\n")  # only the columns' process restarts
    assert nac.run().returncode == 0
    assert nac.restarts() == [COLUMNS] and nac.columns() == 2
    assert "side columns away" in nac.state.read_text()

    nac.conf.write_text("FULLSCREEN=1\nHIDE_COLUMNS=0\n")
    assert nac.run().returncode == 0
    assert nac.restarts() == [COLUMNS] and nac.columns() == 0

    # QML other than the one this was made for: left alone, the full screen still on
    (nac.qml / "RWHDScreenUILogicZ5.qml").write_text("Item {\n    width: 320\n}\n", newline="\n")
    nac.conf.write_text("FULLSCREEN=1\n")
    assert nac.run().returncode == 0
    assert nac.restarts() == [] and nac.columns() == 0
    assert nac.state.read_text().startswith("on:") and "not the QML this was made for" in nac.state.read_text()


@needs_sh
def test_64_other_firmware_or_missing_library_stays_off(tmp_path):
    nac = Nac(tmp_path)
    nac.conf.write_text("FULLSCREEN=1\n")
    nac.hmi.write_bytes(b"\x7fELF hmi 44.07")
    r = nac.run()
    assert r.returncode == 0 and nac.restarts() == [] and not nac.mounted()
    assert "isn't the one this was made for" in nac.state.read_text()
    nac.hmi.write_bytes(b"\x7fELF hmi 42.01")
    nac.lib.unlink()
    nac.run()
    assert nac.restarts() == [] and "missing" in nac.state.read_text()


@needs_sh
def test_64_undoes_a_build_that_does_not_patch(tmp_path):
    nac = Nac(tmp_path)
    nac.conf.write_text("FULLSCREEN=1\n")
    (tmp_path / "broken").write_text("")
    r = nac.run()
    assert r.returncode == 1
    assert nac.restarts() == ALL_THREE + ALL_THREE  # on, then undone (the columns never touched)
    assert nac.columns() == 0
    assert not nac.mounted() and not nac.dropin.exists()
    assert nac.failed.read_text().strip() == hashlib.sha256(nac.lib.read_bytes()).hexdigest()
    assert "mismatch" in nac.state.read_text()
    nac.run()  # the same build isn't tried again
    assert nac.restarts() == [] and "didn't stay up" in nac.state.read_text()
    nac.failed.unlink()  # the manager's apply forgets it
    (tmp_path / "broken").unlink()
    assert nac.run().returncode == 0 and nac.state.read_text().startswith("on:")


# --- the Tasks -------------------------------------------------------------------------

def test_tasks_are_wired():
    import nac_manager.app  # noqa: F401  registers the actions
    from nac_manager.tasks import coerce_values, get_task
    from nac_manager.tui.task_navigation import APP_GROUPS, TEXT

    assert APP_GROUPS["aafs"] == ("aafs_install", "aafs_settings", "aafs_remove")
    assert all(t in TEXT for t in APP_GROUPS["aafs"])
    assert get_task("aafs_install").steps[0].action_id == "aafs_install"
    settings = get_task("aafs_settings")
    values, errors = coerce_values(settings, {"fullscreen": True})
    assert errors == {}
    plan = settings.plans(values, None)[0][1]  # type: ignore[arg-type]
    assert any("FULLSCREEN=1" in c for c in plan.nac_commands)
    assert get_task("aafs_remove").steps[0].action_id == "aafs_remove"


def test_settings_are_read_from_the_nac():
    from nac_manager.actions.aafs import load_settings_values
    from nac_manager.models import CommandResult

    class Runner:
        def __init__(self, out):
            self.out = out

        def run(self, *a, **k):
            return CommandResult(command="", stdout=self.out, exit_code=0)

    assert load_settings_values(Runner("AF_CONF\nFULLSCREEN=1\n"))[0] == {"fullscreen": True, "hide_columns": True}
    assert load_settings_values(Runner("AF_CONF\nHIDE_COLUMNS=0\n"))[0] == {"fullscreen": False,
                                                                          "hide_columns": False}
    values, note = load_settings_values(Runner("AF_NO_CONF\n"))
    assert values is None and "defaults" in note
