"""Tests for the USB updater (start.d/40-usbupdate.sh), run under BusyBox.

    python tools/test_usbupdate.py            on the build machine ([build] in config.toml)
    python tools/test_usbupdate.py --nac      on the NAC itself, in /tmp (BusyBox 1.21.1)
    python tools/test_usbupdate.py -k remove  only the cases whose name contains "remove"

Each case gets its own folders standing in for /media, /Data/mnt-wt/custom and
/tmp (the updater takes them from MEDIA, CUSTOM and STATE), builds its packages
there with the machine's own tar and gzip, runs the updater with --once and
prints what it left behind; the checks are made here. The fake services are
copies of busybox named after an applet (bin/sleep), so /proc/<pid>/exe is a
file of the app, as with the real programs. Nothing outside the test folder is
touched: on the NAC only processes whose program is in the test folder are
stopped, and the stand-in sticks are plain folders (their remount just fails).
See USB_UPDATE_PLAN.md.
"""

from __future__ import annotations

import argparse
import io
import subprocess
import sys
import tarfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
UPDATER = ROOT / "nac" / "apps" / "usbupdate" / "start.d" / "40-usbupdate.sh"
sys.path.insert(0, str(ROOT / "manager" / "src"))
sys.path.insert(0, str(ROOT / "nac"))

LIB = r'''
WS=$(pwd)
BB=$(which busybox 2>/dev/null)
[ -n "$BB" ] || BB=/bin/busybox

case_init() {
    C=$WS/run/$1
    rm -rf "$C"
    mkdir -p "$C/media" "$C/custom/start.d" "$C/state" "$C/log" "$C/pkgs"
    export MEDIA=$C/media CUSTOM=$C/custom STATE=$C/state LOGDIR=$C/log SETTLE=0 INTERVAL=1
    export MOUNTINFO=$C/mountinfo SYSBLOCK=$C/sys
    : > "$MOUNTINFO"
    # the browser: a stand-in for dbus-send that notes the calls and answers them
    export DBUS_SEND="sh $WS/dbus.sh" DBUS_NOTE=$C/browser UI_WAIT=1 UPTIME=$C/uptime
    echo "5000.00 1.00" > "$UPTIME"
    cp "$WS/updater.sh" "$CUSTOM/start.d/40-usbupdate.sh"
    N=0
}

# mkpkg TREE [FILE] [dot]: a package from trees/TREE into $C/pkgs (files named
# *.BUSYBOX become copies of busybox)
mkpkg() {
    t=$C/tree.tmp
    rm -rf "$t"
    cp -r "$WS/trees/$1" "$t"
    for b in $(find "$t" -name '*.BUSYBOX'); do
        cp "$BB" "${b%.BUSYBOX}"
        rm "$b"
    done
    out=$C/pkgs/${2:-nac-update-$1.tar.gz}
    if [ "$3" = dot ]; then
        tar -czf "$out" -C "$t" .
    else
        ( cd "$t" && tar -czf "$out" $(ls) )
    fi
    rm -rf "$t"
}

# maptool: a stand-in for "nac-appserver -m FILE"; its maps are "MAP region date"
maptool() {
    mkdir -p "$CUSTOM/bin"
    cat > "$CUSTOM/bin/nac-appserver" << 'TOOL'
#!/bin/sh
[ "$1" = -m ] || exit 2
read -r m region date < "$2"
[ "$m" = MAP ] || { echo "not a speed limit map"; exit 1; }
echo "$region $date"
TOOL
    chmod 755 "$CUSTOM/bin/nac-appserver"
}

mkmap() {                    # mkmap REGION DATE [NOTE]
    printf 'MAP %s %s\n%s\n' "$1" "$2" "$3" > "$C/pkgs/nac-speedmap-$1-$2.dat"
}

# screen: wait for the page's calls to the browser, then note them
screen() {
    i=0
    while [ ! -f "$DBUS_NOTE.shown" ] && [ $i -lt 10 ]; do sleep 1; i=$((i + 1)); done
    cat "$DBUS_NOTE.calls" "$DBUS_NOTE.shown" >> "$C/out.txt" 2>/dev/null
}

# plug FILE...: unplug the stick and plug in a new one with these files
plug() {
    rm -rf "$MEDIA"/*
    N=$((N + 1))
    S=$MEDIA/STICK$N
    mkdir -p "$S"
    for f in "$@"; do
        cp "$C/pkgs/$f" "$S/"
    done
}

# mounted ID DEVNUM: the stick in $S is mounted, as mount ID from USB device
# number DEVNUM (like /proc/self/mountinfo and /sys/class/block/sdx1, a link
# into the USB device's folder); called again, it is a new plug-in of the
# same stick at the same folder
mounted() {
    echo "$1 67 8:1 / $S ro,relatime shared:9 - vfat /dev/sdx1 ro" > "$MOUNTINFO"
    rm -rf "$C/sys"
    mkdir -p "$C/sys/usb3/3-1/host1/block/sdx1"
    echo "$2" > "$C/sys/usb3/3-1/devnum"
    ln -s usb3/3-1/host1/block/sdx1 "$C/sys/sdx1"
}

run_once() {
    sh "$CUSTOM/start.d/40-usbupdate.sh" --once >> "$C/out.txt" 2>&1
    echo "--- run $?" >> "$C/out.txt"
}

dump() {
    cd "$C"
    find custom media state log -type f | sort | while read -r f; do
        echo "@@FILE $f"
        s=$(wc -c < "$f")
        if [ $s -lt 400 ]; then cat "$f"; echo; else echo "<big>"; fi
    done
    echo "@@OUT"
    cat out.txt 2>/dev/null
    for p in /proc/[0-9]*; do
        e=$(readlink "$p/exe" 2>/dev/null) || continue
        case $e in "$C"/*) echo "@@PROC ${e#$C/} ${p#/proc/}" ;; esac
    done
    echo "@@END"
    cd "$WS"
}

cleanup() {
    for p in /proc/[0-9]*; do
        e=$(readlink "$p/exe" 2>/dev/null) || continue
        case $e in "$C"/*) kill -9 ${p#/proc/} 2>/dev/null ;; esac
    done
}
'''

DBUS = r"""#!/bin/sh
# stand-in for dbus-send: the browser's answers; $DBUS_NOTE.gone = not running yet
[ -f "$DBUS_NOTE.gone" ] && { echo gone >> "$DBUS_NOTE.calls"; rm "$DBUS_NOTE.gone"; exit 1; }
case "$*" in
*getPageWindows*) printf '   array [\n      int64 1234\n   ]\n' ;;
*getUrl*) echo "   string \"$(cat "$DBUS_NOTE.url" 2>/dev/null)\"" ;;
*IWebPageWindow1234*.load*) for a in "$@"; do u=${a#string:}; done
    echo "$u" > "$DBUS_NOTE.url"; echo "load $u" >> "$DBUS_NOTE.calls"; echo "   int32 0" ;;
*sltShowPortalBrowserScreen*) echo "screen shown" >> "$DBUS_NOTE.shown" ;;
esac
"""

