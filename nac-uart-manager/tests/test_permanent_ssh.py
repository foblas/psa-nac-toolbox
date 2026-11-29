"""Permanent SSH: the scripts in nac_files/ and the install/remove commands
run for real in a local sh, with the NAC's paths mapped into a temp folder
and fake mount/systemctl/iptables/dropbear standing in for the real ones."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from nac_manager import permanent_ssh as ps
from nac_manager import remote_files as rf
from nac_manager.models import CommandResult

SH = shutil.which("sh")
needs_sh = pytest.mark.skipif(not SH or not shutil.which("sha256sum"), reason="no POSIX tools")

FAKE_DROPBEAR = r"""#!/bin/sh
case "$(basename "$0")" in
  dropbearkey) while [ $# -gt 0 ]; do [ "$1" = -f ] && echo key > "$2"; shift; done ;;
  dropbear)
    pid=; while [ $# -gt 0 ]; do [ "$1" = -P ] && pid=$2; shift; done
    sh -c 'sleep 60; :' dropbear-daemon </dev/null >/dev/null 2>&1 &
    echo $! > "$pid" ;;
  *) echo "Dropbear SSH multi-purpose v2024.86 dropbear dropbearkey scp dbclient" ;;
esac
"""
FAKE_IPTABLES = r"""#!/bin/sh
[ "$1" = -w ] && shift  # wait for the xtables lock: nothing to wait for here
op=$1; chain=$2; shift 2
[ "$op" = -I ] && shift
rule="$chain $*"
touch "$RULES"
case "$op" in
  -C) grep -qxF -- "$rule" "$RULES" ;;
  -I) echo "$rule" >> "$RULES" ;;
  -D) grep -vxF -- "$rule" "$RULES" > "$RULES.n"; mv "$RULES.n" "$RULES" ;;
esac
"""
FAKE_LOG = '#!/bin/sh\necho "$(basename "$0") $*" >> "$CALLS"\n'


def posix(path: Path) -> str:
    if sys.platform == "win32":
        return subprocess.run(["cygpath", "-u", str(path)], capture_output=True, text=True).stdout.strip()
    return path.as_posix()


class FakeNac:
    """A runner (run(command) -> CommandResult) over a local sh."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.root = posix(tmp)
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        for name, body in (("iptables", FAKE_IPTABLES), ("mount", FAKE_LOG), ("systemctl", FAKE_LOG)):
            (bin_dir / name).write_text(body, newline="\n")
        for d in ("data", "etc/wants", "tmp"):
            (tmp / d).mkdir(parents=True)
        self.env = {**os.environ, "PATH": f"{posix(bin_dir)}:{os.environ['PATH']}",
                    "RULES": posix(tmp / "rules.txt"), "CALLS": posix(tmp / "calls.txt"),
                    "MSYS": "winsymlinks:nativestrict"}
        r = self.root
        self._map = {"/Data/mnt-wt": f"{r}/data", "/etc/systemd/system/lazy.target.wants": f"{r}/etc/wants",
                     "/etc/systemd/system": f"{r}/etc", "/tmp/": f"{r}/tmp/"}
        self._re = re.compile("|".join(re.escape(k) for k in self._map))
        # Files are copied with their paths mapped too, so their SHA-256 changes
        self._sha = {}
        for nac_path in (f for f in rf.all_files() if not rf.is_binary(f)):
            data = rf.read(nac_path)
            self._sha[hashlib.sha256(data).hexdigest()] = \
                hashlib.sha256(self.mapped(data.decode()).encode()).hexdigest()

    def mapped(self, text: str) -> str:
        return self._re.sub(lambda m: self._map[m.group(0)], text)

    def path(self, nac_path: str) -> Path:
        return self.tmp / self.mapped(nac_path)[len(self.root) + 1:]

    def sh(self, command: str) -> str:
        mapped = re.sub(r"\b[0-9a-f]{64}\b", lambda m: self._sha.get(m.group(0), m.group(0)), self.mapped(command))
        p = subprocess.run([SH, "-c", mapped], capture_output=True, env=self.env, timeout=60)
        return p.stdout.decode() + p.stderr.decode()

    def run(self, command: str, timeout: float = 10.0) -> CommandResult:
        out = self.sh(command + "; echo __RC=$?")
        body, _, rc = out.rpartition("__RC=")
        return CommandResult(command, int(rc.strip() or 1), body.strip())

    def rules(self) -> list[str]:
        f = self.tmp / "rules.txt"
        return f.read_text().splitlines() if f.exists() else []

    def calls(self) -> list[str]:
        f = self.tmp / "calls.txt"
        return f.read_text().splitlines() if f.exists() else []


