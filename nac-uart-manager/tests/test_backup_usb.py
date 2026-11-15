"""Backup onto a USB drive on the NAC: the job script runs for real in a local
POSIX shell, against files standing in for the NAC's devices and the drive."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess

import pytest

from nac_manager import backup_usb
from nac_manager.backup import CLEANUP, BackupError
from nac_manager.backup_usb import (
    UsbDrive,
    image_parts,
    parse_df_free,
    parse_status,
    parse_usb_mounts,
    run_usb_backup,
)

from .test_backup import DISCOVERY

SH = shutil.which("sh")
TOOLS = all(shutil.which(t) for t in ("mkfifo", "tee", "sha256sum", "awk", "ls"))
MiB = 1024 * 1024


def test_parse_usb_mounts_and_df():
    mounts = ("/dev/mmcblk1p3 /mnt/x ext4 rw 0 0\n"
              "/dev/sda1 /media/MY\\040STICK vfat ro,nosuid,relatime 0 0\n"
              "/dev/sdb /media/disk ext4 rw,relatime 0 0\n")
    drives = parse_usb_mounts(mounts)
    assert [(d.device, d.mount, d.fstype, d.read_only) for d in drives] == [
        ("/dev/sda1", "/media/MY STICK", "vfat", True), ("/dev/sdb", "/media/disk", "ext4", False)]
    df = "Filesystem 1K-blocks Used Available Use% Mounted on\n/dev/sda1\n  121047008 20084224 100962784  17% /media/x\n"
    assert parse_df_free(df) == 100962784 * 1024


def test_large_images_are_split_on_fat_only():
    from nac_manager.backup import BackupImage
    big = BackupImage("emmc-p4", "/dev/mmcblk1p4", "p4", 5 * 1024**3, "dd if=/dev/mmcblk1p4 bs=1M", "p4.img",
                      block_device=True)
    fat = UsbDrive("/dev/sda1", "/m", "vfat", True)
    parts = image_parts(big, fat)
    assert [p[0] for p in parts] == ["p4.img.000", "p4.img.001", "p4.img.002"]
    assert parts[1][1] == "dd if=/dev/mmcblk1p4 bs=1M skip=2048 count=2048 2>/dev/null"
    assert image_parts(big, UsbDrive("/dev/sda1", "/m", "ext4", True)) == [("p4.img", big.read_cmd)]
    big.block_device = False
    with pytest.raises(BackupError, match="4 GiB"):
        image_parts(big, fat)


def test_parse_status():
    s = parse_status("PART a.bin 0 abc\nPART b.bin 1 \nCHECK a.bin abc 42\n")
    assert s["a.bin"] == {"rc": 0, "stream_sha": "abc", "check_sha": "abc", "size": 42}
    assert s["b.bin"]["rc"] == 1


class FakeNac:
    """Runs commands in a local shell with the NAC's paths mapped into tmp."""

    def __init__(self, tmp, drive_fs="vfat"):
        self.tmp = tmp
        self.dev = tmp / "dev"
        self.usb = tmp / "usb"
        self.dev.mkdir()
        self.usb.mkdir()
        self.work = tmp / "work"
        self.work.mkdir()
        self.drive_fs = drive_fs
        self.read_only = True
        self.remounts: list[str] = []
        self.target = "root@fake"
        self.data = {}
        sizes = {"mtd0": 0x1000, "mtd1": 0x800, "ubi0_51": 3000, "ubi0_60": 1000,
                 "mmcblk1": 2048, "mmcblk1p1": int(2.5 * MiB), "mmcblk1boot0": 1024}
        for name, size in sizes.items():
            self.data[name] = bytes((i * 31 + len(name)) % 251 for i in range(size))
            (self.dev / name).write_bytes(self.data[name])

    def _map(self, cmd: str) -> str:
        work = self.work.as_posix()
        return (cmd.replace("nanddump -q -n -o --bb=dumpbad ", "cat ")
                   .replace("nanddump -q --bb=padbad ", "cat ")
                   .replace("/dev/sda1", "SDA1")
                   .replace("/dev/null", "NULLDEV")
                   .replace("/dev/", self.dev.as_posix() + "/")
                   .replace("NULLDEV", "/dev/null")
                   .replace("/tmp/.nacbk", work + "/nacbk")
                   .replace("/proc/sys/vm/drop_caches", "/dev/null")
                   .replace("setsid ", ""))

    def run_text(self, command: str, input: bytes | None = None) -> str:
        if command == "cat /proc/mounts":
            opts = "ro" if self.read_only else "rw"
            return f"/dev/sda1 {self.usb.as_posix()} {self.drive_fs} {opts},relatime 0 0\n"
        if command.startswith("df -k"):
            return "Filesystem 1K-blocks Used Available Use% Mounted on\n/dev/sda1 1 1 900000 1% /x\n"
        if "@@mtd" in command:  # p1 is 2.5 MiB here, so it gets split
            return DISCOVERY.replace("mmcblk1p1 part 4 8", "mmcblk1p1 part 4 5120")
        if command.startswith(CLEANUP):
            command = command[len(CLEANUP):].lstrip("; ") or "true"
        if "mount -o remount" in command:
            self.remounts.append(command)
            self.read_only = "remount,ro" in command
            return ""
        if input and command.startswith("cat > /tmp/.nacbk-job"):  # the job script itself
            input = self._map(input.decode()).encode()
        proc = subprocess.run([SH, "-c", self._map(command)], input=input or b"", capture_output=True,
                              timeout=60)
        return proc.stdout.decode(errors="replace")


