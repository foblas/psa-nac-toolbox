"""Permanent SSH: the generated NAC scripts run for real in a local sh, with
the NAC's paths mapped into a temp folder and fake mount/systemctl/iptables/
dropbear standing in for the real ones."""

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

SH = shutil.which("sh")
pytestmark = pytest.mark.skipif(not SH or not shutil.which("sha256sum"), reason="no POSIX tools")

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

    def path(self, nac_path: str) -> Path:
        return self.tmp / self._re.sub(lambda m: self._map[m.group(0)], nac_path)[len(self.root) + 1:]

    def mapped(self, text: str) -> str:
        return self._re.sub(lambda m: self._map[m.group(0)], text)

    def sh(self, command: str) -> str:
        mapped = self.mapped(command)
        # the unit is compared by hash: of its text with the paths mapped here
        unit = self.mapped("\n".join(ps.unit_lines()) + "\n").encode()
        mapped = mapped.replace(ps.unit_sha256(), hashlib.sha256(unit).hexdigest())
        p = subprocess.run([SH, "-c", mapped], capture_output=True, env=self.env, timeout=60)
        return p.stdout.decode() + p.stderr.decode()

    def rules(self) -> list[str]:
        f = self.tmp / "rules.txt"
        return f.read_text().splitlines() if f.exists() else []

    def calls(self) -> list[str]:
        f = self.tmp / "calls.txt"
        return f.read_text().splitlines() if f.exists() else []


@pytest.fixture
def nac(tmp_path):
    return FakeNac(tmp_path)


def test_install_boot_and_remove(nac):
    lay = ps.NAC
    # SSH set up for this boot only, as before: a real /tmp/ssh folder
    tssh = nac.path(lay.link)
    tssh.mkdir()
    (tssh / "dropbearmulti").write_text(FAKE_DROPBEAR, newline="\n")
    (tssh / "hostkey").write_text("K1")
    # An earlier start.sh (stage 2 of the test) is kept as a start.d script
    nac.path(lay.custom).mkdir(parents=True)
    nac.path(lay.runner).write_text("#!/bin/sh\necho old\n")

    # Enable SSH access with 'Keep after reboot': /tmp/ssh becomes the link
    assert "STORAGE=permanent" in nac.sh(ps.storage_command(True))
    assert tssh.is_symlink() and (nac.path(lay.persist) / "hostkey").read_text() == "K1"
    assert "STORAGE=permanent" in nac.sh(ps.storage_command(True))  # again: no change

    outs = [nac.sh(c) for c in ps.hook_commands()]
    assert "HOOK_UNIT=changed" in outs[-1] and ps.root_rc(outs[-1]) == 0
    assert nac.path(lay.unit).read_text() == nac.mapped("\n".join(ps.unit_lines()) + "\n")
    assert nac.path(lay.wants).is_symlink()
    assert (nac.path(lay.start_d) / "10-start.sh").read_text() == "#!/bin/sh\necho old\n"
    assert ps.RUNNER_MARK in nac.path(lay.runner).read_text()
    assert nac.calls() == ["mount -o remount,rw /", "mount -o remount,ro /", "systemctl daemon-reload"]
    # Second install: the root filesystem isn't touched again
    outs = [nac.sh(c) for c in ps.hook_commands()]
    assert "HOOK_UNIT=same" in outs[-1] and len(nac.calls()) == 3

    assert all(nac.sh(c) == "" for c in ps.write_file_commands(lay.dropin, ps.dropin_lines(2222), "755"))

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
    assert (nac.path(lay.persist) / "session.sh").exists()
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


def test_interface_limited_rules(nac):
    out = nac.sh("PORT=2200; IFACE=wlan0; " + "; ".join(ps.firewall_commands(add=True)))
    assert out == ""
    assert nac.rules() == ["INPUT -i wlan0 -p tcp --dport 2200 -j ACCEPT",
                           "OUTPUT -o wlan0 -p tcp --sport 2200 -j ACCEPT"]
    nac.sh("PORT=2200; IFACE=wlan0; " + "; ".join(ps.firewall_commands(add=False)))
    assert nac.rules() == []


def test_root_rw_reports_failure_and_never_exits():
    assert ps.root_rc("x\nROOTFS_RC=0\n") == 0 and ps.root_rc("nothing") is None
    cmd = ps.on_root_rw("false")
    assert "exit" not in cmd and cmd.endswith("echo ROOTFS_RC=$rc")


def test_every_command_fits_the_console_line():
    from nac_manager.transports.serial_uart import SerialTransport
    cmds = [*ps.hook_commands(), *ps.write_file_commands(ps.NAC.dropin, ps.dropin_lines(2222, "unifi0"), "755"),
            *ps.remove_ssh_commands(), ps.remove_hook_command(), ps.storage_command(True),
            ps.storage_command(False)]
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