@pytest.fixture
def nac(tmp_path):
    return FakeNac(tmp_path)


def install(nac: FakeNac, port: int = 2222, iface: str = "") -> bool:
    """What InstallPermanentSsh.apply does; True if the unit was changed."""
    lay = ps.NAC
    assert nac.run(ps.keep_old_runner_command()).success
    rf.copy(nac, lay.runner, rf.read(lay.runner), "755")
    rf.copy(nac, lay.staged_unit, rf.read(lay.unit))
    out = nac.sh(ps.install_unit_command())
    assert "HOOK_UNIT=" in out and not nac.path(lay.staged_unit).exists()
    rf.copy(nac, lay.dropin, rf.read(lay.dropin), "755")
    rf.copy(nac, lay.conf, ps.ssh_conf(port, iface))
    return "HOOK_UNIT=changed" in out


@needs_sh
def test_install_boot_and_remove(nac):
    lay = ps.NAC
    # SSH set up for this boot only, as before: a real /tmp/ssh folder
    tssh = nac.path(lay.link)
    tssh.mkdir()
    (tssh / "dropbearmulti").write_text(FAKE_DROPBEAR, newline="\n")
    (tssh / "hostkey").write_text("K1")
    (tssh / "session.sh").write_bytes(rf.read("/tmp/ssh/session.sh"))
    # An earlier start.sh (stage 2 of the test) is kept as a start.d script
    nac.path(lay.custom).mkdir(parents=True)
    nac.path(lay.runner).write_text("#!/bin/sh\necho old\n")

    # Enable SSH access with 'Keep after reboot': /tmp/ssh becomes the link
    assert "STORAGE=permanent" in nac.sh(ps.storage_command(True))
    assert tssh.is_symlink() and (nac.path(lay.persist) / "hostkey").read_text() == "K1"
    assert "STORAGE=permanent" in nac.sh(ps.storage_command(True))  # again: no change

    assert install(nac)
    assert nac.path(lay.unit).read_text() == nac.mapped(rf.read(lay.unit).decode())
    assert nac.path(lay.wants).is_symlink()
    assert (nac.path(lay.start_d) / "10-start.sh").read_text() == "#!/bin/sh\necho old\n"
    assert nac.path(lay.runner).read_text() == nac.mapped(rf.read(lay.runner).decode())
    assert nac.calls() == ["mount -o remount,rw /", "mount -o remount,ro /", "systemctl daemon-reload"]
    # Installing again: the root filesystem isn't touched, nothing is replaced
    assert not install(nac) and len(nac.calls()) == 3
    assert not list(nac.path(lay.custom).rglob("*.bak"))

    # Reboot: /tmp is empty, the NAC's own firewall has no SSH rule
    tssh.unlink()
    (nac.tmp / "rules.txt").write_text("")
    nac.sh(f"sh {lay.runner}")
    pid_file = nac.path(lay.persist) / "dropbear.pid"
    deadline = time.monotonic() + 10
    while not pid_file.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    time.sleep(0.3)
    assert tssh.is_symlink() and nac.path("/tmp/scp").is_symlink()
    assert (nac.path(lay.persist) / "dropbear").is_symlink()
    assert nac.rules() == ["INPUT -p tcp --dport 2222 -j ACCEPT", "OUTPUT -p tcp --sport 2222 -j ACCEPT"]
    assert "dropbear started" in nac.path(lay.logs + "/50-ssh.log").read_text()
    assert "old" in nac.path(lay.logs + "/10-start.log").read_text()
    # Running it again (as the install does right away) changes nothing
    assert "already running" in nac.sh(f"sh {lay.dropin}") and len(nac.rules()) == 2

    # Temporary mode refuses while permanent SSH is installed
    assert "STORAGE=installed" in nac.sh(ps.storage_command(False))

    out = "".join(nac.sh(c) for c in ps.remove_ssh_commands())
    assert "STOPPED=" in out and "CLOSED=2222" in out and "REMOVED" in out
    assert nac.rules() == []
    assert not nac.path(lay.persist).exists() and not tssh.exists() and not nac.path(lay.dropin).exists()

    out = nac.sh(ps.remove_hook_command())
    assert ps.root_rc(out) == 0 and "HOOK_SCRIPTS_LEFT" in out  # 10-start.sh is still there
    assert not nac.path(lay.unit).exists() and not os.path.lexists(nac.path(lay.wants))
    assert nac.path(lay.runner).exists()
    (nac.path(lay.start_d) / "10-start.sh").unlink()
    out = nac.sh(ps.remove_hook_command())
    assert "HOOK_SCRIPTS_LEFT" not in out and not nac.path(lay.custom).exists()


