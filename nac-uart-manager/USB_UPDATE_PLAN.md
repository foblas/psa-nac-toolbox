# Updating the NAC programs from a USB stick

A plan written on 2026-11-27, to be built in a later session. Goal: a user
who isn't technical can update the programs on a rooted NAC (nac-appserver
and the rest) without SSH, the UART or a PC tool. Download one file, copy
it to a USB stick, plug the stick into the car.

## Why USB

- **Not through the bridge:** the programs are linked statically and are
  large (nac-appserver 530 KB, all five 1.8 MB, about 1 MB gzipped). The
  bridge's littlefs has about 1.1 MiB free next to the web app, and needs
  that room for the app to grow.
- **Not an upload page on the NAC:** the phone and the NAC would have to be
  on the same Wi-Fi, and the NAC would need an open port that accepts root
  programs. Both are harder for users and riskier.
- **Not a phone app:** separate Android and iOS builds and store releases,
  for what a stick already does.
- A stick needs no network, works on NACs with or without a bridge, and the
  package can be any size. Car owners already copy music to sticks.

## What the user does

1. Download `nac-update-<version>.tar.gz`.
2. Copy it to the top folder of a USB stick formatted **FAT32** (not exFAT,
   see below). Don't unpack or rename it.
3. With the car on, plug the stick into the NAC and wait about a minute.
4. Unplug it, and plug it into a PC: `nac-update-result.txt` on the stick
   says what happened ("Installed 13", or what went wrong).

Plugging the same stick in again does nothing: the version is already
installed. A stick with an older package installs the older version, which
is also how a bad update is undone.

## What the NAC knows already (firmware 42.01.72.32)

From the extract (`etc/udev/rules.d/50-mount-usb.rules`, `etc/busybox.links`):

- Sticks are mounted by udev at `/media/<volume UUID>` (labels are ignored),
  with `ro,nodev,nosuid,noexec`. Nothing is run from the stick, so `noexec`
  doesn't matter: the package is unpacked onto `/Data` first.
- **Only FAT16/FAT32 is mounted** (`ID_FS_TYPE!="vfat"` → skipped). Sticks
  over 32 GB often come formatted exFAT and won't show up at all: the user
  instructions must say FAT32.
- Unplugging runs `umount -l`, so a stick pulled out while being read makes
  the read fail, which stops the update before anything is replaced.
- BusyBox has `tar`, `gzip`/`gunzip`/`zcat` and `sha256sum`. Whether its
  `tar` takes `-z` isn't checked, so the updater uses `gzip -dc | tar -x`.
- `nac_manager/backup_usb.py` already remounts a stick read-write and back
  (`mount -o remount,rw|ro`), as the result file needs.

## The package

A gzipped tar laid out like `/Data/mnt-wt/custom/`:

```
VERSION                     one line, e.g. 13
bin/nac-appserver
bin/nac-urlpsa
bin/nac-topswipe
start.d/40-usbupdate.sh     the updater itself
start.d/60-appserver.sh
start.d/70-topswipe.sh
```

- **No manifest and no signature.** gzip's own CRC-32 catches a damaged
  copy: `gzip -t` fails, and nothing is installed.
- **Left out on purpose:** `etc/` (the user's settings, e.g.
  `topswipe.conf`; the programs keep their defaults when a file is
  missing), `www/` (nac-appserver keeps the app copy itself),
  `start.d/50-ssh.sh` and `ssh/` (SSH stays as the user set it up), and the
  bench tools `nac-liveview` and `nac-vucspy` (the manager copies those
  itself).
- Built by a new repo script, `tools/make_usb_update.py VERSION`, from the
  programs `build_nac.py` commits and the scripts in `nac_files/`: owner 0,
  mode 755 for `bin/` and `start.d/`, LF line endings checked, output
  `dist/nac-update-<VERSION>.tar.gz`.
- `VERSION` is a plain number that goes up by one. The updater compares it
  for "different", not "newer", so older packages install too.

## The updater: `start.d/40-usbupdate.sh`

A shell script, started at boot by `start.sh` like the others, looping every
5 s. It is separate from nac-appserver on purpose: a broken nac-appserver
can still be replaced from a stick.