SVC_START = '#!/bin/sh\nexec "$CUSTOM/bin/sleep" 300\n'


def alpha(version: int, extra: bool = False, conf: str | None = None) -> dict[str, str]:
    t = {"APP": "alpha\n", "VERSION": f"{version}\n", "bin/tool": f"alpha {version}\n",
         "start.d/80-alpha.sh": "#!/bin/sh\necho alpha started\n",
         "etc/alpha.conf": conf or f"default {version}\n"}
    if extra:
        t["bin/extra"] = f"extra {version}\n"
    return t


def updater_text() -> str:
    return UPDATER.read_text(encoding="utf-8")


def updater_variant(version_note: str) -> str:
    s = updater_text()
    first, rest = s.split("\n", 1)
    return f'{first}\necho "{version_note}"\n{rest}'


TREES: dict[str, dict[str, str]] = {
    "a1": alpha(1),
    "a2": alpha(2, extra=True),
    "a3": alpha(3),
    "beta": {"APP": "beta\n", "VERSION": "1\n", "bin/tool": "beta\n"},
    "s1": {"APP": "sigma\n", "VERSION": "1\n", "bin/sig": "sig 1\n", "share/sigma/settings": "title=Sigma 1\n"},
    "s2": {"APP": "sigma\n", "VERSION": "2\n", "bin/sig": "sig 2\n", "share/sigma/settings": "title=Sigma 2\n"},
    "gfail": {"APP": "gamma\n", "VERSION": "1\n", "bin/g": "g\n", "install.sh": "#!/bin/sh\nexit 1\n"},
    "gok": {"APP": "gamma\n", "VERSION": "1\n", "bin/g": "g\n",
            "install.sh": '#!/bin/sh\necho "$APP $VERSION" > "$CUSTOM/gamma-marker"\n',
            "remove.sh": '#!/bin/sh\nrm -f "$CUSTOM/gamma-marker"\n'},
    "badpath": {"APP": "x\n", "VERSION": "1\n", "www/index.html": "hi\n"},
    "noversion": {"APP": "x\n", "bin/x": "x\n"},
    "badname": {"APP": "Bad Name\n", "VERSION": "1\n", "bin/x": "x\n"},
    "crlf": {"APP": "delta\r\n", "VERSION": "4\r\n", "bin/d": "d\n"},
    "svc1": {"APP": "svc\n", "VERSION": "1\n", "bin/sleep.BUSYBOX": "", "start.d/81-svc.sh": SVC_START},
    "svc2": {"APP": "svc\n", "VERSION": "2\n", "bin/sleep.BUSYBOX": "", "start.d/81-svc.sh": SVC_START},
    "upd2": {"APP": "usbupdate\n", "VERSION": "2\n",
             "start.d/40-usbupdate.sh": updater_variant("updater v2 running")},
    "updsyntax": {"APP": "usbupdate\n", "VERSION": "2\n",
                  "start.d/40-usbupdate.sh": updater_text() + "\nif then fi ((\n"},
    "updfail": {"APP": "usbupdate\n", "VERSION": "2\n",
                "start.d/40-usbupdate.sh": updater_text().replace(
                    "--selftest) selftest; exit $? ;;", '--selftest) echo "selftest: forced failure"; exit 1 ;;')},
    "updnoscript": {"APP": "usbupdate\n", "VERSION": "2\n", "bin/x": "x\n"},
}


@dataclass
class Result:
    files: dict[str, str] = field(default_factory=dict)
    out: str = ""
    procs: list[tuple[str, int]] = field(default_factory=list)

    def file(self, path: str) -> str | None:
        return self.files.get(path)

    def stick_result(self) -> str:
        texts = [v for k, v in self.files.items() if k.endswith("nac-update-result.txt")]
        return "\n".join(texts)


def parse(text: str) -> Result:
    r = Result()
    cur: str | None = None
    buf: list[str] = []
    in_out = False

    def flush() -> None:
        if cur is not None:
            r.files[cur] = "\n".join(buf).strip("\n")

    for line in text.splitlines():
        if line.startswith("@@FILE "):
            flush()
            cur, buf, in_out = line[7:], [], False
        elif line == "@@OUT":
            flush()
            cur, in_out, buf = None, True, []
        elif line.startswith("@@PROC "):
            in_out = False
            path, pid = line[7:].rsplit(" ", 1)
            r.procs.append((path, int(pid)))
        elif line == "@@END":
            break
        elif in_out:
            r.out += line + "\n"
        else:
            buf.append(line)
    return r


@dataclass
class Case:
    name: str
    body: str
    check: Callable[[Result], None]
    vm_only: bool = False


CASES: list[Case] = []


def case(body: str, vm_only: bool = False):
    def deco(fn: Callable[[Result], None]) -> Callable[[Result], None]:
        CASES.append(Case(fn.__name__.removeprefix("test_"), body, fn, vm_only))
        return fn
    return deco


def has(text: str | None, *parts: str) -> None:
    assert text is not None, "missing"
    for p in parts:
        assert p in text, f"{p!r} not in:\n{text}"


# --- installing -----------------------------------------------------------------

@case("mkpkg a1; plug nac-update-a1.tar.gz; run_once")
def test_install_new(r: Result) -> None:
    assert r.file("custom/bin/tool") == "alpha 1"
    assert r.file("custom/etc/alpha.conf") == "default 1"
    assert r.file("custom/apps/alpha/VERSION") == "1"
    assert r.file("custom/apps/alpha/FILES").split() == ["bin/tool", "etc/alpha.conf", "start.d/80-alpha.sh"]
    has(r.stick_result(), "NAC USB update", "alpha: installed 1")
    has(r.file("custom/update.log"), "alpha: installed 1")
    has(r.file("log/80-alpha.log"), "alpha started")
    assert "custom/.update" not in " ".join(r.files), "work folder left behind"


@case("mkpkg a1 x.tar.gz dot; mv $C/pkgs/x.tar.gz $C/pkgs/nac-update-a1.tar.gz; plug nac-update-a1.tar.gz; run_once")
def test_install_tar_with_dot_paths(r: Result) -> None:
    assert r.file("custom/bin/tool") == "alpha 1"
    has(r.stick_result(), "alpha: installed 1")


@case("mkpkg crlf; plug nac-update-crlf.tar.gz; run_once")
def test_app_and_version_written_on_windows(r: Result) -> None:
    assert r.file("custom/apps/delta/VERSION") == "4"
    has(r.stick_result(), "delta: installed 4")


@case("mkpkg a1; mkpkg a2; plug nac-update-a1.tar.gz; run_once; "
      "echo 'my setting' > $CUSTOM/etc/alpha.conf; plug nac-update-a2.tar.gz; run_once")