@needs_sh
def test_port_and_interface_come_from_ssh_conf(nac):
    lay = ps.NAC
    nac.path(lay.persist).mkdir(parents=True)
    (nac.path(lay.persist) / "dropbearmulti").write_text(FAKE_DROPBEAR, newline="\n")
    (nac.path(lay.persist) / "session.sh").write_bytes(rf.read("/tmp/ssh/session.sh"))
    nac.path(lay.start_d).mkdir(parents=True)
    rf.copy(nac, lay.dropin, rf.read(lay.dropin), "755")
    rf.copy(nac, lay.conf, ps.ssh_conf(2200, "wlan0"))
    nac.sh(f"sh {lay.dropin}")
    assert nac.rules() == ["INPUT -i wlan0 -p tcp --dport 2200 -j ACCEPT",
                           "OUTPUT -o wlan0 -p tcp --sport 2200 -j ACCEPT"]
    out = "".join(nac.sh(c) for c in ps.remove_ssh_commands())
    assert "CLOSED=2200" in out and nac.rules() == []


@needs_sh
def test_copy_keeps_a_changed_file_as_bak_and_rejects_a_bad_transfer(nac):
    target = "/Data/mnt-wt/x.sh"
    nac.path("/Data/mnt-wt").mkdir(parents=True, exist_ok=True)
    nac.path(target).write_text("edited by hand\n")
    res = rf.copy(nac, target, b"new\n", "755")
    assert res.changed and res.backup.endswith("x.sh.bak") and res.route == "shell"
    assert nac.path(target).read_text() == "new\n"
    assert nac.path(target + ".bak").read_text() == "edited by hand\n"
    assert not rf.copy(nac, target, b"new\n").changed

    class Corrupting:  # an upload that arrives damaged is refused, and not installed
        def upload(self, path, data):
            nac.path(path).write_bytes(data + b"junk\n")
            return True

    with pytest.raises(rf.CopyError, match="intact"):
        rf.copy(nac, target, b"other\n", uploader=Corrupting())
    assert nac.path(target).read_text() == "new\n" and not nac.path(target + ".tmp").exists()


def test_repo_files_are_lf_only_and_end_with_newline():
    files = [f for f in rf.all_files() if not rf.is_binary(f)]
    assert {"/Data/mnt-wt/custom/start.sh", "/Data/mnt-wt/custom/start.d/50-ssh.sh",
            "/etc/systemd/system/nac-custom.service", "/tmp/ssh/session.sh"} <= set(files)
    for f in files:
        data = rf.read(f)
        assert b"\r" not in data and data.endswith(b"\n"), f