@pytest.fixture
def nac(tmp_path, monkeypatch):
    if not SH or not TOOLS:
        pytest.skip("no POSIX tools")
    monkeypatch.setattr(backup_usb, "POLL_SECONDS", 0.2)
    # Split anything over 2 MiB into 1 MiB parts (instead of 4 GiB / 2 GiB)
    monkeypatch.setattr(backup_usb, "FAT_FILE_MAX", 2 * MiB)
    monkeypatch.setattr(backup_usb, "PART_MIB", 1)
    return FakeNac(tmp_path)


def test_usb_backup_writes_verifies_splits_and_resumes(nac):
    logs = []
    result = run_usb_backup(nac, ["nand", "emmc-boot"], folder_name="bk", log=logs.append)  # type: ignore[arg-type]
    folder = nac.usb / "bk"
    assert result.saved == ["mtd0-nba.bin", "mtd0-nba.raw-oob.bin", "mtd1-oops.bin", "mmcblk1-header.bin",
                            "mmcblk1p1.img", "mmcblk1boot0.bin"]
    assert (folder / "mtd0-nba.bin").read_bytes() == nac.data["mtd0"]
    # 2.5 MiB partition -> three 1 MiB parts that join back to the original
    parts = sorted(folder.glob("mmcblk1p1.img.*"))
    assert [p.name for p in parts] == ["mmcblk1p1.img.000", "mmcblk1p1.img.001", "mmcblk1p1.img.002"]
    assert b"".join(p.read_bytes() for p in parts) == nac.data["mmcblk1p1"]
    assert not list(folder.glob("*.part"))

    manifest = json.loads((folder / "manifest.json").read_text())
    p1 = manifest["images"]["mmcblk1p1.img"]
    assert p1["size"] == len(nac.data["mmcblk1p1"]) and len(p1["parts"]) == 3
    assert p1["parts"][0]["sha256"] == hashlib.sha256(nac.data["mmcblk1p1"][:MiB]).hexdigest()
    sums = (folder / "SHA256SUMS").read_bytes()
    assert b"\r" not in sums and sums.count(b"\n") == 8  # 5 single files + 3 parts
    assert (folder / "info.txt").exists()
    # Remounted read-write for the job, then read-only again
    assert ["remount,rw" in c for c in nac.remounts] == [True, False] and nac.read_only

    again = run_usb_backup(nac, ["nand", "emmc-boot"], folder_name="bk")  # type: ignore[arg-type]
    assert again.saved == [] and len(again.skipped) == 6


def test_usb_backup_detects_a_bad_copy_and_leaves_no_part_files(nac, monkeypatch):
    real_script = backup_usb.job_script

    def corrupting(folder, parts):  # damage the file between writing and reading back
        script = real_script(folder, parts)
        return script.replace("sync\n", "sync\nprintf X >> 'mtd0-nba.bin.part'\n", 1)

    monkeypatch.setattr(backup_usb, "job_script", corrupting)
    with pytest.raises(BackupError, match="doesn't match"):
        run_usb_backup(nac, ["nand"], folder_name="bk")  # type: ignore[arg-type]
    folder = nac.usb / "bk"
    assert not list(folder.glob("*.part")) and not (folder / "mtd0-nba.bin").exists()
    assert nac.read_only  # remounted read-only even after the failure


def test_no_usb_drive(nac, monkeypatch):
    monkeypatch.setattr(backup_usb, "find_usb_drives", lambda ssh: [])
    with pytest.raises(BackupError, match="No USB drive"):
        run_usb_backup(nac, ["nand"])  # type: ignore[arg-type]