def test_update(r: Result) -> None:
    assert r.file("custom/bin/tool") == "alpha 2"
    assert r.file("custom/bin/tool.old") == "alpha 1"
    assert r.file("custom/bin/extra") == "extra 2"
    assert r.file("custom/etc/alpha.conf") == "my setting", "settings overwritten"
    assert r.file("custom/apps/alpha/VERSION") == "2"
    has(r.stick_result(), "alpha: installed 2 (was 1)")


@case("mkpkg a1; plug nac-update-a1.tar.gz; run_once; plug nac-update-a1.tar.gz; run_once")
def test_same_version(r: Result) -> None:
    has(r.stick_result(), "alpha: 1 is already installed")
    assert r.file("custom/bin/tool.old") is None


@case("mkpkg a1; mkpkg a2; plug nac-update-a2.tar.gz; run_once; plug nac-update-a1.tar.gz; run_once")
def test_older_version_and_dropped_file(r: Result) -> None:
    assert r.file("custom/bin/tool") == "alpha 1"
    assert r.file("custom/bin/extra") is None, "file the older version hasn't was kept"
    has(r.stick_result(), "alpha: installed 1 (was 2)")


@case("mkpkg a2; mkpkg a3; plug nac-update-a2.tar.gz; run_once; plug nac-update-a3.tar.gz; run_once")
def test_update_drops_a_file(r: Result) -> None:
    assert r.file("custom/bin/extra") is None
    assert r.file("custom/bin/extra.old") is None
    assert "bin/extra" not in r.file("custom/apps/alpha/FILES")


@case("mkpkg a1; mkpkg a2; plug nac-update-a1.tar.gz nac-update-a2.tar.gz; run_once")
def test_two_packages_for_one_app(r: Result) -> None:
    has(r.stick_result(), "two files for alpha on the stick")
    assert r.file("custom/bin/tool") is None


@case("mkpkg a1; mkpkg beta; plug nac-update-a1.tar.gz; run_once; plug nac-update-beta.tar.gz; run_once")
def test_file_of_another_app(r: Result) -> None:
    has(r.stick_result(), "beta: bin/tool belongs to alpha, not installed")
    assert r.file("custom/bin/tool") == "alpha 1"
    assert r.file("custom/apps/beta/VERSION") is None


# --- broken files ------------------------------------------------------------------

@case("mkpkg a1; dd if=$C/pkgs/nac-update-a1.tar.gz of=$C/pkgs/nac-update-cut.tar.gz bs=1 count=120 2>/dev/null; "
      "plug nac-update-cut.tar.gz; run_once")
def test_cut_off_file(r: Result) -> None:
    has(r.stick_result(), "nac-update-cut.tar.gz: the file is damaged, copy it again")
    assert r.file("custom/bin/tool") is None
    assert r.file("custom/apps/alpha/VERSION") is None


@case("echo 'not a package' > $C/pkgs/nac-update-text.tar.gz; plug nac-update-text.tar.gz; run_once")
def test_not_gzip(r: Result) -> None:
    has(r.stick_result(), "nac-update-text.tar.gz: the file is damaged")


@case("mkpkg badpath; mkpkg noversion; mkpkg badname; "
      "plug nac-update-badpath.tar.gz nac-update-noversion.tar.gz nac-update-badname.tar.gz; run_once")
def test_not_a_package(r: Result) -> None:
    res = r.stick_result()
    has(res, "nac-update-badpath.tar.gz: not a NAC update file (www/",
        "nac-update-noversion.tar.gz: not a NAC update file (APP or VERSION)",
        "nac-update-badname.tar.gz: not a NAC update file (APP or VERSION)")
    assert not any(k.startswith("custom/www") or k.startswith("custom/bin") for k in r.files)


@case("mkpkg gfail; plug nac-update-gfail.tar.gz; run_once; plug nac-update-gfail.tar.gz; run_once")
def test_install_script_fails_and_is_retried(r: Result) -> None:
    assert r.file("custom/apps/gamma/VERSION") is None
    assert r.file("custom/apps/gamma/FILES") == "bin/g"
    assert r.out.count("gamma: install.sh failed, plug the stick in again to retry") == 2


@case("mkpkg a1; plug nac-update-a1.tar.gz; run_once; rm $CUSTOM/apps/alpha/VERSION; "
      "plug nac-update-a1.tar.gz; run_once")
def test_version_missing_after_a_power_cut_installs_again(r: Result) -> None:
    has(r.stick_result(), "alpha: installed 1")
    assert r.file("custom/apps/alpha/VERSION") == "1"


@case("mkpkg s1; mkpkg s2; plug nac-update-s1.tar.gz; run_once; plug nac-update-s2.tar.gz; run_once; "
      "ls -l $CUSTOM/share/sigma/settings $CUSTOM/bin/sig >> $C/out.txt; "
      "ls $CUSTOM/share/sigma >> $C/out.txt; cp $CUSTOM/share/sigma/settings $C/log/seen-settings; "
      "touch $C/pkgs/nac-remove-sigma.txt; plug nac-remove-sigma.txt; run_once; "
      "[ -d $CUSTOM/share/sigma ] && echo 'SHARE DIR LEFT' >> $C/out.txt")
def test_share_files_update_as_data_and_go_with_the_app(r: Result) -> None:
    # share/ (e.g. share/<app>/settings for the NAC settings page): replaced on
    # update like a program, kept as .old, but not executable; removed with the app
    has(r.out, "sigma: installed 2 (was 1)", "settings.old", "sigma: removed")
    modes = {line.split()[-1].rsplit("/", 1)[-1]: line.split()[0] for line in r.out.splitlines()
             if line.startswith("-r")}
    assert modes.get("settings") == "-rw-r--r--" and modes.get("sig") == "-rwxr-xr-x", modes
    assert r.file("log/seen-settings") == "title=Sigma 2"
    assert "SHARE DIR LEFT" not in r.out
    assert not any(k.startswith("custom/share/") for k in r.files)


# --- removing ---------------------------------------------------------------------

@case("mkpkg gok; plug nac-update-gok.tar.gz; run_once; cp $CUSTOM/gamma-marker $C/marker-seen; "
      "echo x > $C/pkgs/nac-remove-gamma.txt; plug nac-remove-gamma.txt; run_once; "
      "[ -f $C/marker-seen ] && echo 'MARKER WAS THERE' >> $C/out.txt")
def test_remove(r: Result) -> None:
    has(r.out, "MARKER WAS THERE")
    assert r.file("custom/gamma-marker") is None, "remove.sh didn't run"
    assert r.file("custom/bin/g") is None
    assert not any(k.startswith("custom/apps/gamma") for k in r.files)
    has(r.stick_result(), "gamma: removed")


