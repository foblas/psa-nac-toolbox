"""Firmware backup: discovery parsing, verified streaming, resume, cancel."""

from __future__ import annotations

import gzip
import hashlib
import json
import shutil
import subprocess
import sys
import threading

import pytest

from nac_manager import backup
from nac_manager.backup import BackupCancelled, BackupError, parse_images, run_backup, stream_command

DISCOVERY = """@@mtd
dev:    size   erasesize  name
mtd0: 00001000 00040000 "nba"
mtd1: 00000800 00040000 "oops"
@@mtdgeo
mtd0 1024 64
mtd0ro 1024 64
@@ubi
ubi0_51 3000 iio_0633_0001
ubi0_60 1000 iio_063c_0001
@@blk
mmcblk1 disk 0 64
mmcblk1p1 part 4 8
mmcblk1p2 part 12 16
mmcblk1boot0 disk 0 2
mmcblk1rpmb disk 0 1
@@mounts
ubi0_51 / ubifs ro,relatime 0 0
/dev/ubi0_60 /var ubifs rw,noatime 0 0
/dev/mmcblk1p2 /mnt/x ext4 rw,noatime 0 0
"""


def test_parse_images():
    images = {i.filename: i for i in parse_images(DISCOVERY)}
    assert list(images) == [
        "mtd0-nba.bin", "mtd0-nba.raw-oob.bin", "mtd1-oops.bin", "ubi0_51-iio_0633_0001.img", "ubi0_60-iio_063c_0001.img",
        "mmcblk1-header.bin", "mmcblk1p1.img", "mmcblk1p2.img", "mmcblk1boot0.bin",
    ]
    assert images["mtd0-nba.bin"].size == 0x1000
    assert images["mtd0-nba.bin"].read_cmd == "nanddump -q --bb=padbad /dev/mtd0"
    raw = images["mtd0-nba.raw-oob.bin"]  # small partition: also raw pages + OOB, no ECC
    assert raw.size == 4 * (1024 + 64) and raw.read_cmd == "nanddump -q -n -o --bb=dumpbad /dev/mtd0"
    assert images["mmcblk1-header.bin"].size == 4 * 512
    assert images["mmcblk1-header.bin"].read_cmd == "dd if=/dev/mmcblk1 bs=512 count=4 2>/dev/null"
    assert images["mmcblk1p1.img"].group == "emmc-boot" and images["mmcblk1p2.img"].group == "emmc-p2"
    assert images["mmcblk1boot0.bin"].size == 1024
    assert not images["ubi0_51-iio_0633_0001.img"].mounted_rw  # ro root
    assert images["ubi0_60-iio_063c_0001.img"].mounted_rw and images["mmcblk1p2.img"].mounted_rw


