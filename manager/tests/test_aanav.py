"""Android Auto turn-by-turn (libnac-aanav.so): the settings file, the boot script
start.d/65-aanav.sh run for real in a local sh (with fake systemctl, pidof,
sleep and /proc), and the Tasks."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

from nac_manager import aanav as an
from nac_manager import remote_files as rf
from nac_manager import usbupdate as uu

SH = shutil.which("sh")
needs_sh = pytest.mark.skipif(not SH or not shutil.which("sha256sum"), reason="no POSIX tools")


def test_repo_default_file_is_the_rendered_defaults():
    assert rf.read(an.CONF) == an.render_conf(an.AanavSettings())


def test_settings_description_matches_the_manager():
    text = rf.read(an.DESCRIPTION).decode("ascii")
    assert "\r" not in text
    lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    headers = dict(line.split("=", 1) for line in lines if "=" in line)
    custom = "/Data/mnt-wt/custom/"
    assert headers == {"title": "Android Auto turns", "file": an.CONF.removeprefix(custom),
                       "apply": "restart " + an.START.removeprefix(custom)}
    defaults = an.AanavSettings()
    switches = [line.split(maxsplit=4) for line in lines if "=" not in line]
    assert [row[:4] for row in switches] == [[key, "bool", "-", str(getattr(defaults, key))]
                                            for key in an.SWITCHES] + \
        [["CLUSTER_OFFSET", "int", f"0..{an.OFFSET_MAX}", str(defaults.CLUSTER_OFFSET)]]
    assert an.DESCRIPTION.removeprefix(custom) in uu.files_of("aanav")


def test_parse_conf():
    assert an.parse_conf(an.render_conf(an.AanavSettings(ENABLED=0, START=1)).decode()) == \
        an.AanavSettings(ENABLED=0, START=1)
    # the last one wins, junk is ignored, missing keys keep their defaults
    assert an.parse_conf("ENABLED=0\nENABLED=1  # x\nSTART=yes\nfoo\n") == an.AanavSettings(ENABLED=1, START=0)
    assert an.parse_conf("") == an.AanavSettings()
    assert an.parse_conf("CLUSTER=1\n").CLUSTER == 1 and an.AanavSettings().CLUSTER == 0  # off by default
    assert an.AanavSettings(ENABLED=2).errors() == {"ENABLED": "0 or 1"}


def test_cluster_offset():
    # the same range as cluster.h's CLUSTER_OFFSET_MAX; missing or invalid: 0, the last valid one wins
    header = (Path(__file__).resolve().parents[2] / "nac" / "apps" / "appserver" / "src" / "cluster.h").read_text(encoding="utf-8")
    assert f"#define CLUSTER_OFFSET_MAX {an.OFFSET_MAX}" in header
    assert an.AanavSettings().CLUSTER_OFFSET == 0 and an.parse_conf("CLUSTER=1\n").CLUSTER_OFFSET == 0
    assert an.parse_conf("CLUSTER_OFFSET=15   # 44.07\nCLUSTER_OFFSET=x\nCLUSTER_OFFSET=-1\n"
                         f"CLUSTER_OFFSET={an.OFFSET_MAX + 1}\n").CLUSTER_OFFSET == 15
    s = an.AanavSettings(CLUSTER=1, CLUSTER_OFFSET=15)
    assert "CLUSTER_OFFSET=15" in an.render_conf(s).decode() and an.parse_conf(an.render_conf(s).decode()) == s
    assert an.AanavSettings(CLUSTER_OFFSET=-1).errors() == {"CLUSTER_OFFSET": f"0 to {an.OFFSET_MAX}"}
    # the shipped default file says the same as the defaults
    assert an.parse_conf(rf.read(an.CONF).decode()) == an.AanavSettings()


def test_street_map():
    # the defaults, on: as cluster.h's CLUSTER_DEFAULT_MAP
    s = an.AanavSettings()
    assert s.STREET_MAP == 1 and s.MAP == (("ő", "ö"), ("Ő", "Ö"), ("ű", "ü"), ("Ű", "Ü"))
    header = (Path(__file__).resolve().parents[2] / "nac" / "apps" / "appserver" / "src" / "cluster.h").read_text(encoding="utf-8")
    assert 'CLUSTER_DEFAULT_MAP {{"ő", "ö"}, {"Ő", "Ö"}, {"ű", "ü"}, {"Ű", "Ü"}}' in header
    # round trip, comments after values, invalid lines skipped
    custom = an.AanavSettings(STREET_MAP=0, MAP=(("ß", "ss"), ("č", "c")))
    assert an.parse_conf(an.render_conf(custom).decode()) == custom
    assert an.parse_conf("MAP=ő>ö   # hu\nMAP=bad\nMAP=>x\n").MAP == (("ő", "ö"),)
    # no MAP line: the defaults; an empty table is written as MAP= and read back empty
    assert an.parse_conf("CLUSTER=1\n").MAP == an.DEFAULT_MAP
    empty = an.AanavSettings(MAP=())
    assert "\nMAP=" in an.render_conf(empty).decode() and an.parse_conf(an.render_conf(empty).decode()).MAP == ()
    # the form's text
    assert an.map_from_text("ő>ö  ű>ü") == (("ő", "ö"), ("ű", "ü")) and an.map_to_text(an.DEFAULT_MAP) == "ő>ö Ő>Ö ű>ü Ű>Ü"
    with pytest.raises(ValueError):
        an.map_from_text("ő=ö")
    assert "MAP" in an.AanavSettings(MAP=(("", "x"),)).errors()
    assert "MAP" in an.AanavSettings(MAP=(("a#", "x"),)).errors()
    assert "MAP" in an.AanavSettings(MAP=(("x" * 16, "y"),)).errors()


def test_parse_status():
    st = an.parse_status("AN_INSTALLED\nAN_SCRIPT\nAN_DROPIN\nAN_SERVICE=42\nAN_HOOKED=42\nAN_STATE=on: hooked into pid 42\n")
    assert st.installed and st.script and st.dropin and st.hooked_pid == "42" and st.state.startswith("on:")
    st = an.parse_status("AN_SERVICE=7\nAN_STATE=\n")
    assert not st.installed and not st.hooked_pid and st.service_pid == "7"


FAKE_SYSTEMCTL = r"""#!/bin/sh
echo "systemctl $*" >> "$T/calls"
case "$1" in
  restart)
    p=$(( $(cat "$T/pid") + 1 )); echo $p > "$T/pid"; mkdir -p "$T/proc/$p"
    if [ -f "$T/dropin/50-aanav.conf" ]; then
      # every library of the drop-in's LD_PRELOAD is mapped
      sed -n 's/^Environment=LD_PRELOAD=//p' "$T/dropin/50-aanav.conf" | tr ':' '\n' |
        sed 's|^|76f00000-76f10000 r-xp |' > "$T/proc/$p/maps"
      [ -f "$T/crash" ] && touch "$T/crashing"
    else
      : > "$T/proc/$p/maps"; rm -f "$T/crashing"
    fi ;;
  is-active) [ -f "$T/crashing" ] && { echo failed; exit 3; }; echo active ;;
