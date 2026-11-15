"""Firmware backup onto a USB drive plugged into the NAC.

Same images as nac_manager.backup, but the data never crosses the network:
the NAC reads each image and writes it straight to the drive, which is
several times faster than SSH (the drive takes ~13 MB/s; SSH manages ~2).

How one image is copied (a job script run detached on the NAC, so a dropped
SSH connection doesn't stop it; the PC polls it):
  1. read once, `tee` into sha256sum (FIFO) and into <file>.part on the drive
  2. sync, drop the page cache, read every .part back from the drive and
     hash it again
  3. the PC compares both hashes, then renames .part -> final name
FAT drives cap files at 4 GiB, so larger eMMC partitions are written as
2 GiB parts (<name>.000, .001, ...: `cat` / `copy /b` them back together).

The NAC mounts USB drives read-only; the drive is remounted read-write for
the backup and back to read-only afterwards. The backup goes into
nac-backup-<time>/ on the drive with manifest.json, SHA256SUMS and info.txt,
like a PC backup; giving the same folder again resumes.
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import PurePosixPath
from typing import Callable

from nac_manager.backup import (
    _INFO,
    CLEANUP,
    BackupCancelled,
    BackupError,
    BackupImage,
    BackupResult,
    Progress,
    _mb,
    discover,
)
from nac_manager.nac_ssh import NacSsh
from nac_manager.shell.quoting import shell_quote

FAT_FILE_MAX = 4 * 1024**3 - 1
PART_MIB = 2048  # size of the parts a too-large image is split into
_JOB = "/tmp/.nacbk-job.sh"
_STATUS = "/tmp/.nacbk-status"
_LOG = "/tmp/.nacbk-job.log"
_FIFO = "/tmp/.nacbk-fifo"
POLL_SECONDS = 1.0


@dataclass
class UsbDrive:
    device: str
    mount: str
    fstype: str
    read_only: bool
    free: int = 0  # bytes

    @property
    def is_fat(self) -> bool:
        return self.fstype in ("vfat", "msdos", "fat", "exfat")


def _unescape_mount(path: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), path)


def parse_usb_mounts(mounts: str) -> list[UsbDrive]:
    drives = []
    for line in mounts.splitlines():
        parts = line.split()
        if len(parts) >= 4 and re.match(r"/dev/sd[a-z]+\d*$", parts[0]):
            drives.append(UsbDrive(parts[0], _unescape_mount(parts[1]), parts[2],
                                   "ro" in parts[3].split(",")))
    return drives


def parse_df_free(df_output: str) -> int:
    """Available bytes from `df -k` output (busybox may wrap long lines)."""
    tokens = " ".join(df_output.splitlines()[1:]).split()
    for i, tok in enumerate(tokens):
        if tok.endswith("%") and i > 0 and tokens[i - 1].isdigit():
            return int(tokens[i - 1]) * 1024
    return 0


def find_usb_drives(ssh: NacSsh) -> list[UsbDrive]:
    drives = parse_usb_mounts(ssh.run_text("cat /proc/mounts"))
    for d in drives:
        d.free = parse_df_free(ssh.run_text(f"df -k {shell_quote(d.mount)}"))
    return drives


def pick_drive(drives: list[UsbDrive], mount: str | None = None) -> UsbDrive:
    if not drives:
        raise BackupError("No USB drive is mounted on the NAC (plug one in and wait a few seconds)")
    if mount:
        for d in drives:
            if d.mount == mount or d.device == mount:
                return d
        raise BackupError(f"USB drive {mount} not found; mounted: {', '.join(d.mount for d in drives)}")
    return max(drives, key=lambda d: d.free)


# --- What to write ---------------------------------------------------------------

def image_parts(image: BackupImage, drive: UsbDrive) -> list[tuple[str, str]]:
    """(file name, NAC read command) for each file the image is stored in."""
    if not drive.is_fat or image.size <= FAT_FILE_MAX:
        return [(image.filename, image.read_cmd)]
    if not image.block_device:
        raise BackupError(f"{image.name} is larger than 4 GiB and can't be split on a FAT drive")
    part = PART_MIB * 1024 * 1024
    count = -(-image.size // part)
    return [(f"{image.filename}.{i:03d}",
             f"dd if={image.device} bs=1M skip={i * PART_MIB} count={PART_MIB} 2>/dev/null")
            for i in range(count)]


def job_script(folder: str, parts: list[tuple[str, str]]) -> str:
    """Shell script that copies and verifies one image (see module doc)."""
    d = shell_quote(folder)
    lines = [
        "#!/bin/sh",
        f"cd {d} || exit 91",
        f"rm -f {_STATUS} {_STATUS}.tmp; : > {_STATUS}.tmp",
    ]
    for name, read_cmd in parts:
        q = shell_quote(name + ".part")
        lines += [
            f"rm -f {_FIFO}; mkfifo {_FIFO} || exit 90",
            f"sha256sum < {_FIFO} > {_FIFO}.sha &",
            f"{{ {read_cmd}; echo $? > {_FIFO}.rc; }} | tee {_FIFO} > {q}",
            "wait",
            f'echo "PART {name} $(cat {_FIFO}.rc) $(cut -d" " -f1 {_FIFO}.sha)" >> {_STATUS}.tmp',
        ]
    lines += ["sync", "echo 3 > /proc/sys/vm/drop_caches"]
    for name, _ in parts:
        q = shell_quote(name + ".part")
        lines.append(f'echo "CHECK {name} $(sha256sum < {q} | cut -d" " -f1) '
                     f'$(ls -ln {q} | awk \'{{print $5}}\')" >> {_STATUS}.tmp')
    lines += [f"rm -f {_FIFO} {_FIFO}.sha {_FIFO}.rc", f"mv {_STATUS}.tmp {_STATUS}"]
    return "\n".join(lines) + "\n"


def parse_status(text: str) -> dict[str, dict]:
    parts: dict[str, dict] = {}
    for line in text.splitlines():
        f = line.split()
        if len(f) >= 3 and f[0] == "PART":
            parts.setdefault(f[1], {})["rc"] = int(f[2]) if f[2].lstrip("-").isdigit() else -1
            parts[f[1]]["stream_sha"] = f[3] if len(f) > 3 else ""
        elif len(f) >= 3 and f[0] == "CHECK":
            parts.setdefault(f[1], {})["check_sha"] = f[2]
            parts[f[1]]["size"] = int(f[3]) if len(f) > 3 and f[3].isdigit() else 0
    return parts


def verify_parts(image: BackupImage, names: list[str], status: dict[str, dict]) -> list[dict]:
    out = []
    for name in names:
        s = status.get(name)
        if not s or "check_sha" not in s:
            raise BackupError(f"{image.name}: no result for {name}")
        if s.get("rc") != 0:
            raise BackupError(f"{image.name}: reading on the NAC failed (exit {s.get('rc')})")
        if not s["check_sha"] or s.get("stream_sha") != s["check_sha"]:
            raise BackupError(f"{image.name}: {name} on the USB drive doesn't match what was read "
                              f"(read {s.get('stream_sha') or 'none'}, drive {s['check_sha'] or 'unreadable'})"
                              " - the drive may have disconnected (see dmesg)")
        out.append({"file": name, "size": s["size"], "sha256": s["check_sha"]})
    return out


# --- Running ----------------------------------------------------------------------

def _poll_command(folder: str, pid: str) -> str:
    return (f"if [ -f {_STATUS} ]; then echo @@done; cat {_STATUS}; "
            f"elif kill -0 {pid} 2>/dev/null; then echo @@alive; "
            f"else echo @@dead; tail -5 {_LOG} 2>/dev/null; fi; "
            f"ls -ln {shell_quote(folder)} 2>/dev/null | awk '/\\.part$/ {{s+=$5}} END {{print \"@@bytes\", s+0}}'")


def copy_image(ssh: NacSsh, image: BackupImage, folder: str, parts: list[tuple[str, str]],
               on_bytes: Callable[[int, bool], None] | None = None,
               cancel: threading.Event | None = None) -> list[dict]:
    """Run the job for one image on the NAC; returns the verified parts."""
    ssh.run_text(f"cat > {_JOB}", job_script(folder, parts).encode())
    pid = ssh.run_text(f"rm -f {_STATUS}; setsid sh {_JOB} > {_LOG} 2>&1 < /dev/null & echo $!").strip()
    if not pid.isdigit():
        raise BackupError(f"Could not start the copy job on the NAC: {pid}")
    try:
        while True:
            if cancel is not None and cancel.is_set():
                raise BackupCancelled("Backup stopped")
            time.sleep(POLL_SECONDS)
            out = ssh.run_text(_poll_command(folder, pid))
            m = re.search(r"@@bytes (\d+)", out)
            written = int(m[1]) if m else 0
            state = "done" if "@@done" in out else ("alive" if "@@alive" in out else "dead")
            if on_bytes:
                on_bytes(written, state == "alive" and written >= image.size)
            if state == "done":
                status = parse_status(out.split("@@done", 1)[1])
                return verify_parts(image, [n for n, _ in parts], status)
            if state == "dead":
                log = out.split("@@dead", 1)[1].split("@@bytes")[0].strip()
                raise BackupError(f"{image.name}: the copy job on the NAC stopped"
                                  + (f": {log}" if log else "") + " - the USB drive may have disconnected (see dmesg)")
    except BaseException:
        try:
            ssh.run_text(CLEANUP + f"; rm -f {shell_quote(folder)}/*.part")
        except Exception:
            pass
        raise


def run_usb_backup(ssh: NacSsh, groups: list[str] | tuple[str, ...], mount: str | None = None,
                   folder_name: str | None = None,
                   progress: Callable[[Progress], None] | None = None,
                   log: Callable[[str], None] | None = None,
                   cancel: threading.Event | None = None) -> BackupResult:
    log = log or (lambda _msg: None)
    images = [i for i in discover(ssh) if i.group in groups]  # also cleans up old jobs
    if not images:
        raise BackupError(f"Nothing to back up for groups: {', '.join(groups)}")
    drive = pick_drive(find_usb_drives(ssh), mount)
    folder_name = folder_name or f"nac-backup-{datetime.now():%Y%m%d-%H%M%S}"
    if "/" in folder_name.strip("/") or folder_name in (".", ".."):
        raise BackupError("Give the backup folder as a plain name on the USB drive")
    folder = str(PurePosixPath(drive.mount) / folder_name.strip("/"))
    qf = shell_quote(folder)
    plans = [(img, image_parts(img, drive)) for img in images]

    remounted = False
    if drive.read_only:
        log(f"Remounting {drive.mount} ({drive.device}, {drive.fstype}) read-write")
        ssh.run_text(f"mount -o remount,rw {shell_quote(drive.mount)}")
        remounted = True
    try:
        ssh.run_text(f"mkdir -p {qf}")
        manifest_text = ssh.run_text(f"cat {qf}/manifest.json 2>/dev/null; true").strip()
        manifest = json.loads(manifest_text) if manifest_text else {
            "created": datetime.now().isoformat(timespec="seconds"), "host": ssh.target,
            "target": f"USB {drive.device} on the NAC", "images": {}}
        done_images: dict[str, dict] = manifest["images"]
        ssh.run_text(f"{{ {_INFO}; }} > {qf}/info.txt")
        existing = _file_sizes(ssh, folder)
        todo = [(img, parts) for img, parts in plans if not _already_done(img, done_images, existing)]
        result = BackupResult(PurePosixPath(folder),  # type: ignore[arg-type]
                              skipped=[img.filename for img, _ in plans if all(img is not t for t, _ in todo)])
        for name in result.skipped:
            log(f"{name}: already in this backup, skipped")
        need = sum(img.size for img, _ in todo)
        if need > drive.free:
            raise BackupError(f"Not enough space on the USB drive: need {_mb(need)}, free {_mb(drive.free)}")

        total, done_before, started = need, 0, time.monotonic()
        for index, (image, parts) in enumerate(todo, 1):
            warn = "  (mounted read-write: the copy may be inconsistent)" if image.mounted_rw else ""
            split = f" in {len(parts)} parts" if len(parts) > 1 else ""
            log(f"{index}/{len(todo)} {image.name}  {_mb(image.size)}{split}{warn}")
            img_start = time.monotonic()

            def on_bytes(n: int, verifying: bool, image=image, index=index, img_start=img_start) -> None:
                if progress:
                    rate = n / max(time.monotonic() - img_start, 1e-3)
                    p = Progress(image, index, len(todo), min(n, image.size), done_before + min(n, image.size),
                                 total, rate)
                    p.verifying = verifying  # type: ignore[attr-defined]
                    progress(p)

            verified = copy_image(ssh, image, folder, parts, on_bytes, cancel)
            ssh.run_text(f"cd {qf} && " + " && ".join(
                f"mv {shell_quote(p['file'] + '.part')} {shell_quote(p['file'])}" for p in verified))
            seconds = time.monotonic() - img_start
            size = sum(p["size"] for p in verified)
            done_before += size
            total += size - image.size
            entry = {k: v for k, v in asdict(image).items() if k not in ("filename", "block_device")}
            entry.update(size=size, seconds=round(seconds, 1))
            if len(verified) == 1:
                entry["sha256"] = verified[0]["sha256"]
            else:
                entry["parts"] = verified
            done_images[image.filename] = entry
            _write_manifest(ssh, folder, manifest)
            result.saved.append(image.filename)
            log(f"   saved {image.filename}{split}  {_mb(size)} in {seconds:.0f}s, "
                "SHA-256 verified (read back from the drive)")
        result.total_bytes = done_before
        result.seconds = time.monotonic() - started
        return result
    finally:
        if remounted:
            try:
                ssh.run_text(f"sync; mount -o remount,ro {shell_quote(drive.mount)}")
                log(f"{drive.mount} is read-only again")
            except Exception as e:  # e.g. the drive went away
                log(f"Could not remount {drive.mount} read-only: {e}")


def _file_sizes(ssh: NacSsh, folder: str) -> dict[str, int]:
    out = ssh.run_text(f"ls -ln {shell_quote(folder)} 2>/dev/null | awk '{{print $5, $NF}}'")
    sizes = {}
    for line in out.splitlines():
        size, _, name = line.partition(" ")
        if size.isdigit():
            sizes[name] = int(size)
    return sizes


def _already_done(image: BackupImage, done: dict[str, dict], existing: dict[str, int]) -> bool:
    entry = done.get(image.filename)
    if not entry:
        return False
    files = entry.get("parts") or [{"file": image.filename, "size": entry["size"]}]
    return all(existing.get(p["file"]) == p["size"] for p in files)


def _write_manifest(ssh: NacSsh, folder: str, manifest: dict) -> None:
    qf = shell_quote(folder)
    ssh.run_text(f"cat > {qf}/manifest.json", json.dumps(manifest, indent=2).encode())
    lines = []
    for name, info in sorted(manifest["images"].items()):
        for p in info.get("parts") or [{"file": name, "sha256": info["sha256"]}]:
            lines.append(f"{p['sha256']} *{p['file']}")
    ssh.run_text(f"cat > {qf}/SHA256SUMS", ("\n".join(lines) + "\n").encode())