Each round:

1. Look for `/media/*/nac-update-*.tar.gz`. Nothing → sleep.
2. A stick this loop already handled (its `/media/<UUID>`, kept until that
   folder disappears) → sleep. This stops it running every 5 s while the
   stick stays in.
3. More than one package on the stick → result "more than one
   nac-update file on the stick", stop.
4. `gzip -t` the file. Fails → result "the file is damaged, copy it
   again", stop.
5. Unpack into `/Data/mnt-wt/custom/.update/` (the same filesystem, so
   the moves below are renames). Read `VERSION`. Same as
   `/Data/mnt-wt/custom/VERSION` → result "13 is already installed", stop.
6. Move each file into place with `mv` (a rename: running programs keep
   their old file open, so no "Text file busy"). Keep the replaced file as
   `<name>.old`, overwriting an older `.old`.
7. Restart each service whose program or script changed: kill the PID in
   its pidfile (after checking `/proc/<pid>/cmdline`, as the start.d
   scripts do), then start its script in the background. The updater
   itself isn't restarted: `sh` keeps reading the old file it opened, and
   the new one runs from the next boot.
8. Write `VERSION` last. A power cut before this point leaves the version
   unrecorded, so plugging the stick in again installs it again.
9. Write the result: remount the stick read-write, write
   `nac-update-result.txt` (time, old and new version, each file, each
   restart, or the error), `sync`, remount read-only. Also appended to
   `/Data/mnt-wt/custom/update.log`.
10. Remove `.update/`.

Paths come from variables (`MEDIA=/media`, `CUSTOM=/Data/mnt-wt/custom`),
so the script can be tested on the build VM with folders standing in for
the stick and `/Data`.

## Getting the updater onto a NAC the first time

It needs the boot hook and `start.sh`, which come with permanent SSH
(Tasks → Enable SSH access, Keep after reboot). After that the manager's
App service and Swipe volume installs copy `40-usbupdate.sh` too, or there
is a Task of its own ("USB updates: install"). Rooting a NAC still needs
the UART once; this plan covers the updates after that.

## Steps

1. `40-usbupdate.sh` and its tests on the build VM (`make test`): a new
   package, the same version, an older version, a cut-off file, two
   packages, a stick removed while unpacking (the file disappears), a
   service restarted, the updater replacing itself, a power cut between
   moves (kill the script there, run it again).
2. `tools/make_usb_update.py` and a test that the tar has the right paths,
   modes and LF scripts.
3. Install it with the manager (step above), and add it to
   `tests/test_nac_src.py`'s checks like the other `nac_files`.
4. Bench test on the NAC with a real FAT32 stick: each case from step 1
   that can be done by hand; check that the HMI's own USB media handling
   (it may switch to the USB source) isn't disturbed; check an exFAT stick
   is simply ignored.
5. User instructions: a short page for the release (download, FAT32, copy,
   plug in, read the result file).

## Trade-offs taken

- **No signature:** anyone who can plug a stick into the car can install
  programs that run as root on the NAC. That is physical access to the
  cabin. If that ever matters, a confirmation tap on the screen (through
  nac-appserver and the web app) is the cheaper fix, a signature the
  stronger one.
- **No automatic rollback:** the previous files stay as `.old`, and an
  older package on a stick puts the old version back.
- **Feedback only on the stick:** the user has to look at the result file
  on a PC.

## Later

- A notice on the NAC's screen: nac-appserver can bring Connected Apps to
  the front over D-Bus (`sltShowPortalBrowserScreen`, see
  `nac_src/HMI_SLOTS.md`) and the web app it serves shows the result (and,
  if wanted, an Install button before anything is replaced).
- The web app's Setup shows the installed `VERSION`.

## Open questions

- Should a package install a program the user never installed or removed
  (e.g. nac-topswipe)? Simplest: the package installs everything in it.
  Alternative: update only programs whose start.d script is already there.
- Does the NAC stay awake long enough after the engine stops to finish?
  The update takes seconds, but the instructions say "car on".
- Does the HMI react to a stick with no media on it (a "no playable files"
  message)? Harmless, but worth knowing for the instructions.