class FakeSsh:
    """Stands in for NacSsh: popen streams gzip(data) like the NAC pipeline,
    with the NACBK_* markers on stderr."""

    target = "root@test"

    def __init__(self, contents: dict[str, bytes], bad_hash: set[str] = frozenset(), slow: bool = False):
        self.contents = contents
        self.bad_hash = bad_hash
        self.slow = slow
        self.streamed: list[str] = []
        self.cleanups = 0

    def run_text(self, command: str) -> str:
        if command == backup.CLEANUP:
            self.cleanups += 1
            return ""
        return DISCOVERY if "@@mtd" in command else "## info\n"

    def popen(self, command: str):
        dev = next(d for d in self.contents if d + " " in command or command.split("/dev/")[1].startswith(d[5:]))
        self.streamed.append(dev)
        data = self.contents[dev]
        sha = "0" * 64 if dev in self.bad_hash else hashlib.sha256(data).hexdigest()
        script = (
            "import sys,time\n"
            f"d=open({str(self._file(dev))!r},'rb').read()\n"
            "for i in range(0,len(d),512):\n"
            "    sys.stdout.buffer.write(d[i:i+512]); sys.stdout.flush()\n"
            f"    time.sleep({0.05 if self.slow else 0})\n"
            f"sys.stderr.write('NACBK_RC=0\\nNACBK_SHA={sha}\\n')\n"
        )
        return subprocess.Popen([sys.executable, "-c", script], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def _file(self, dev: str):
        path = self.tmp / (dev.replace("/", "_") + ".gz")
        path.write_bytes(gzip.compress(self.contents[dev], 1))
        return path


def _contents() -> dict[str, bytes]:
    sizes = {"/dev/mtd0": 0x1000, "/dev/mtd1": 0x800, "/dev/ubi0_51": 3000, "/dev/ubi0_60": 1000,
             "/dev/mmcblk1p1": 8 * 512, "/dev/mmcblk1boot0": 1024}
    return {dev: bytes((i * 7 + n) % 256 for i in range(n)) for n, dev in
            ((size, dev) for dev, size in sizes.items())} | {"/dev/mmcblk1": b"\x55" * 2048}


@pytest.fixture
def fake(tmp_path):
    ssh = FakeSsh(_contents())
    ssh.tmp = tmp_path  # type: ignore[attr-defined]
    return ssh


def test_backup_writes_verified_images_and_manifest(fake, tmp_path):
    out = tmp_path / "bk"
    result = run_backup(fake, ["nand", "emmc-boot"], out)  # type: ignore[arg-type]
    assert result.saved == ["mtd0-nba.bin", "mtd0-nba.raw-oob.bin", "mtd1-oops.bin", "mmcblk1-header.bin",
                            "mmcblk1p1.img", "mmcblk1boot0.bin"]
    assert (out / "mtd0-nba.bin").read_bytes() == fake.contents["/dev/mtd0"]
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["images"]["mmcblk1p1.img"]["sha256"] == hashlib.sha256(fake.contents["/dev/mmcblk1p1"]).hexdigest()
    assert b"\r" not in (out / "SHA256SUMS").read_bytes()
    sums = (out / "SHA256SUMS").read_text().splitlines()
    assert len(sums) == 6 and all(" *" in line for line in sums)
    assert (out / "info.txt").exists() and not list(out.glob("*.part"))

    # Same folder again: everything is skipped, nothing streamed
    fake.streamed.clear()
    again = run_backup(fake, ["nand", "emmc-boot"], out)  # type: ignore[arg-type]
    assert again.saved == [] and len(again.skipped) == 6 and fake.streamed == []


def test_hash_mismatch_fails_and_leaves_no_file(fake, tmp_path):
    fake.bad_hash = {"/dev/mtd1"}
    with pytest.raises(BackupError, match="SHA-256 mismatch"):
        run_backup(fake, ["nand"], tmp_path / "bk")  # type: ignore[arg-type]
    assert (tmp_path / "bk" / "mtd0-nba.bin").exists()  # earlier image kept
    assert not (tmp_path / "bk" / "mtd1-oops.bin").exists()
    assert not list((tmp_path / "bk").glob("*.part"))


def test_cancel_stops_and_resume_finishes(fake, tmp_path):
    fake.slow = True
    cancel = threading.Event()
    seen = []

    def progress(p):
        seen.append(p)
        if p.image.device == "/dev/mtd1":
            cancel.set()

    with pytest.raises(BackupCancelled):
        run_backup(fake, ["nand"], tmp_path / "bk", progress=progress, cancel=cancel)  # type: ignore[arg-type]
    assert (tmp_path / "bk" / "mtd0-nba.bin").exists() and not (tmp_path / "bk" / "mtd1-oops.bin").exists()
    assert fake.cleanups == 1  # NAC-side pipeline killed
    fake.slow = False
    result = run_backup(fake, ["nand"], tmp_path / "bk")  # type: ignore[arg-type]
    assert result.saved == ["mtd1-oops.bin"] and result.skipped == ["mtd0-nba.bin", "mtd0-nba.raw-oob.bin"]


def test_nac_side_pipeline_in_a_real_shell(tmp_path, monkeypatch):
    """Run the exact NAC-side command in a local POSIX shell (mkfifo, tee,
    sha256sum, gzip) and check what comes out."""
    sh = shutil.which("sh")
    if not sh or not all(shutil.which(t) for t in ("mkfifo", "tee", "sha256sum", "gzip")):
        pytest.skip("no POSIX tools")
    if sys.platform == "win32":
        # Git Bash can map /tmp into a protected installation directory.
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(backup, "_FIFO", "./.nacbk")
    src = tmp_path / "dev.bin"
    data = bytes(range(256)) * 300
    src.write_bytes(data)
    proc = subprocess.run([sh, "-c", stream_command(f"cat {src.as_posix()}")], capture_output=True, timeout=30)
    rc, sha, notes = backup.parse_markers(proc.stderr.decode())
    assert proc.returncode == 0, proc.stderr
    assert gzip.decompress(proc.stdout) == data
    assert rc == 0 and sha == hashlib.sha256(data).hexdigest() and notes == []

    proc = subprocess.run([sh, "-c", stream_command("cat /nonexistent/x")], capture_output=True, timeout=30)
    rc, _, notes = backup.parse_markers(proc.stderr.decode())
    assert rc != 0 and notes


def test_backup_task_and_action_wiring(fake, tmp_path, monkeypatch):
    import nac_manager.app  # noqa: F401
    from nac_manager.actions import backup as action_mod
    from nac_manager.actions.registry import get_action, get_action_class
    from nac_manager.models import ActionStatus, DangerLevel, JournalEntry
    from nac_manager.tasks import coerce_values, get_task

    task = get_task("backup")
    values, errors = coerce_values(task, {"nac_ip": "192.168.100.29", "nand": True, "ubi": False,
                                          "emmc_boot": False, "out_dir": str(tmp_path / "bk")})
    assert errors == {} and task.danger() == DangerLevel.SAFE and not task.needs_console()
    assert get_action_class("backup_firmware").interactive
    assert action_mod.selected_groups(values) == ["nand"]

    monkeypatch.setattr(action_mod, "NacSsh", lambda host, port: fake)
    logs, statuses = [], []
    (step,) = task.active_steps(values)
    entry = get_action("backup_firmware", None).apply(  # type: ignore[arg-type]
        JournalEntry(), **step.params(values), log=logs.append, status=statuses.append,
        cancel=threading.Event())
    assert entry.status == ActionStatus.VERIFIED, entry.error
    assert entry.after_state["saved"] == 3 and any("SHA-256 verified" in m for m in logs) and statuses
