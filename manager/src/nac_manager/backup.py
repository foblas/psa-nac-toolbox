"""Back up the NAC's flash (raw NAND, UBI volumes, eMMC) to this PC over SSH.

What the NAC has (i.MX6 NAC, firmware 2x.x):
  * raw NAND:  mtd0 "nba", mtd1 "oops", mtd2 "ubi" (~1 GB). Read with
    `nanddump --bb=padbad`, so bad blocks become 0xFF and offsets stay right.
  * UBI volumes inside mtd2 (rootfs ubi0_51, rw data ubi0_60, ...), also
    saved one by one: those images can be mounted / unpacked directly.
  * eMMC mmcblk1: boot0/boot1, the area before p1 (partition table,
    possibly a boot loader), p1..p4. p4 holds the navigation maps (~24 GB).

Each image is read once on the NAC and piped through `tee` into sha256sum
(via a FIFO in /tmp) and `gzip -1` into SSH. The PC decompresses, writes and
hashes the stream; the image only counts when both hashes match. The link is
~2 MB/s, so gzip roughly doubles the speed of mostly empty flash.

Output: backups/nac-<timestamp>/ with one file per image, manifest.json,
SHA256SUMS and info.txt (the NAC's partition tables, mounts, versions).
Running again with the same --out resumes: images already in the manifest
are skipped.

    python -m nac_manager.backup --list
    python -m nac_manager.backup                       # default groups
    python -m nac_manager.backup --group emmc-p2 --out backups/nac-...
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import threading
import time
import zlib
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from nac_manager.bundle import home
from nac_manager.nac_ssh import DEFAULT_HOST, DEFAULT_PORT, NacSsh, SshError

DEFAULT_BACKUP_DIR = home() / "backups"
DEFAULT_GROUPS = ("nand", "ubi", "emmc-boot")
GROUP_LABELS = {
    "nand": "Raw NAND partitions (mtd)",
    "ubi": "UBI volumes, one image each",
    "emmc-boot": "eMMC boot areas, partition table area and p1",
}
_FIFO = "/tmp/.nacbk"

# Stops a backup pipeline left running on the NAC: busybox tee ignores the
# broken pipe when the PC side goes away and would keep the reader going.
# Killing the shells and tee (their command lines name the FIFO) ends the
# reader with SIGPIPE.
CLEANUP = (
    "for p in /proc/[0-9]*; do n=${p#/proc/}; [ $n = $$ ] && continue; "
    "grep -q " + _FIFO.rsplit("/", 1)[1] + " $p/cmdline 2>/dev/null && kill $n 2>/dev/null; done; "
    "rm -f " + _FIFO + "*; true"
)
# Raw NAND partitions up to this size also get a dump without ECC and with
# the OOB area: the i.MX boot ROM's structures at the start of the boot
# partition use their own ECC layout and read back as "uncorrectable".
RAW_OOB_MAX = 64 * 1024 * 1024

_DISCOVER = (
    CLEANUP + "; "
    "echo @@mtd; cat /proc/mtd; "
    "echo @@mtdgeo; for m in /sys/class/mtd/mtd*; do [ -f $m/oobsize ] && "
    'echo "${m##*/} $(cat $m/writesize) $(cat $m/oobsize)"; done; '
    "echo @@ubi; for v in /sys/class/ubi/ubi*_*; do [ -d $v ] && "
    'echo "${v##*/} $(cat $v/data_bytes) $(cat $v/name)"; done; '
    "echo @@blk; for d in /sys/block/mmcblk*; do [ -d $d ] || continue; n=${d##*/}; "
    'echo "$n disk 0 $(cat $d/size)"; for p in $d/${n}p*; do [ -d $p ] && '
    'echo "${p##*/} part $(cat $p/start) $(cat $p/size)"; done; done; '
    "echo @@mounts; cat /proc/mounts"
)
_INFO = (
    "echo '## os-release'; cat /etc/os-release; echo; echo '## uname'; uname -a; "
    "echo; echo '## cmdline'; cat /proc/cmdline; echo; echo '## mtd'; cat /proc/mtd; "
    "echo; echo '## partitions'; cat /proc/partitions; echo; echo '## ubi volumes'; "
    'for v in /sys/class/ubi/ubi*_*; do [ -d $v ] && echo "${v##*/} name=$(cat $v/name) '
    'type=$(cat $v/type) data_bytes=$(cat $v/data_bytes) reserved_ebs=$(cat $v/reserved_ebs)"; done; '
    "echo; echo '## mounts'; cat /proc/mounts; echo; echo '## df'; df"
)


class BackupError(SshError):
    pass


class BackupCancelled(BackupError):
    pass


@dataclass
class BackupImage:
    group: str
    device: str  # e.g. /dev/mtd0
    name: str  # label shown to the user
    size: int  # bytes expected
    read_cmd: str  # NAC command writing the raw image to stdout
    filename: str
    mounted_rw: bool = False
    block_device: bool = False  # readable in pieces with dd skip/count


@dataclass
class Progress:
    image: BackupImage
    index: int  # 1-based
    count: int
    image_done: int
    done: int  # all images, bytes of raw data
    total: int
    rate: float  # bytes/s over the current image

    @property
    def eta(self) -> float:
        return (self.total - self.done) / self.rate if self.rate > 0 else 0.0


@dataclass
class BackupResult:
    folder: Path
    saved: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    total_bytes: int = 0
    seconds: float = 0.0


# --- Discovery ----------------------------------------------------------------

def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("_") or "x"


def _sections(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        if line.startswith("@@"):
            current = out.setdefault(line[2:].strip(), [])
        elif current is not None and line.strip():
            current.append(line)
    return out


def parse_images(text: str) -> list[BackupImage]:
    """Build the list of images from the output of the discovery command."""
    sec = _sections(text)
    rw_mounted = set()
    for line in sec.get("mounts", []):
        parts = line.split()
        if len(parts) >= 4 and "rw" in parts[3].split(","):
            rw_mounted.add(parts[0].rsplit("/", 1)[-1])

    geometry = {}
    for line in sec.get("mtdgeo", []):
        parts = line.split()
        if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
            geometry[parts[0]] = (int(parts[1]), int(parts[2]))

    images: list[BackupImage] = []
    for line in sec.get("mtd", []):
        m = re.match(r'(mtd\d+):\s+([0-9a-fA-F]+)\s+[0-9a-fA-F]+\s+"([^"]*)"', line)
        if m:
            dev, size, label = m[1], int(m[2], 16), m[3]
            images.append(BackupImage("nand", f"/dev/{dev}", f"{dev} {label}", size,
                                      f"nanddump -q --bb=padbad /dev/{dev}", f"{dev}-{_safe(label)}.bin"))
            page, oob = geometry.get(dev, (0, 0))
            if page and size <= RAW_OOB_MAX:
                images.append(BackupImage(
                    "nand", f"/dev/{dev}", f"{dev} {label} (raw: no ECC, with OOB)",
                    size // page * (page + oob), f"nanddump -q -n -o --bb=dumpbad /dev/{dev}",
                    f"{dev}-{_safe(label)}.raw-oob.bin"))
    for line in sec.get("ubi", []):
        parts = line.split(maxsplit=2)
        if len(parts) == 3 and parts[1].isdigit():
            dev, size, label = parts[0], int(parts[1]), parts[2]
            images.append(BackupImage("ubi", f"/dev/{dev}", f"{dev} {label}", size,
                                      f"cat /dev/{dev}", f"{dev}-{_safe(label)}.img", dev in rw_mounted))

    disks: dict[str, list[tuple[str, int, int]]] = {}
    for line in sec.get("blk", []):
        parts = line.split()
        if len(parts) != 4 or not (parts[2].isdigit() and parts[3].isdigit()):
            continue
        name, kind, start, sectors = parts[0], parts[1], int(parts[2]), int(parts[3])
        if kind == "disk":
            disks.setdefault(name, [])
        else:
            disks.setdefault(re.sub(r"p\d+$", "", name), []).append((name, start, sectors))
    for disk, parts_ in disks.items():
        if "rpmb" in disk:
            continue  # replay-protected area: not readable as a block device
        if re.search(r"boot\d+$", disk):
            size = _disk_size(sec, disk)
            if size:
                images.append(BackupImage("emmc-boot", f"/dev/{disk}", disk, size,
                                          f"dd if=/dev/{disk} bs=1M 2>/dev/null", f"{disk}.bin",
                                          block_device=True))
            continue
        parts_.sort(key=lambda p: p[1])
        if parts_ and parts_[0][1] > 0:
            start = parts_[0][1]
            images.append(BackupImage(
                "emmc-boot", f"/dev/{disk}", f"{disk} header (before {parts_[0][0]})", start * 512,
                f"dd if=/dev/{disk} bs=512 count={start} 2>/dev/null", f"{disk}-header.bin"))
        for name, _, sectors in parts_:
            num = re.search(r"p(\d+)$", name)[1]  # type: ignore[index]
            group = "emmc-boot" if num == "1" else f"emmc-p{num}"
            images.append(BackupImage(group, f"/dev/{name}", name, sectors * 512,
                                      f"dd if=/dev/{name} bs=1M 2>/dev/null", f"{name}.img",
                                      name in rw_mounted, block_device=True))
    return images


def _disk_size(sec: dict[str, list[str]], disk: str) -> int:
    for line in sec.get("blk", []):
        parts = line.split()
        if len(parts) == 4 and parts[0] == disk and parts[1] == "disk":
            return int(parts[3]) * 512
    return 0


def discover(ssh: NacSsh) -> list[BackupImage]:
    images = parse_images(ssh.run_text(_DISCOVER))
    if not images:
        raise BackupError("No flash devices found on the NAC")
    return images


def group_sizes(images: list[BackupImage]) -> dict[str, int]:
    sizes: dict[str, int] = {}
    for img in images:
        sizes[img.group] = sizes.get(img.group, 0) + img.size
    return sizes


def group_label(group: str, images: list[BackupImage] | None = None) -> str:
    if group in GROUP_LABELS:
        return GROUP_LABELS[group]
    names = [i.name for i in images or [] if i.group == group]
    return f"eMMC {', '.join(names) or group}"


# --- Streaming one image -------------------------------------------------------

def stream_command(read_cmd: str) -> str:
    """NAC side: read once, hash and gzip in parallel, report on stderr."""
    f = _FIFO + "$$"
    return (
        f"f={f}; rm -f $f $f.sum; mkfifo $f || exit 90; "
        f"sha256sum < $f > $f.sum & "
        f'{{ {read_cmd}; echo "NACBK_RC=$?" >&2; }} | tee $f | gzip -1; '
        'wait; echo "NACBK_SHA=$(cut -d" " -f1 $f.sum)" >&2; rm -f $f $f.sum'
    )


def parse_markers(stderr: str) -> tuple[int | None, str, list[str]]:
    rc, sha, notes = None, "", []
    for line in stderr.splitlines():
        if line.startswith("NACBK_RC="):
            rc = int(line.split("=", 1)[1] or -1)
        elif line.startswith("NACBK_SHA="):
            sha = line.split("=", 1)[1].strip()
        elif line.strip():
            notes.append(line.strip())
    return rc, sha, notes


def fetch_image(ssh: NacSsh, image: BackupImage, dest: Path,
                on_bytes: Callable[[int], None] | None = None,
                cancel: threading.Event | None = None) -> tuple[str, int, list[str]]:
    """Stream one image into `dest`. Returns (sha256, size, NAC notes)."""
    part = dest.with_name(dest.name + ".part")
    proc = ssh.popen(stream_command(image.read_cmd))
    stderr_chunks: list[bytes] = []
    drain = threading.Thread(target=lambda: stderr_chunks.append(proc.stderr.read()), daemon=True)  # type: ignore[union-attr]
    drain.start()
    inflate = zlib.decompressobj(wbits=31)
    digest = hashlib.sha256()
    size = 0
    try:
        with open(part, "wb") as out:
            while True:
                if cancel is not None and cancel.is_set():
                    raise BackupCancelled("Backup stopped")
                chunk = proc.stdout.read1(1 << 20)  # type: ignore[union-attr]
                if not chunk:
                    break
                data = inflate.decompress(chunk)
                if data:
                    out.write(data)
                    digest.update(data)
                    size += len(data)
                    if on_bytes:
                        on_bytes(size)
            tail = inflate.flush()
            out.write(tail)
            digest.update(tail)
            size += len(tail)
        proc.wait(timeout=60)
        drain.join(timeout=10)
        stderr = b"".join(stderr_chunks).decode(errors="replace")
        rc, nac_sha, notes = parse_markers(stderr)
        if proc.returncode != 0 and rc is None:
            raise BackupError(f"{image.name}: ssh failed ({proc.returncode}): {stderr.strip()}")
        if not inflate.eof:
            raise BackupError(f"{image.name}: stream ended early ({size} bytes)")
        if rc not in (0, None):
            raise BackupError(f"{image.name}: reading on the NAC failed (exit {rc}): {'; '.join(notes)}")
        local_sha = digest.hexdigest()
        if nac_sha != local_sha:
            raise BackupError(f"{image.name}: SHA-256 mismatch (NAC {nac_sha or 'none'}, PC {local_sha})")
        part.replace(dest)
        return local_sha, size, notes
    except BaseException:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        part.unlink(missing_ok=True)
        try:
            ssh.run_text(CLEANUP)
        except Exception:  # best effort; the next run cleans up as well
            pass
        raise


# --- Whole backup -----------------------------------------------------------------

def run_backup(ssh: NacSsh, groups: list[str] | tuple[str, ...], out_dir: Path | None = None,
               progress: Callable[[Progress], None] | None = None,
               log: Callable[[str], None] | None = None,
               cancel: threading.Event | None = None) -> BackupResult:
    log = log or (lambda _msg: None)
    images = [i for i in discover(ssh) if i.group in groups]
    if not images:
        raise BackupError(f"Nothing to back up for groups: {', '.join(groups)}")
    folder = out_dir or DEFAULT_BACKUP_DIR / f"nac-{datetime.now():%Y%m%d-%H%M%S}"
    folder.mkdir(parents=True, exist_ok=True)
    manifest_path = folder / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {
        "created": datetime.now().isoformat(timespec="seconds"), "host": ssh.target, "images": {}}
    done_images: dict[str, dict] = manifest["images"]
    (folder / "info.txt").write_text(ssh.run_text(_INFO), encoding="utf-8")

    todo = [i for i in images
            if not (i.filename in done_images and (folder / i.filename).is_file()
                    and (folder / i.filename).stat().st_size == done_images[i.filename]["size"])]
    result = BackupResult(folder, skipped=[i.filename for i in images if i not in todo])
    need = sum(i.size for i in todo)
    free = shutil.disk_usage(folder).free
    if need > free:
        raise BackupError(f"Not enough disk space in {folder}: need {_mb(need)}, free {_mb(free)}")
    for name in result.skipped:
        log(f"{name}: already in this backup, skipped")

    total = need
    done_before = 0
    started = time.monotonic()
    for index, image in enumerate(todo, 1):
        warn = "  (mounted read-write: the copy may be inconsistent)" if image.mounted_rw else ""
        log(f"{index}/{len(todo)} {image.name}  {_mb(image.size)}{warn}")
        img_start = time.monotonic()
        last = 0.0

        def on_bytes(n: int, image=image, index=index, img_start=img_start) -> None:
            nonlocal last
            now = time.monotonic()
            if progress and (now - last >= 0.5 or n >= image.size):
                last = now
                rate = n / max(now - img_start, 1e-3)
                progress(Progress(image, index, len(todo), n, done_before + n, total, rate))

        sha, size, notes = fetch_image(ssh, image, folder / image.filename, on_bytes, cancel)
        seconds = time.monotonic() - img_start
        done_before += size
        total += size - image.size  # padbad dumps can differ slightly from the nominal size
        done_images[image.filename] = {
            **{k: v for k, v in asdict(image).items() if k not in ("filename", "read_cmd", "block_device")},
            "size": size, "sha256": sha, "seconds": round(seconds, 1), "nac_notes": notes,
            "read_cmd": image.read_cmd,
        }
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        _write_sums(folder, done_images)
        result.saved.append(image.filename)
        if notes:
            more = f" (+{len(notes) - 2} more, see manifest.json)" if len(notes) > 2 else ""
            note = f"  [NAC: {'; '.join(notes[:2])}{more}]"
        else:
            note = ""
        log(f"   saved {image.filename}  {_mb(size)} in {seconds:.0f}s, SHA-256 verified{note}")
    result.total_bytes = done_before
    result.seconds = time.monotonic() - started
    return result


def _write_sums(folder: Path, images: dict[str, dict]) -> None:
    lines = [f"{info['sha256']} *{name}" for name, info in sorted(images.items())]
    with open(folder / "SHA256SUMS", "w", encoding="utf-8", newline="\n") as f:  # sha256sum -c wants LF
        f.write("\n".join(lines) + "\n")


def _mb(n: float) -> str:
    return f"{n / 1e9:.2f} GB" if n >= 1e9 else f"{n / 1e6:.1f} MB"


def format_progress(p: Progress) -> str:
    pct = 100 * p.done / p.total if p.total else 100
    eta = time.strftime("%H:%M:%S", time.gmtime(p.eta)) if p.rate else "--:--:--"
    if getattr(p, "verifying", False):
        return f"{p.index}/{p.count} {p.image.name}: reading back from the USB drive to verify…"
    return (f"{p.index}/{p.count} {p.image.name}: {_mb(p.image_done)}/{_mb(p.image.size)}  "
            f"total {pct:.1f}%  {p.rate / 1e6:.1f} MB/s  ETA {eta}")


# --- CLI ------------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Back up the NAC's flash over SSH.")
    ap.add_argument("--host", default=DEFAULT_HOST)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--list", action="store_true", help="show what can be backed up and exit")
    ap.add_argument("--group", action="append", help=f"group to back up (repeatable; default {' '.join(DEFAULT_GROUPS)})")
    ap.add_argument("--all", action="store_true", help="every group, including the large eMMC partitions")
    ap.add_argument("--out", help="backup folder (an existing one is resumed); with --usb a "
                                   "folder name on the drive")
    ap.add_argument("--usb", nargs="?", const="", metavar="MOUNT",
                    help="write to the USB drive plugged into the NAC (faster) instead of this PC")
    args = ap.parse_args(argv)
    ssh = NacSsh(args.host, args.port)
    try:
        images = discover(ssh)
        sizes = group_sizes(images)
        if args.list:
            for group, size in sizes.items():
                mark = "*" if group in DEFAULT_GROUPS else " "
                print(f"{mark} {group:<10} {_mb(size):>10}  {group_label(group, images)}")
                for img in (i for i in images if i.group == group):
                    rw = "  (mounted rw)" if img.mounted_rw else ""
                    print(f"      {img.device:<22} {_mb(img.size):>10}  {img.name}{rw}")
            print("* = default")
            from nac_manager.backup_usb import find_usb_drives
            for d in find_usb_drives(ssh):
                print(f"USB drive: {d.mount} ({d.device}, {d.fstype}, {_mb(d.free)} free"
                      f"{', mounted read-only' if d.read_only else ''})")
            return 0
        groups = list(sizes) if args.all else (args.group or list(DEFAULT_GROUPS))
        unknown = [g for g in groups if g not in sizes]
        if unknown:
            print(f"error: unknown group(s): {', '.join(unknown)} (see --list)", file=sys.stderr)
            return 2
        show = dict(progress=lambda p: print("\r" + format_progress(p).ljust(110), end="",
                                             file=sys.stderr, flush=True),
                    log=lambda m: print("\r" + m.ljust(110), file=sys.stderr, flush=True))
        if args.usb is not None:
            from nac_manager.backup_usb import run_usb_backup
            result = run_usb_backup(ssh, groups, args.usb or None, args.out, **show)  # type: ignore[arg-type]
        else:
            result = run_backup(ssh, groups, Path(args.out) if args.out else None, **show)  # type: ignore[arg-type]
        print(f"\nBackup in {result.folder}: {len(result.saved)} saved, {len(result.skipped)} skipped, "
              f"{_mb(result.total_bytes)} in {result.seconds / 60:.1f} min")
        return 0
    except KeyboardInterrupt:
        print("\nStopped; run again with --out <folder> to resume.", file=sys.stderr)
        return 130
    except SshError as e:
        print(f"\nerror: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