@case("mkpkg a1; mkpkg a2; plug nac-update-a1.tar.gz; run_once; plug nac-update-a2.tar.gz; run_once; "
      "touch $C/pkgs/nac-remove-alpha.txt; plug nac-remove-alpha.txt; run_once")
def test_remove_keeps_settings_and_deletes_old_copies(r: Result) -> None:
    assert r.file("custom/etc/alpha.conf") == "default 1"
    for p in ("bin/tool", "bin/tool.old", "bin/extra", "start.d/80-alpha.sh", "start.d/80-alpha.sh.old"):
        assert r.file("custom/" + p) is None, p


@case("touch $C/pkgs/nac-remove-zeta.txt; plug nac-remove-zeta.txt; run_once")
def test_remove_not_installed(r: Result) -> None:
    has(r.stick_result(), "zeta: isn't installed")


@case("mkdir -p $CUSTOM/apps/usbupdate; echo 1 > $CUSTOM/apps/usbupdate/VERSION; "
      "touch $C/pkgs/nac-remove-usbupdate.txt; plug nac-remove-usbupdate.txt; run_once")
def test_remove_self_refused(r: Result) -> None:
    has(r.stick_result(), "usbupdate: the USB updater can't remove itself")
    assert r.file("custom/apps/usbupdate/VERSION") == "1"
    assert r.file("custom/start.d/40-usbupdate.sh") is not None


@case("mkpkg a1; mkpkg gok; mkdir -p $CUSTOM/apps/usbupdate; echo 1 > $CUSTOM/apps/usbupdate/VERSION; "
      "plug nac-update-a1.tar.gz nac-update-gok.tar.gz; run_once; "
      "touch $C/pkgs/nac-remove-all.txt; plug nac-remove-all.txt; run_once")
def test_remove_all(r: Result) -> None:
    has(r.stick_result(), "alpha: removed", "gamma: removed")
    assert r.file("custom/bin/tool") is None and r.file("custom/bin/g") is None
    assert r.file("custom/apps/usbupdate/VERSION") == "1"
    assert r.file("custom/start.d/40-usbupdate.sh") is not None


@case("mkpkg a1; echo > $C/pkgs/nac-remove-alpha.txt; plug nac-remove-alpha.txt nac-update-a1.tar.gz; run_once")
def test_removals_come_before_installs(r: Result) -> None:
    has(r.stick_result(), "alpha: isn't installed", "alpha: installed 1")
    assert r.file("custom/bin/tool") == "alpha 1"


# --- services -----------------------------------------------------------------------

@case("mkpkg svc1; mkpkg svc2; plug nac-update-svc1.tar.gz; run_once; sleep 1; "
      "P1=$(for p in /proc/[0-9]*; do [ \"$(readlink $p/exe)\" = \"$CUSTOM/bin/sleep\" ] && echo ${p#/proc/}; done); "
      "echo \"first pid $P1\" >> $C/out.txt; plug nac-update-svc2.tar.gz; run_once; sleep 1")
def test_service_started_and_restarted_on_update(r: Result) -> None:
    first = int(r.out.split("first pid ")[1].split()[0])
    assert [p for p, _ in r.procs] == ["custom/bin/sleep"], r.procs
    assert r.procs[0][1] != first, "the old process is still the one running"
    has(r.stick_result(), "svc: installed 2 (was 1)")


@case("mkpkg svc1; plug nac-update-svc1.tar.gz; run_once; sleep 1; "
      "touch $C/pkgs/nac-remove-svc.txt; plug nac-remove-svc.txt; run_once")
def test_service_stopped_on_remove(r: Result) -> None:
    assert r.procs == [], r.procs
    has(r.stick_result(), "svc: removed")


@case("mkdir -p $CUSTOM/bin; cp $BB $CUSTOM/bin/sleep; ( $CUSTOM/bin/sleep 300 & ); sleep 1; "
      "mkpkg svc1; plug nac-update-svc1.tar.gz; run_once; sleep 1")
def test_program_installed_without_a_record_is_replaced(r: Result) -> None:
    # e.g. nac-appserver installed by the manager before USB updates existed
    assert [p for p, _ in r.procs] == ["custom/bin/sleep"], r.procs
    has(r.stick_result(), "svc: installed 1")
    assert r.file("custom/bin/sleep.old") == "<big>"


# --- the drive lock shared with nac-appserver's log copy ---------------------------------

# A stand-in for nac-appserver: a running program with that name in its command line
@case("mkpkg a1; plug nac-update-a1.tar.gz; sh -c 'sleep 30; :' nac-appserver & H=$!; "
      "ln -s pid-$H $STATE/nac-usbdrive.lock; run_once; ls $CUSTOM/apps > $C/during.txt 2>&1; "
      "kill $H; wait $H 2>/dev/null; run_once; "
      "[ -L $STATE/nac-usbdrive.lock ] && echo STILL-LOCKED >> $C/out.txt; cat $C/during.txt >> $C/out.txt")
def test_waits_while_the_logs_are_copied(r: Result) -> None:
    has(r.out, "a drive is in use, waiting")
    has(r.stick_result(), "alpha: installed 1")
    assert r.out.count("NAC USB update") == 1, "handled once, after the copy"
    assert "STILL-LOCKED" not in r.out


# --- the updater itself ---------------------------------------------------------------

@case("mkpkg a1; mkpkg upd2; plug nac-update-upd2.tar.gz nac-update-a1.tar.gz; run_once")
def test_updater_updates_itself(r: Result) -> None:
    has(r.stick_result(), "alpha: installed 1", "usbupdate: installed 2")
    res = r.stick_result()
    assert res.index("alpha: installed 1") < res.index("usbupdate: installed 2"), "updater not last"
    has(r.out, "running the new updater", "updater v2 running")
    assert r.out.count("NAC USB update") == 1, "the new updater handled the stick again"
    assert r.file("custom/apps/usbupdate/VERSION") == "2"
    assert r.file("custom/start.d/40-usbupdate.sh.old") == "<big>"


@case("mkdir -p $CUSTOM/apps/usbupdate; echo 1 > $CUSTOM/apps/usbupdate/VERSION; "
      "echo start.d/40-usbupdate.sh > $CUSTOM/apps/usbupdate/FILES; "
      "sha256sum $CUSTOM/start.d/40-usbupdate.sh > $C/before.sha; "
      "mkpkg updsyntax; plug nac-update-updsyntax.tar.gz; run_once; "
      "sha256sum -c $C/before.sha >/dev/null && echo SAME-UPDATER >> $C/out.txt")
def test_updater_with_a_syntax_error_is_refused(r: Result) -> None:
    has(r.stick_result(), "usbupdate: the new updater is damaged, not installed")
    has(r.out, "SAME-UPDATER")
    assert r.file("custom/apps/usbupdate/VERSION") == "1"