esac
exit 0
"""

# A crashing service comes back with a new pid every time it is looked at
FAKE_PIDOF = r"""#!/bin/sh
p=$(cat "$T/pid")
if [ -f "$T/crashing" ]; then
  p=$((p + 1)); echo $p > "$T/pid"; mkdir -p "$T/proc/$p"; echo libnac-aanav > "$T/proc/$p/maps"
fi
echo $p
"""


class Nac:
    """The boot script with its paths in a temp folder, and a fake service."""

    def __init__(self, tmp: Path):
        self.t = tmp
        b = tmp / "bin"
        b.mkdir()
        for name, body in (("systemctl", FAKE_SYSTEMCTL), ("pidof", FAKE_PIDOF), ("sleep", "#!/bin/sh\nexit 0\n")):
            (b / name).write_text(body, newline="\n")
            (b / name).chmod(0o755)
        (tmp / "pid").write_text("100\n")
        (tmp / "proc" / "100").mkdir(parents=True)
        (tmp / "proc" / "100" / "maps").write_text("")
        self.lib = tmp / "libnac-aanav.so"
        self.conf = tmp / "aanav.conf"
        self.failed = tmp / "aanav.failed"
        self.state = tmp / "state"
        self.dropin = tmp / "dropin" / "50-aanav.conf"
        p = lambda x: x.as_posix()  # noqa: E731
        self.script = (rf.read(an.START).decode()
                       .replace("L=/Data/mnt-wt/custom/bin/libnac-aanav.so", f"L={p(self.lib)}")
                       .replace("C=/Data/mnt-wt/custom/etc/aanav.conf", f"C={p(self.conf)}")
                       .replace("FAILED=/Data/mnt-wt/custom/etc/aanav.failed", f"FAILED={p(self.failed)}")
                       .replace("D=/run/systemd/system/oip-pi-androidauto.service.d", f"D={p(tmp / 'dropin')}")
                       .replace("STATE=/tmp/nac-aanav.state", f"STATE={p(self.state)}")
                       .replace("PROC=/proc", f"PROC={p(tmp / 'proc')}")
                       .replace("AF=/Data/mnt-wt/custom/bin/libnac-aafs.so", f"AF={p(tmp / 'libnac-aafs.so')}")
                       .replace("AAFS_DROPIN=/run/systemd/system/ovip-sys-connsrv-androidauto.service.d/50-aafs.conf",
                                f"AAFS_DROPIN={p(tmp / 'aafs-dropin.conf')}"))
        assert self.script.count(p(tmp)) >= 6, "the script's paths changed: update the test"
        self.env = {"PATH": f"{p(b)}:/usr/bin:/bin", "T": p(tmp)}

    def run(self, **env: str) -> subprocess.CompletedProcess:
        (self.t / "calls").write_text("")
        return subprocess.run([SH, "-c", self.script], capture_output=True, text=True, env={**self.env, **env})

    def calls(self) -> list[str]:
        return (self.t / "calls").read_text().splitlines()

    def restarts(self) -> int:
        return sum(1 for c in self.calls() if c.startswith("systemctl restart"))


@needs_sh
def test_boot_script(tmp_path):
    nac = Nac(tmp_path)
    nac.lib.write_bytes(b"\x7fELF build 1")

    # no settings file: off by default, nothing written or restarted
    r = nac.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert not nac.dropin.exists() and nac.restarts() == 0 and nac.state.read_text().startswith("off:")

    # ENABLED=1: the drop-in written, one restart, hooked
    nac.conf.write_text("ENABLED=1\n")
    r = nac.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert nac.dropin.read_text() == (f"[Service]\nEnvironment=LD_PRELOAD={nac.lib.as_posix()}\n"
                                      "Environment=NAC_AANAV_IMAGE=1\n")  # TURN_IMAGE=1 by default
    assert nac.restarts() == 1 and "systemctl daemon-reload" in nac.calls()
    assert nac.state.read_text().startswith("on: hooked into pid 101")

    # again: nothing to do, no restart
    r = nac.run()
    assert r.returncode == 0 and nac.restarts() == 0 and nac.state.read_text().startswith("on:")

    # START=1: the drop-in changes, one restart
    nac.conf.write_text("ENABLED=1\nSTART=1\n")
    nac.run()
    assert "Environment=NAC_AANAV_START=1" in nac.dropin.read_text() and nac.restarts() == 1

    # TURN_IMAGE=0: the hook leaves the navigation configuration alone; one restart each way
    nac.conf.write_text("ENABLED=1\nSTART=1\nTURN_IMAGE=0  # no pictures\n")
    nac.run()
    assert "NAC_AANAV_IMAGE" not in nac.dropin.read_text() and nac.restarts() == 1
    nac.conf.write_text("ENABLED=1\nSTART=1\n")
    nac.run()
    assert "Environment=NAC_AANAV_IMAGE=1" in nac.dropin.read_text() and nac.restarts() == 1

    # LANES=1 (the experiment): passed to the hook, one restart each way
    nac.conf.write_text("ENABLED=1\nSTART=1\nLANES=1\n")
    nac.run()
    assert "Environment=NAC_AANAV_LANES=1" in nac.dropin.read_text() and nac.restarts() == 1
    nac.conf.write_text("ENABLED=1\nSTART=1\n")
    nac.run()
    assert "NAC_AANAV_LANES" not in nac.dropin.read_text() and nac.restarts() == 1

    # LOG=1 is read from the file by the hook itself: nothing is restarted
    nac.conf.write_text("ENABLED=1\nSTART=1\nLOG=1\n")
    before = nac.dropin.read_text()
    nac.run()
    assert nac.dropin.read_text() == before and nac.restarts() == 0

    # ENABLED=0: drop-in removed, one restart, not hooked; again: nothing
    nac.conf.write_text("ENABLED=0   # off\n")
    r = nac.run()
    assert not nac.dropin.exists() and nac.restarts() == 1 and r.returncode == 0
    assert nac.state.read_text().startswith("off: ENABLED=0")
    nac.run()
    assert nac.restarts() == 0

    # a broken settings file: the defaults (off)
    nac.conf.write_text("garbage\nENABLED=maybe\n")
    nac.run()
    assert not nac.dropin.exists() and nac.state.read_text().startswith("off:")

    # the library missing: off, the drop-in taken out
    nac.conf.write_text("ENABLED=1\n")
    nac.run()
    assert nac.dropin.exists() and nac.state.read_text().startswith("on:")
    nac.lib.unlink()
    nac.run()
    assert not nac.dropin.exists() and nac.state.read_text().startswith("off:") and "missing" in nac.state.read_text()


@needs_sh
def test_boot_script_adds_the_full_screen_crop(tmp_path):
    """While 64-aafs.sh's drop-in for AndroidAutoApp exists, libnac-aafs.so joins the
    service's LD_PRELOAD (also with the turn-by-turn hook off); 64 runs this script
    holding the lock, and with NAC_AA_RESTART=1 it restarts the service even unchanged."""
    nac = Nac(tmp_path)
    nac.lib.write_bytes(b"\x7fELF build 1")
    aafs = tmp_path / "libnac-aafs.so"
    aafs.write_bytes(b"\x7fELF aafs")
    (tmp_path / "aafs-dropin.conf").write_text("[Service]\n")
    nac.conf.write_text("ENABLED=1\n")

    nac.run()
    assert f"LD_PRELOAD={nac.lib.as_posix()}:{aafs.as_posix()}\n" in nac.dropin.read_text()
    assert nac.restarts() == 1 and nac.state.read_text().startswith("on: hooked")

    r = nac.run(NAC_AA_LOCKED="1", NAC_AA_RESTART="1")
    assert r.returncode == 0 and nac.restarts() == 1  # unchanged, restarted anyway

    nac.conf.write_text("ENABLED=0\n")  # only the full screen's library
    nac.run()
    assert f"LD_PRELOAD={aafs.as_posix()}\n" in nac.dropin.read_text() and nac.restarts() == 1

    (tmp_path / "aafs-dropin.conf").unlink()  # full screen off: nothing of ours left
    nac.run(NAC_AA_LOCKED="1", NAC_AA_RESTART="1")
    assert not nac.dropin.exists() and nac.restarts() == 1 and nac.state.read_text().startswith("off:")


@needs_sh
def test_boot_script_takes_the_hook_out_when_the_service_fails(tmp_path):
    nac = Nac(tmp_path)
    nac.lib.write_bytes(b"\x7fELF bad build")
    (tmp_path / "crash").write_text("")
    nac.conf.write_text("ENABLED=1\n")

    r = nac.run()
    assert r.returncode == 1
    assert not nac.dropin.exists() and nac.restarts() == 2  # in with the hook, out again
    assert nac.state.read_text().startswith("off: the Android Auto service didn't stay up")
    sha = hashlib.sha256(nac.lib.read_bytes()).hexdigest()
    assert nac.failed.read_text().strip() == sha

    # the next boot: this build isn't tried again
    r = nac.run()
    assert r.returncode == 0 and nac.restarts() == 0 and not nac.dropin.exists()
    assert "didn't stay up with this build" in nac.state.read_text()

    # a new build is tried; and with the marker gone (the manager's apply) the old one too
    (tmp_path / "crash").unlink()
    nac.lib.write_bytes(b"\x7fELF good build")
    nac.run()
    assert nac.dropin.exists() and nac.state.read_text().startswith("on:")


def test_commands():
    assert an.START in an.apply_command()
    assert f"rm -f {an.FAILED}" in an.apply_command(retry_failed=True)
    assert f"rm -f {an.FAILED}" not in an.apply_command(retry_failed=False)
    rm = an.remove_command(keep_settings=True)
    assert an.DROPIN in rm and an.LIB in rm and an.MON in rm and an.CONF not in rm
    assert an.DESCRIPTION in rm and "rmdir /Data/mnt-wt/custom/share/aanav" in rm
    assert an.CONF in an.remove_command(keep_settings=False)
    assert "systemctl restart" in rm and "libnac-aanav" in rm  # restarts only a hooked service


def test_files_are_binary_or_text_as_they_should_be():
    assert rf.is_binary(an.LIB) and rf.is_binary(an.MON)
    assert not rf.is_binary(an.START) and not rf.is_binary(an.CONF)
    assert rf.read(an.START).startswith(b"#!/bin/sh\n") and b"\r" not in rf.read(an.START)


def test_tasks_are_wired():
    import nac_manager.app  # noqa: F401  registers the actions
    from nac_manager.tasks import coerce_values, get_task

    install = get_task("aanav_install")
    assert install.category == "Custom" and [s.action_id for s in install.steps] == ["aanav_install"]
    settings = get_task("aanav_settings")
    assert settings.load_values is not None
    values, errors = coerce_values(settings, {"enabled": False, "start": True, "cluster": True})
    assert errors == {}
    plan = settings.plans(values, None)[0][1]  # type: ignore[arg-type]
    assert any("ENABLED=0" in c for c in plan.nac_commands) and any("START=1" in c for c in plan.nac_commands)
    assert any("CLUSTER=1" in c for c in plan.nac_commands)
    assert get_task("aanav_remove").steps[0].action_id == "aanav_remove"


def test_settings_are_read_from_the_nac():
    from nac_manager.actions.aanav import load_settings_values
    from nac_manager.models import CommandResult

    class Runner:
        def __init__(self, out):
            self.out = out

        def run(self, *a, **k):
            return CommandResult(command="", stdout=self.out, exit_code=0)

    values, note = load_settings_values(Runner("AN_CONF\nENABLED=0\nSTART=1\nCLUSTER=1\nCLUSTER_OFFSET=15\n"
                                               "STREET_MAP=0\nMAP=ő>ö\n"))
    assert values == {"enabled": False, "start": True, "turn_image": True, "cluster": True, "cluster_offset": 15,
                      "street_map": False, "lanes": False, "lane_text": False, "quiet_nav": True, "lane_test": False, "log": False, "map": "ő>ö"}
    assert "loaded" in note
    values, note = load_settings_values(Runner("AN_NO_CONF\n"))
    assert values is None and "defaults" in note