def test_scripts_agree_with_the_python_side():
    from nac_manager.actions.services import StartDropbear
    dropin = rf.read(ps.NAC.dropin).decode()
    # same dropbear command line as the Start Dropbear action
    assert StartDropbear._start_command(2222).replace("-p 2222 ", "-p $PORT ") in dropin.splitlines()
    # same firewall rules as the removal deletes
    for add in ps.firewall_commands(add=True):
        rule = add.split(" || ")[1].replace("iptables -I ", "").replace(" 1 ", " ", 1)
        assert rule.split(" ", 1)[1] in dropin.replace("\n  ", " ")
    assert ps.RUNNER_MARK in rf.read(ps.NAC.runner).decode()
    unit = rf.read(ps.NAC.unit).decode()
    assert f"ExecStart=/bin/sh {ps.NAC.runner}" in unit and f"!{ps.NAC.disabled}" in unit
    assert "After=unfocussed.target iptables.service" in unit


def test_every_command_fits_the_console_line():
    from nac_manager.transports.serial_uart import SerialTransport
    cmds = [ps.keep_old_runner_command(), ps.install_unit_command(), *ps.remove_ssh_commands(),
            ps.remove_hook_command(), ps.storage_command(True), ps.storage_command(False)]
    for f in (f for f in rf.all_files() if not rf.is_binary(f)):
        cmds += rf.chunk_commands(f + ".tmp", rf.read(f)) + [rf.finish_command(f, rf.read(f), "755")]
    framing = 120  # CommandRunner's start/end markers
    assert max(len(c) for c in cmds) + framing < SerialTransport.max_line


def test_runner_refuses_a_command_too_long_for_the_console():
    from nac_manager.shell.command_runner import CommandRunner
    from nac_manager.transports.serial_uart import MockTransport

    t = MockTransport()
    t.max_line = 200
    t.open()
    with pytest.raises(ValueError, match="too long for the console"):
        CommandRunner(t).run("echo " + "x" * 300)
    assert t.written == []  # nothing reached the shell


def test_root_rw_reports_failure_and_never_exits():
    assert ps.root_rc("x\nROOTFS_RC=0\n") == 0 and ps.root_rc("nothing") is None
    cmd = ps.on_root_rw("false")
    assert "exit" not in cmd and cmd.endswith("echo ROOTFS_RC=$rc")


def test_status_parsing_and_enable_task_blocked_while_installed():
    from nac_manager.tasks import get_task
    st = ps.parse_status("PSSH_DROPIN\nPSSH_HOOK\nPSSH_PORT=2222\nPSSH_IFACE=\n")
    assert st.installed and st.hook and st.port == 2222 and st.describe() == "enabled, port 2222, any address"
    assert "MISSING" in ps.parse_status("PSSH_DROPIN\nPSSH_PORT=2200\nPSSH_IFACE=wlan0\n").describe()
    assert ps.parse_status("PSSH_PORT=\nPSSH_IFACE=\n").describe() == "not installed"
    enable = get_task("enable_ssh")
    assert "Remove permanent SSH" in enable.unavailable({"permanent_ssh": True})
    assert enable.unavailable({"permanent_ssh": False}) == ""
    assert get_task("remove_ssh").unavailable({"permanent_ssh": True}) == ""


@needs_sh
def test_status_command_on_the_fake_nac(nac):
    lay = ps.NAC
    assert not ps.parse_status(nac.sh(ps.status_command())).installed
    nac.path(lay.start_d).mkdir(parents=True)
    nac.path(lay.persist).mkdir(parents=True)
    rf.copy(nac, lay.dropin, rf.read(lay.dropin), "755")
    rf.copy(nac, lay.conf, ps.ssh_conf(2200, "wlan0"))
    st = ps.parse_status(nac.sh(ps.status_command()))
    assert st.installed and not st.hook and st.port == 2200 and st.interface == "wlan0"