@case("mkdir -p $CUSTOM/apps/usbupdate; echo 1 > $CUSTOM/apps/usbupdate/VERSION; "
      "echo start.d/40-usbupdate.sh > $CUSTOM/apps/usbupdate/FILES; "
      "sha256sum $CUSTOM/start.d/40-usbupdate.sh > $C/before.sha; "
      "mkpkg updfail; plug nac-update-updfail.tar.gz; run_once; "
      "sha256sum -c $C/before.sha >/dev/null && echo SAME-UPDATER >> $C/out.txt")
def test_updater_failing_its_selftest_is_put_back(r: Result) -> None:
    has(r.stick_result(), "usbupdate: the new updater failed its self-test, kept 1")
    assert "installed 2" not in r.stick_result()
    has(r.out, "SAME-UPDATER")
    assert r.file("custom/apps/usbupdate/VERSION") == "1"
    assert r.file("custom/apps/usbupdate/FILES") == "start.d/40-usbupdate.sh"
    assert "running the new updater" not in r.out


@case("mkpkg updnoscript; plug nac-update-updnoscript.tar.gz; run_once")
def test_updater_package_without_the_updater(r: Result) -> None:
    has(r.stick_result(), "not a NAC update file (no updater in it)")


@case("sh $CUSTOM/start.d/40-usbupdate.sh --selftest >> $C/out.txt 2>&1; echo \"exit $?\" >> $C/out.txt")
def test_selftest(r: Result) -> None:
    has(r.out, "selftest: ok", "exit 0")


# --- the loop ---------------------------------------------------------------------------

@case("mkpkg a1; plug nac-update-a1.tar.gz; run_once; run_once; run_once")
def test_a_stick_is_handled_once(r: Result) -> None:
    assert r.out.count("NAC USB update") == 1
    assert r.file("custom/update.log").count("NAC USB update") == 1


@case("mkpkg a1; plug nac-update-a1.tar.gz; mounted 1183 5; run_once; run_once; "
      "mounted 1190 6; run_once; run_once")
def test_a_quick_replug_is_a_new_plug_in(r: Result) -> None:
    # unplugged and plugged in again between two rounds: the same folder, a new mount
    assert r.out.count("NAC USB update") == 2
    has(r.out, "alpha: installed 1", "alpha: 1 is already installed")
    assert r.file("state/nac-usbupdate.handled").strip().endswith("/media/STICK1|1190 6")


@case("mkpkg a1; plug nac-update-a1.tar.gz; mounted 1183 5; echo $S > $STATE/nac-usbupdate.handled; "
      "run_once; run_once")
def test_an_older_updaters_handled_list_is_kept(r: Result) -> None:
    # a path without "|" was written by the updater that handed over to this one
    assert "NAC USB update" not in r.out
    assert r.file("state/nac-usbupdate.handled").strip().endswith("/media/STICK1|1183 5")


@case("mkpkg a1; plug nac-update-a1.tar.gz; ( sh $CUSTOM/start.d/40-usbupdate.sh > $C/loop.txt 2>&1 & ); "
      "sleep 3; run_once; cat $C/loop.txt >> $C/out.txt; "
      "kill $(cat $STATE/nac-usbupdate.pid) 2>/dev/null")
def test_loop_installs_and_a_second_copy_exits(r: Result) -> None:
    has(r.out, "already running", "alpha: installed 1")
    assert r.file("custom/bin/tool") == "alpha 1"


@case("run_once")
def test_no_stick(r: Result) -> None:
    assert r.out.strip() == "--- run 0"
    assert r.file("custom/update.log") is None


@case('''
mkpkg a1; plug nac-update-a1.tar.gz; run_once
echo custom > "$CUSTOM/etc/alpha.conf"
mkpkg a2 nac-update-alpha-2.tar.gz
mkpkg s1 nac-update-sigma-1.tar.gz
inbox=$CUSTOM/.update-inbox
mkdir -p "$inbox/.job-test"
cp "$C/pkgs/nac-update-alpha-2.tar.gz" "$C/pkgs/nac-update-sigma-1.tar.gz" "$inbox/.job-test/"
touch "$inbox/.job-test/nac-remove-alpha.txt"
run_once
echo "before publish: $(cat "$CUSTOM/apps/alpha/VERSION")" >> "$C/out.txt"
mv "$inbox/.job-test" "$inbox/job-test"
run_once; run_once
''')
def test_manager_inbox_installs_a_batch_once(r: Result) -> None:
    has(r.out, "before publish: 1")
    assert r.file("custom/apps/alpha/VERSION") == "2"
    assert r.file("custom/apps/sigma/VERSION") == "1"
    assert r.file("custom/etc/alpha.conf") == "custom"
    assert r.file("custom/bin/tool.old") == "alpha 1"
    result = r.file("custom/.update-inbox/job-test/nac-update-result.txt")
    has(result, "NAC manager package update", "alpha: installed 2 (was 1)", "sigma: installed 1")
    assert "removed" not in result
    assert r.file("custom/update.log").count("NAC manager package update") == 1
    assert "media/STICK1/nac-update-result.txt" in r.files


@case('''
mkdir -p "$CUSTOM/apps/topswipe" "$CUSTOM/etc"
echo 4 > "$CUSTOM/apps/topswipe/VERSION"
echo custom > "$CUSTOM/etc/topswipe.conf"
cp "$WS/releases/nac-release-5.tar.gz" "$C/pkgs/"
plug nac-release-5.tar.gz
run_once
''')
def test_release_from_usb_installs_every_app(r: Result) -> None:
    has(r.stick_result(), "NAC release 5", "topswipe: installed 5 (was 4)", "usbupdate: installed 5",
        "aanav: installed 5", "appserver: installed 5", "newer: installed 5")
    assert "skipped" not in r.stick_result()
    assert r.file("custom/etc/topswipe.conf") == "custom"     # an installed app keeps its settings
    for app in RELEASE_APPS:
        assert r.file(f"custom/apps/{app}/VERSION") == "5"
    assert r.file("custom/update.log").count("NAC release 5") == 1


@case('''
job=$CUSTOM/.update-inbox/job-release
mkdir -p "$job"
cp "$WS/releases/nac-release-5.tar.gz" "$job/"
run_once; run_once
''')
def test_release_from_manager_installs_every_app(r: Result) -> None:
    result = r.file("custom/.update-inbox/job-release/nac-update-result.txt")
    has(result, "NAC manager package update", "NAC release 5")
    for app in RELEASE_APPS:
        assert r.file(f"custom/apps/{app}/VERSION") == "5"
        has(result, f"{app}: installed 5")
    assert r.file("custom/bin/test-newer") == "newer"   # an app this updater never heard of
    assert r.file("custom/release-start-order") == "aanav\naawifi"
    assert r.file("custom/update.log").count("NAC release 5") == 1


@case('''
cp "$WS/releases/noself/nac-release-5.tar.gz" "$C/pkgs/"
plug nac-release-5.tar.gz
run_once
''')
def test_release_refuses_one_without_the_updater(r: Result) -> None:
    has(r.stick_result(), "nac-release-5.tar.gz: invalid NAC release archive")
    assert not any(name.startswith("custom/apps/") for name in r.files)


@case('''
cp "$WS/releases/odd/nac-release-5.tar.gz" "$C/pkgs/"
plug nac-release-5.tar.gz
run_once
''')
def test_release_refuses_a_file_that_is_not_a_package(r: Result) -> None:
    has(r.stick_result(), "nac-release-5.tar.gz: invalid NAC release archive")
    assert not any(name.startswith("custom/apps/") for name in r.files)


@case('''
cp "$WS/releases/bad/nac-release-5.tar.gz" "$C/pkgs/"
plug nac-release-5.tar.gz
run_once
''')
def test_release_refuses_a_bad_inner_version_before_installing(r: Result) -> None:
    has(r.stick_result(), "invalid package nac-update-topswipe-5.tar.gz")
    assert not any(name.startswith("custom/apps/") for name in r.files)


# --- several releases, older ones ----------------------------------------------------

@case("""
cp "$WS/releases/nac-release-5.tar.gz" "$C/pkgs/"; plug nac-release-5.tar.gz
echo junk > "$S/nac-release-4.tar.gz"; echo junk > "$S/nac-release-10 (1).tar.gz"
run_once
""")
def test_the_newest_of_several_releases(r: Result) -> None:
    has(r.stick_result(), "NAC release 5", "appserver: installed 5",
        "nac-release-4.tar.gz: not used, nac-release-5.tar.gz is")
    assert "damaged" not in r.stick_result() and "invalid" not in r.stick_result()


@case("cp $WS/releases/nac-release-5.tar.gz $C/pkgs/; echo junk > $C/pkgs/nac-release-10.tar.gz; "
      "plug nac-release-10.tar.gz nac-release-5.tar.gz; run_once; screen")
def test_a_damaged_newest_release_is_not_replaced_by_an_older_one(r: Result) -> None:
    has(r.stick_result(), "nac-release-10.tar.gz: invalid NAC release archive")   # 10 > 5, not "10" < "5"
    assert not any(name.startswith("custom/apps/") for name in r.files)
    has(r.file("state/nac-usbupdate-ui/status.js"), "busy:false", "bad:1", "Nothing was updated")


OLDER = """
mkdir -p "$CUSTOM/apps/topswipe" "$CUSTOM/apps/aanav"
echo 12 > "$CUSTOM/apps/topswipe/VERSION"; echo manager > "$CUSTOM/apps/aanav/VERSION"
cp "$WS/releases/nac-release-5.tar.gz" "$C/pkgs/"
"""


@case(OLDER + "plug nac-release-5.tar.gz; run_once")
def test_an_older_release_is_refused(r: Result) -> None:
    has(r.stick_result(), "NAC release 5 is older than what is installed (topswipe: 12), not installed",
        "nac-allow-older.txt")
    assert r.file("custom/apps/topswipe/VERSION") == "12"
    assert r.file("custom/apps/appserver/VERSION") is None
    assert not any("nac-usbupdate-ui" in name for name in r.files), "a stick left in the car opens no page"


@case(OLDER + "touch $C/pkgs/nac-allow-older.txt; plug nac-release-5.tar.gz nac-allow-older.txt; run_once")
def test_an_older_release_when_asked_for(r: Result) -> None:
    has(r.stick_result(), "topswipe: installed 5 (was 12)", "aanav: installed 5 (was manager)")


@case(OLDER + "mkdir -p $CUSTOM/.update-inbox/job-r; cp $C/pkgs/* $CUSTOM/.update-inbox/job-r/; run_once")
def test_an_older_release_from_the_manager(r: Result) -> None:
    has(r.file("custom/.update-inbox/job-r/nac-update-result.txt"), "topswipe: installed 5 (was 12)")
    assert not any("nac-usbupdate-ui" in name for name in r.files), "the manager shows the progress itself"


# --- the page on the NAC's screen ----------------------------------------------------

STATUS = "state/nac-usbupdate-ui/status.js"


@case("cp $WS/releases/nac-release-5.tar.gz $C/pkgs/; plug nac-release-5.tar.gz; run_once; screen")
def test_screen_shows_a_release(r: Result) -> None:
    has(r.out, "load file://", "/state/nac-usbupdate-ui/update.html?5000.00-", "screen shown")
    assert r.out.count("load file://") == 1
    assert STATUS in r.files


@case("mkpkg a1; plug nac-update-a1.tar.gz; run_once; screen; cat $STATE/nac-usbupdate-ui/status.js >> $C/out.txt")
def test_screen_result(r: Result) -> None:
    has(r.out, 'nacUpdate({busy:false,bad:0,step:1,total:1,title:"The update is finished",'
               'text:"You can remove the drive.",lines:["alpha: installed 1",\n'
               '""],release:"",saved:1,error:""});')


@case("mkpkg a1; plug nac-update-a1.tar.gz; run_once; screen; rm -rf $STATE/nac-usbupdate-ui $DBUS_NOTE.*; "
      "plug nac-update-a1.tar.gz; run_once; sleep 1")
def test_no_screen_when_nothing_is_new(r: Result) -> None:
    has(r.stick_result(), "already installed")
    assert not any("nac-usbupdate-ui" in name for name in r.files)


@case("""mkpkg a1; plug nac-update-a1.tar.gz; echo junk > "$S/nac-update-a\\\\\\"b.tar.gz"
run_once; screen; cat $STATE/nac-usbupdate-ui/status.js >> $C/out.txt""")
def test_screen_names_from_the_stick_are_quoted(r: Result) -> None:
    has(r.out, "bad:1", "The update isn't complete", r'"nac-update-a\\\"b.tar.gz: the file is damaged')


@case("touch $DBUS_NOTE.gone; echo '40.00 1.00' > $UPTIME; mkpkg a1; plug nac-update-a1.tar.gz; run_once; "
      "screen; echo data:start > $DBUS_NOTE.url; rm $DBUS_NOTE.shown; screen; "
      "echo '500.00 1.00' > $UPTIME; sleep 3; echo data:user > $DBUS_NOTE.url; sleep 3; cat $DBUS_NOTE.url >> $C/out.txt")
def test_screen_while_the_nac_starts(r: Result) -> None:
    """The browser isn't there at first, then loads its start page over ours:
    the page comes up again, but not once the NAC runs (the user left it)."""
    has(r.out, "gone", "data:user")
    assert r.out.count("screen shown") == 2


RELEASE_APPS = ("aanav", "aawifi", "appserver", "newer", "topswipe", "usbupdate")


# --- speed limit maps -----------------------------------------------------------

MAP = "custom/speedmap/hungary.dat"


@case("maptool; mkmap hungary 20260101; mkmap hungary 20261215; mkmap austria 20261215; mkpkg a1\n"
      "plug nac-speedmap-hungary-20260101.dat nac-speedmap-hungary-20261215.dat "
      "nac-speedmap-austria-20261215.dat nac-update-a1.tar.gz; run_once; screen")
def test_maps_install_with_an_app(r: Result) -> None:
    has(r.file(MAP), "20261215")
    has(r.file("custom/speedmap/austria.dat"), "MAP austria")
    has(r.stick_result(), "alpha: installed 1", "speed limit map hungary: installed 20261215",
        "nac-speedmap-hungary-20260101.dat: not used, nac-speedmap-hungary-20261215.dat is",
        "speed limit map austria: installed")
    assert not [f for f in r.files if f.endswith(".new")], r.files


@case("maptool; mkmap hungary 20260601 old; plug nac-speedmap-hungary-20260601.dat; run_once\n"
      "mkmap hungary 20261215; plug nac-speedmap-hungary-20261215.dat; run_once; run_once\n"
      "plug nac-speedmap-hungary-20261215.dat; run_once; plug nac-speedmap-hungary-20260601.dat; run_once")
def test_map_update_and_older_one(r: Result) -> None:
    has(r.file(MAP), "20261215")
    has(r.file("custom/update.log"), "installed 20261215 (was 20260601)", "20261215 is already installed",
        "20260601 is older than what is installed (20261215), not installed")
    assert r.file("custom/update.log").count("NAC USB update,") == 4, r.file("custom/update.log")


@case("maptool; mkmap hungary 20261215; plug nac-speedmap-hungary-20261215.dat; run_once\n"
      "mkmap hungary 20260601; plug nac-speedmap-hungary-20260601.dat; : > $S/nac-allow-older.txt; run_once")
def test_older_map_when_asked_for(r: Result) -> None:
    has(r.file(MAP), "20260601")


@case("maptool; mkmap hungary 20261215; plug nac-speedmap-hungary-20261215.dat; run_once\n"
      "mkmap hungary 20261215 again; plug nac-speedmap-hungary-20261215.dat; run_once")
def test_another_map_of_the_same_day(r: Result) -> None:
    has(r.file(MAP), "again")


@case("maptool; echo hello > $C/pkgs/nac-speedmap-hungary-20261215.dat\n"
      "plug nac-speedmap-hungary-20261215.dat; run_once; screen")
def test_damaged_map(r: Result) -> None:
    has(r.stick_result(), "nac-speedmap-hungary-20261215.dat: not a speed limit map, not installed")
    has(r.out, "screen shown")
    assert r.file(MAP) is None


@case("mkmap hungary 20261215; plug nac-speedmap-hungary-20261215.dat; run_once\n"
      "mkdir $CUSTOM/bin; printf '#!/bin/sh\\necho usage; exit 2\\n' > $CUSTOM/bin/nac-appserver\n"
      "chmod 755 $CUSTOM/bin/nac-appserver; plug nac-speedmap-hungary-20261215.dat; run_once")
def test_map_without_an_app_for_it(r: Result) -> None:
    has(r.file("custom/update.log"), "install the NAC apps first", "update the NAC apps first")
    assert r.file(MAP) is None


@case("maptool; mkmap hungary 20260101 old; plug nac-speedmap-hungary-20260101.dat; run_once\n"
      "mkmap hungary 20261215; plug nac-speedmap-hungary-20261215.dat; export MAP_RESERVE=999999999; run_once")
def test_no_room_for_a_map(r: Result) -> None:
    has(r.stick_result(), "not enough room on the NAC", "nac-remove-speedmap-hungary.txt")
    has(r.file(MAP), "old")


@case("maptool; mkmap hungary 20261215; mkmap austria 20261215; mkpkg a1\n"
      "plug nac-speedmap-hungary-20261215.dat nac-speedmap-austria-20261215.dat nac-update-a1.tar.gz; run_once\n"
      "plug; : > $S/nac-remove-speedmap-hungary.txt; : > $S/nac-remove-speedmap-france.txt; run_once; cat $S/* >> $C/out.txt\n"
      "ls $CUSTOM/speedmap >> $C/out.txt; plug; : > $S/nac-remove-all.txt; run_once")
def test_remove_maps(r: Result) -> None:
    has(r.out, "speed limit map hungary: removed", "speed limit map france: isn't installed", "austria.dat")
    has(r.stick_result(), "speed limit map austria: removed", "alpha: removed")
    assert not [f for f in r.files if f.startswith("custom/speedmap/")], r.files


# The updater before the maps handled the stick, updated itself and handed over
@case("maptool; mkmap hungary 20261215; plug nac-speedmap-hungary-20261215.dat\n"
      "echo 'usbupdate: installed 19' > $S/nac-update-result.txt\n"
      "echo \"$S|\" > $STATE/nac-usbupdate.handled; run_once; run_once")
def test_map_beside_the_release_that_brought_the_maps(r: Result) -> None:
    has(r.file(MAP), "MAP hungary")
    has(r.stick_result(), "usbupdate: installed 19", "speed limit map hungary: installed 20261215")
    assert r.out.count("installed 20261215") == 1, r.out


@case("maptool; mkmap hungary 20261215; mkmap hungary 20260101; mkdir -p $CUSTOM/.update-inbox/job-1\n"
      "cp $C/pkgs/nac-speedmap-hungary-20261215.dat $CUSTOM/.update-inbox/job-1/; run_once\n"
      "mkdir $CUSTOM/.update-inbox/job-2; cp $C/pkgs/nac-speedmap-hungary-20260101.dat $CUSTOM/.update-inbox/job-2/\n"
      "run_once", vm_only=False)
def test_maps_from_the_manager(r: Result) -> None:
    has(r.file("custom/update.log"), "NAC manager package update", "installed 20260101 (was 20261215)")
    has(r.file(MAP), "20260101")


def synthetic_release(archive_bytes, *, broken=False, noself=False, odd=False):
    """Use harmless start scripts and the real updater in a temporary CUSTOM tree.
    "newer" stands for an app added after the updater was written: the updater
    takes a release's apps from the archive, not from a list of its own."""
    apps = {
        "aanav": {"start.d/65-aanav.sh": 'test -f "$CUSTOM/bin/test-wireless" && echo aanav > "$CUSTOM/release-start-order"\n'},
        "aawifi": {"bin/test-wireless": "wireless\n",
                   "start.d/66-aawifi.sh": 'echo aawifi >> "$CUSTOM/release-start-order"\n'},
        "appserver": {"bin/test-appserver": "appserver\n"},
        "newer": {"bin/test-newer": "newer\n"},
        "topswipe": {"etc/topswipe.conf": "default\n"},
        "usbupdate": {"start.d/40-usbupdate.sh": updater_text()},
    }
    assert tuple(sorted(apps)) == RELEASE_APPS
    if noself:
        del apps["usbupdate"]
    entries = [("RELEASE", b"5\n", 0o644)]
    if odd:
        entries.append(("notes.txt", b"hello\n", 0o644))
    for app, files in apps.items():
        version = b"4\n" if broken and app == "topswipe" else b"5\n"
        package = [("APP", f"{app}\n".encode(), 0o644), ("VERSION", version, 0o644)]
        package.extend((name, text.encode(), 0o644) for name, text in files.items())
        entries.append((f"nac-update-{app}-5.tar.gz", archive_bytes(package, 0), 0o644))
    return archive_bytes(entries, 0)


# --- the real packages (tools/make_usb_update.py) ------------------------------------
# Build machine only: their start.d scripts use the real /Data/mnt-wt/custom
# paths, which don't exist there (on the NAC they could start the real service).

REAL = {"appserver": "1", "topswipe": "1", "usbupdate": "2"}


@case("for f in $WS/real/*; do cp $f $C/pkgs/; done; plug $(cd $C/pkgs && ls); run_once", vm_only=True)
def test_real_packages(r: Result) -> None:
    has(r.stick_result(), "appserver: installed 1", "topswipe: installed 1", "usbupdate: installed 2")
    from nac_payload import APPS  # the packages hold exactly these files
    for app in ("appserver", "topswipe"):
        assert r.file(f"custom/apps/{app}/FILES").split() == sorted(APPS[app]), app
    assert r.file("custom/etc/topswipe.conf") is not None
    assert r.file("custom/share/topswipe/settings") is not None  # shown as <big>: over 400 bytes
    has(r.out, "running the new updater")


@case("cp $WS/realrelease/* $C/pkgs/; plug $(cd $C/pkgs && ls); run_once", vm_only=True)
def test_real_release(r: Result) -> None:
    """The release make_usb_update.py builds, with every app it knows, is one
    the updater accepts (release 12 wasn't: it had an app the updater's own
    list lacked), and every app in it is installed."""
    from nac_payload import APPS
    has(r.stick_result(), "NAC release 3", *(f"{app}: installed 3" for app in sorted(APPS)))


# --- running ------------------------------------------------------------------------------

def workspace_tar() -> bytes:
    buf = io.BytesIO()

    def add(name: str, data: bytes, mode: int = 0o644) -> None:
        info = tarfile.TarInfo(name)
        info.size = len(data)
        info.mode = mode
        tar.addfile(info, io.BytesIO(data))

    with tarfile.open(fileobj=buf, mode="w") as tar:
        add("updater.sh", updater_text().encode(), 0o755)
        add("lib.sh", LIB.encode())
        add("dbus.sh", DBUS.encode())
        for tree, files in TREES.items():
            for path, text in files.items():
                mode = 0o755 if path.endswith(".sh") or path.startswith("bin/") else 0o644
                add(f"trees/{tree}/{path}", text.encode(), mode)
        import importlib.util
        spec = importlib.util.spec_from_file_location("make_usb_update", ROOT / "tools" / "make_usb_update.py")
        mk = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mk)
        add("releases/nac-release-5.tar.gz", synthetic_release(mk.archive_bytes))
        add("releases/bad/nac-release-5.tar.gz", synthetic_release(mk.archive_bytes, broken=True))
        add("releases/noself/nac-release-5.tar.gz", synthetic_release(mk.archive_bytes, noself=True))
        add("releases/odd/nac-release-5.tar.gz", synthetic_release(mk.archive_bytes, odd=True))
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            for app, version in REAL.items():
                pkg = mk.build_package(app, version, Path(d), mtime=1_700_000_000)
                add(f"real/{pkg.name}", pkg.read_bytes())
            release = mk.build_release("3", Path(d), mtime=1_700_000_000)
            add(f"realrelease/{release.name}", release.read_bytes())
        for c in CASES:
            script = f". ./lib.sh\ncase_init {c.name}\n{c.body}\ndump\ncleanup\n"
            add(f"cases/{c.name}.sh", script.encode())
    return buf.getvalue()


class Remote:
    def __init__(self, argv: list[str], workdir: str) -> None:
        self.argv = argv
        self.workdir = workdir

    def run(self, command: str, input: bytes | None = None, timeout: float = 120) -> tuple[int, str]:
        p = subprocess.run(self.argv + [command], input=input or b"", capture_output=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).decode(errors="replace")


def main(argv: list[str] | None = None) -> int:
    from nac_manager.config import load_config
    from nac_manager.nac_ssh import NacSsh
    cfg = load_config(ROOT / "manager" / "config.toml")
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--nac", action="store_true", help="run on the NAC (SSH) instead of the build machine")
    ap.add_argument("--nac-host", default=cfg.network.nac_ip or "192.168.100.29")
    ap.add_argument("-k", default="", help="only cases whose name contains this")
    ap.add_argument("-v", action="store_true", help="print each case's output")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(errors="replace")

    ssh = NacSsh.find_ssh()
    common = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
    if args.nac:
        remote = Remote([ssh, *common, "-p", str(cfg.network.ssh_port), "-o", "StrictHostKeyChecking=no",
                         "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR",
                         f"root@{args.nac_host}"], "/tmp/usbupdate-test")
    else:
        b = cfg.build
        remote = Remote([ssh, *common, "-i", str(Path(b.key).expanduser()), "-o", "IdentitiesOnly=yes",
                         f"{b.user}@{b.host}"], "usbupdate-test")

    w = remote.workdir
    rc, out = remote.run(f"rm -rf {w} && mkdir -p {w} && tar -xf - -C {w} && cd {w} && "
                         "if [ ! -x /bin/busybox ] || [ \"$(readlink -f /bin/sh)\" != /bin/busybox ]; then "
                         "mkdir -p bb && busybox --install -s $PWD/bb 2>/dev/null || "
                         "for a in $(busybox --list); do ln -sf $(which busybox) bb/$a; done; fi; "
                         "busybox | head -n 1", input=workspace_tar())
    if rc != 0:
        print(out)
        return 1
    print(f"{'NAC' if args.nac else 'build machine'}: {out.strip()}")

    failed = 0
    cases = [c for c in CASES if args.k in c.name and not (args.nac and c.vm_only)]
    for c in cases:
        t = time.monotonic()
        rc, out = remote.run(f"cd {w} && if [ -d bb ]; then PATH=$PWD/bb:$PATH; export PATH; fi; "
                             f"sh cases/{c.name}.sh")
        r = parse(out)
        try:
            if rc != 0 or "@@END" not in out:
                raise AssertionError(f"case script failed ({rc})")
            c.check(r)
            print(f"  ok    {c.name} ({time.monotonic() - t:.1f} s)")
            if args.v:
                print(out)
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {c.name}: {e}")
            print("\n".join("        " + l for l in out.splitlines()))
    remote.run(f"rm -rf {w}")
    print(f"{len(cases) - failed} of {len(cases)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
