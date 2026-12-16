# Installing, updating and removing NAC apps from a USB stick

A plan written on 2026-11-27, to be built in a later session. Goal: a user
who isn't technical can install, update and remove the programs on a rooted
NAC (nac-appserver and the rest) without SSH, the UART or a PC tool.
Download a file, copy it to a USB stick, plug the stick into the car.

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

1. Download the file for what they want:
   - install or update an app: `nac-update-<app>-<version>.tar.gz`, e.g.
     `nac-update-appserver-13.tar.gz`;
   - remove an app: `nac-remove-<app>.txt`, e.g. `nac-remove-topswipe.txt`;
   - remove every app: `nac-remove-all.txt`.
2. Copy it to the top folder of a USB stick formatted **FAT32** (not exFAT,
   see below). Don't unpack or rename it. Several files on one stick are
   fine (one per app).
3. With the car on, plug the stick into the NAC and wait about a minute.
4. Unplug it, and plug it into a PC: `nac-update-result.txt` on the stick
   says what happened, one line per file ("appserver: installed 13",
   "topswipe: removed", or what went wrong).

Plugging the same stick in again does nothing: those versions are already
installed, or those apps already removed. A stick with an older package
installs the older version, which is also how a bad update is undone. (Since
2026-12-16 a whole release needs `nac-allow-older.txt` for that.)

## What the NAC knows already (firmware 42.01.72.32)

From the extract (`etc/udev/rules.d/50-mount-usb.rules`, `etc/busybox.links`):

- Sticks are mounted by udev at `/media/<volume UUID>` (labels are ignored),
  with `ro,nodev,nosuid,noexec`. Nothing is run from the stick, so `noexec`
  doesn't matter: the package is unpacked onto `/Data` first.
- **Only FAT16/FAT32 is mounted** (`ID_FS_TYPE!="vfat"` → skipped). Sticks
  over 32 GB often come formatted exFAT and won't show up at all: the user
  instructions must say FAT32.
- Unplugging runs `umount -l`, so a stick pulled out while being read makes
  the read fail, which stops the install before anything is replaced.
- BusyBox has `tar`, `gzip`/`gunzip`/`zcat` and `sha256sum`. Whether its
  `tar` takes `-z` isn't checked, so the updater uses `gzip -dc | tar -x`.
- `nac_manager/backup_usb.py` already remounts a stick read-write and back
  (`mount -o remount,rw|ro`), as the result file needs.

## Apps and packages

An **app** is a name (`appserver`, `topswipe`, `usbupdate`) and the files it
puts under `/Data/mnt-wt/custom/`. **One package = one app.** Today's
programs become:

| App | Files |
|---|---|
| `usbupdate` | `start.d/40-usbupdate.sh` (the updater itself) |
| `appserver` | `bin/nac-appserver`, `bin/nac-urlpsa`, `start.d/60-appserver.sh` |
| `topswipe` | `bin/nac-topswipe`, `start.d/70-topswipe.sh`, `etc/topswipe.conf` (default), `share/topswipe/settings` (for the NAC settings page) |
| `aanav` | `bin/libnac-aanav.so`, `bin/nac-aanavmon`, `start.d/65-aanav.sh`, `etc/aanav.conf` (default) |

The bench tools (`nac-liveview`, `nac-vucspy`) aren't apps: the manager
copies them itself. SSH (`50-ssh.sh`, `ssh/`) isn't one either: it stays as
the manager set it up.

A package is a gzipped tar laid out like `/Data/mnt-wt/custom/`, plus a few
files at its top:

```
APP           one line: the app's name, e.g. appserver
VERSION       one line: a number that goes up by one, e.g. 13
bin/...       programs
start.d/...   its start-up script(s)
etc/...       default settings, written only if the file isn't there yet
install.sh    optional: run once after the files are in place
remove.sh     optional: undoes what install.sh did, kept for removal
```

- **No manifest and no signature.** gzip's own CRC-32 catches a damaged
  copy: `gzip -t` fails, and nothing is installed.
- `VERSION` is compared for "different", not "newer", so older packages
  install too.
- `etc/` files are never overwritten: the user's settings survive updates.
  An app's programs keep working with an older settings file (missing keys
  get their defaults), as `topswipe.conf` already does.
- `install.sh` is for apps that need more than files in place, e.g. writing
  a key in `WebBrowser.ini`. It runs as root with `CUSTOM` set, and must be
  safe to run twice (a power cut, a retry). `remove.sh` undoes it.
- Built by a new repo script, `tools/make_usb_update.py APP VERSION`, from
  the programs `build_nac.py` commits and the scripts in `payload/`, with
  a small table of which files belong to which app: owner 0, mode 755 for
  `bin/`, `start.d/` and the two scripts, LF line endings checked, output
  `dist/nac-update-<APP>-<VERSION>.tar.gz`. The remove files are one line of
  text each, made by the same script.

### What the NAC remembers

The updater keeps one folder per installed app:

```
/Data/mnt-wt/custom/apps/<app>/VERSION     the installed version
/Data/mnt-wt/custom/apps/<app>/FILES       every file it installed, one path per line
/Data/mnt-wt/custom/apps/<app>/remove.sh   the package's remove.sh, if it had one
```

`FILES` is what removal works from, so a remove file needs no list of its
own and works without the package. The manager's own installs (Tasks → App
service: install, Swipe volume: install) write the same folder, so an app
installed either way can be updated or removed either way.

## The updater: `start.d/40-usbupdate.sh`

A shell script, started at boot by `start.sh` like the others, looping every
5 s. It is separate from nac-appserver on purpose: a broken nac-appserver
can still be replaced from a stick.

Each round:

1. Look for `/media/*/nac-update-*.tar.gz` and `/media/*/nac-remove-*.txt`.
   Nothing → sleep.
2. A stick already handled (its `/media/<UUID>`, mount ID and USB device
   number in `/tmp/nac-usbupdate.handled`, kept until that folder
   disappears or is a new mount) → sleep. This stops it running every 5 s
   while the stick stays in, and a quick replug still counts.
3. Handle each file in name order (removals first, then installs; the
   `usbupdate` package last), then write the result file (below). One
   file's error doesn't stop the others.

Stopping and starting an app's services works the same everywhere: a
process belongs to an app if `/proc/<pid>/exe` is one of the app's `bin/`
files (or that path with ` (deleted)`, for a program whose file was just
replaced). Stop = `kill`, wait up to 5 s, then `kill -9`. Start = run each
of the app's `start.d` scripts in the background, as `start.sh` does. So
the updater needs no pidfile names, and the start.d scripts stay as they
are.

### Installing or updating an app

1. `gzip -t` the file. Fails → "the file is damaged, copy it again".
2. Unpack into `/Data/mnt-wt/custom/.update/` (the same filesystem, so the
   moves below are renames). Read `APP` and `VERSION`; a missing or odd one
   → "not a NAC update file".
3. Same version as `apps/<app>/VERSION` → "13 is already installed".
4. Two packages for the same app on one stick → "two files for appserver",
   neither installed.
5. A file another app has in its `FILES` → "bin/x belongs to topswipe",
   not installed.
6. Stop the app's running programs (an update; a new app has none).
7. Move each file into place with `mv` (a rename: a program still running
   keeps its old file open, so no "Text file busy"). Keep a replaced file
   as `<name>.old`, overwriting an older `.old`. `etc/` files only where
   none exists.
8. Files the old version had (its `FILES`) and the new one doesn't are
   deleted, so an update can drop a program.
9. Run `install.sh` if the package has one. Fails → "install.sh failed",
   the version isn't recorded (so plugging the stick in again retries), go
   on with the next file.
10. Write `apps/<app>/FILES`, copy `remove.sh`, write `apps/<app>/VERSION`
    last. A power cut before this point leaves the version unrecorded, so
    plugging the stick in again installs it again.
11. Start the app's services.
12. Remove `.update/`.

The updater's own package (`usbupdate`) is installed differently: see
"The updater updating itself" below.

### The updater updating itself

The `usbupdate` package is handled last, after every other file on the
stick, and the old updater writes the result file (its line included)
before handing over. The new version runs at once instead of at the next
boot (a NAC may mostly sleep and seldom boot).

1. **Check it before installing:** `sh -n` on the new `40-usbupdate.sh`
   (checks the syntax, runs nothing). Fails → "the new updater is damaged",
   nothing installed.
2. **Install it like any app** (steps 1–10 above): the new script replaces
   the old one with `mv`. This is safe while the old one runs: `sh` reads
   its script a bit at a time, but from the file it opened, which a rename
   leaves untouched. Never overwrite the running script in place (`cp`,
   `cat >`): `sh` would carry on in the middle of the new text. The
   manager's upload also writes a temporary file and renames it.
3. **Self-test:** run the new script with `--selftest`. It checks what it
   needs (the BusyBox tools it calls, `CUSTOM` writable, the `apps/` records
   readable) and exits 0 or prints what's wrong. Fails → move
   `40-usbupdate.sh.old` back, record the old version again, report "the
   new updater failed its self-test, kept <old version>", and carry on with
   the old one. This is a rollback for the updater only: it is the one app
   whose mistake would lock out USB updates (a broken updater can't fix
   itself from a stick; SSH or the manager would be needed).
4. **Hand over:** `exec sh` on the new script. The one thing the loop
   remembers, which sticks it has already handled, is kept in
   `/tmp/nac-usbupdate.handled` (one `/media/<UUID>|<mount ID> <USB device
   number>` per line, cleared when the folder disappears or is a new mount;
   a line with the path alone, from an older updater, counts as the current
   mount), so the new version doesn't handle the same stick again. The result file already says which updater version is now
   running.

**Compatibility:** a new updater must read the `apps/<app>/` records an
older one wrote. Keep that format as it is; if it ever has to change, add
`/Data/mnt-wt/custom/apps/FORMAT` (a number, missing = 1) and have the new
updater convert older records when it starts.

### Removing an app

For `nac-remove-<app>.txt` (the file's content is ignored, only its name
counts):

1. No `apps/<app>/` → "topswipe isn't installed".
2. `usbupdate` → refused: "the USB updater can't remove itself" (that would
   end USB updates; it needs SSH or the manager).
3. Stop the app's programs.
4. Run its `remove.sh` if it has one. A failure is reported, the removal
   goes on.
5. Delete every file in its `FILES` except `etc/` files (settings are kept,
   so installing the app again later keeps them), and their `.old` copies.
6. Delete `apps/<app>/`.

`nac-remove-all.txt` does this for every app in `apps/` except `usbupdate`:
the way back to a NAC with only SSH and the updater, if something goes
wrong and the user doesn't know which app. What it leaves: SSH, the boot
hook on the root filesystem, the updater, the settings files, and whatever
nac-appserver downloaded into `www/`.

### The result file

After the stick's files are handled: remount the stick read-write, write
`nac-update-result.txt` (time, then one line per file: the app, old and new
version or "removed", or the error), `sync`, remount read-only. The same
lines are appended to `/Data/mnt-wt/custom/update.log`.

Paths come from variables (`MEDIA=/media`, `CUSTOM=/Data/mnt-wt/custom`),
so the script can be tested on the build VM with folders standing in for
the stick and `/Data`.

### The page on the NAC's screen (2026-12-16)

From the first change on (or when there is a problem to report) the updater
opens the browser with its own page, `/tmp/nac-usbupdate-ui/update.html`. The
page is part of the script, so the updater stays one file.

- The page reads `status.js` beside it every second as a `<script>`. It needs no
  server: nac-appserver is replaced by the same update. The updater replaces
  `status.js` with a rename. Text from the stick (file names) is reduced to
  ASCII and quoted before it goes in, and shown with `textContent`.
- **Each read needs a new address** (`status.js?<time>`). With a counter that
  started at 0 the browser served the copy from the page before, so a second
  update would have shown the first one's result.
- `ui_show` runs on its own, so a browser that doesn't answer never holds up the
  update. It tries for 2 minutes. At boot the browser got its page window at
  about 69 s and then loaded its start page over ours, so for the first 3
  minutes of uptime the page is put back, 3 loads at most.
- Not shown for the manager's inbox, for versions already installed, or for a
  refused older release: a stick left in the car must not open it at every start.

A release older than an installed app is refused, unless `nac-allow-older.txt`
is on the stick or it comes from the manager. Of several releases the newest is
used; if that one is damaged, nothing is installed.

Tried on the bench with harmless packages, also over a reboot with the "stick"
already there. Not tried: a real stick, and Android Auto or the reversing
camera in front.

## Getting the updater onto a NAC the first time

It needs the boot hook and `start.sh`, which come with permanent SSH
(Tasks → Enable SSH access, Keep after reboot). Then a Task of its own
("USB updates: install") copies `40-usbupdate.sh` and writes
`apps/usbupdate/`. Rooting a NAC still needs the UART once; this plan
covers everything after that.

## What it can't do

- **Change the read-only root filesystem** (a systemd unit, the CAN tap's
  drop-in in `CAN_TAP_TASK.md`): remounting `/` unattended from a stick is
  too risky. Those stay with SSH and the manager. `install.sh` must not
  remount `/`.
- **Root a NAC:** the boot hook and the updater must be there first.
- **Pages of the web app:** `www/` belongs to nac-appserver (the bridge's
  app copy). Extra pages for the NAC (the "NAC extensions" bundle in
  `WEBAPP_ROADMAP.md`) would be an app with a folder of their own, e.g.
  `www-ext/`.

## Steps

1. `40-usbupdate.sh` and its tests on the build VM (`make test`):
   - install: a new app, an update, the same version, an older version, a
     cut-off file, not a package, two packages for one app, a file owned by
     another app, a file dropped by the update, `etc/` kept, `install.sh`
     failing (retried next time), a power cut between moves (kill the
     script there, run it again);
   - remove: an app, one not installed, `usbupdate` refused, `remove.sh`
     run, settings kept, `nac-remove-all.txt`;
   - services: stopped and started by their programs' paths, also after
     the file was replaced;
   - the stick removed while unpacking;
   - the updater replacing itself: the new one running at once and not
     handling the same stick again, a syntax error refused, a failed
     `--selftest` putting the old one back, a running loop unharmed by the
     rename.

   **Done (2026-11-29), not on a real stick yet:**
   `payload/Data/mnt-wt/custom/start.d/40-usbupdate.sh`
   and `tools/test_usbupdate.py`, 31 cases, all passing on the build VM
   (BusyBox 1.37) and on the bench NAC itself (`--nac`, BusyBox 1.21.1, in
   `/tmp/usbupdate-test`, removed afterwards).
   - **Tests are their own tool, not `make test`:** the build sends only
     `.c`/`.h`/`.py` files and the Makefile, and a change there means
     rebuilding every program. The tool sends the script and the cases over
     SSH, builds each case's packages with that machine's own `tar` and
     `gzip`, runs the updater with `--once` and checks what it left behind.
     The fake services are copies of busybox named `sleep`, so
     `/proc/<pid>/exe` is the app's own file, like the real programs.
   - **Covered as planned,** plus: tars with `./` paths, `APP`/`VERSION`
     written with Windows line endings, a bad app name, a program installed
     by the manager without a record (stopped and replaced), removals before
     installs on one stick, a second copy of the loop exiting ("already
     running").
   - **Not covered:** a stick pulled out while unpacking (the read fails like
     the cut-off file, which is covered), and a power cut in the middle of the
     moves (covered only as "version not recorded", which installs again).
   - **Found on the NAC's BusyBox 1.21.1:** no `command` builtin (so the
     self-test uses `which`), no `grep -x`, no `stat`; `local`, `sleep 0.5`,
     `readlink`, `tar -z` and `mktemp` are there.
   - **Details decided while writing it:**
     - only `APP`, `VERSION`, `install.sh`, `remove.sh`, `bin/`, `start.d/`
       and `etc/` may be in a package (checked with `tar -t` before
       unpacking; no `..`). `share/` was added on 2026-12-03 (updater
       version 4): data files that update with the app, mode 644, e.g.
       `share/<app>/settings` for the NAC settings page
       (NAC_SETTINGS_PLAN.md). Older updaters refuse a package that has
       it;
     - an app name is lower-case letters, digits and `-`, and can't be `all`;
     - services are started detached (a subshell that exits at once), so
       they don't stay children of the loop;
     - the loop waits 2 s after a stick appears, and keeps a pidfile
       (`/tmp/nac-usbupdate.pid`) so only one runs;
     - the updater's own result line is written after its self-test, so a
       refused update reads "failed its self-test, kept 1", not "installed".
2. `tools/make_usb_update.py` (packages and remove files) and a test that a
   package has the right paths, modes and LF scripts.

   **Done (2026-11-29):**
   - `python tools/make_usb_update.py APP VERSION` →
     `dist/nac-update-APP-VERSION.tar.gz`; `--remove APP` (or `all`) →
     `dist/nac-remove-APP.txt` (a short note for the user, CRLF so Notepad
     shows it; the updater only reads the name); `--list` shows the apps.
     `dist/` is git-ignored.
   - The app table is in the script: `usbupdate`, `appserver` (nac-appserver,
     nac-urlpsa, `60-appserver.sh`), `topswipe` (nac-topswipe,
     `70-topswipe.sh`, `etc/topswipe.conf`). `etc/elm327.conf` isn't shipped:
     the service and the manager write it.
   - It refuses programs that don't match `nac/manifest.json` (so a
     package never carries an unbuilt or stale program), scripts with CRLF or
     without `#!/bin/sh`, a version that isn't a whole number, an unknown app,
     and a remove file for `usbupdate`.
   - Owner root, mode 755 for `bin/` and `start.d/`, 644 for the rest; the
     same input and time give the same bytes.
   - Tests: `tests/test_make_usb_update.py` (16, pytest), including one that
     fails when a new `start.d` script or program isn't given an app (or
     listed as left out on purpose: `50-ssh.sh`, nac-liveview, nac-vucspy).
     `tools/test_usbupdate.py` has a case installing the three real packages
     (build machine only: their start scripts use the real
     `/Data/mnt-wt/custom` paths). On the NAC, its `gzip -t` and `tar -tv`
     read a built package (owner, modes, paths as above).
   - Package sizes: appserver 331 KB, topswipe 224 KB, usbupdate 4.5 KB.
3. The manager: the "USB updates: install" Task, and `apps/<app>/` written
   by the existing App service and Swipe volume installs (and removed by
   their removes). Add `40-usbupdate.sh` to `tests/test_nac_src.py`'s checks
   like the other `payload`.

   **Done (2026-11-29), tried on the bench NAC:**
   - Tasks → Custom → **USB updates: install** copies `40-usbupdate.sh`
     (SHA-256 checked; a script, so over SSH or the console), writes
     `apps/usbupdate/`, stops a running updater and starts the new one, runs
     its `--selftest` and reports the apps it knows and whether it starts at
     boot. **USB updates: remove** stops and deletes it and its record; the
     apps it installed and their records stay.
   - `nac_manager/usbupdate.py` holds the app table (the builder now imports
     it from there, so packages and the manager's records list the same
     files) and the NAC commands.
   - **App service: install** and **Swipe volume: install** write their
     app's record; their removes (and undos) delete it. A failed record
     doesn't fail the install: it only shows in the result ("USB updates:
     NOT recorded"), and a stick still installs over the files.
   - **The version the manager records is `manager`**, not a number, so any
     package on a stick counts as different and installs; the result then
     reads "installed 13 (was manager)".
   - `40-usbupdate.sh` is already covered by the existing check that every
     text file in `payload/` has LF line endings (`tests/test_permanent_ssh.py`),
     so `tests/test_nac_src.py` needed nothing.
   - Tests: `tests/test_usbupdate.py` (13): the record written in a real
     shell matches what the updater writes (sorted `FILES`, `VERSION`, no
     `remove.sh`), the install and remove actions, the Tasks, and the record
     and forget steps of the App service and Swipe volume installs and
     removes.
   - **Bench (2026-11-29):** the install ran over SSH: updated, self-test
     ok, record written, the loop running (`sh .../40-usbupdate.sh`), "starts
     at boot: yes". The updater is left installed there for the stick test
     (step 4). The App service and Swipe volume on the bench were installed
     before records existed, so they have none until they are installed
     again; a stick installs over them anyway.
4. Bench test on the NAC with a real FAT32 stick: each case from step 1
   that can be done by hand; check that the HMI's own USB media handling
   (it may switch to the USB source) isn't disturbed; check that an exFAT
   stick is simply ignored.

   **Done in part (2026-11-29), on the bench NAC with a 115 GB FAT32 stick**
   (the clock on the NAC said 2027-12-05). Rounds 1 to 4 were run without
   replugging: the files were copied onto the mounted stick through the NAC
   (remount rw, copy under a temporary name, rename, remount ro) and
   `/tmp/nac-usbupdate.handled` was emptied to stand in for a replug.
   - **Round 1, over the manager's installs** (appserver 1, topswipe 1; the
     package's nac-topswipe and nac-urlpsa newer than the installed ones):
     both `installed 1`, 10 s after the files were on the stick; records
     written, the replaced files kept as `.old`, both services restarted with
     new pids, nac-appserver listening on 18300, the existing
     `topswipe.conf` unchanged, the stick back to `ro`.
   - **Round 2, the errors on one stick:** `already installed`, `the file is
     damaged` (a package cut at 100 KB), `two files for appserver ... neither
     installed` (both files named), `not a NAC remove file` (`nac-remove-topswipe (1).txt`);
     nothing restarted.
   - **Round 3:** `topswipe: removed` (service stopped, its program, start
     script and `.old` copies deleted, `topswipe.conf` kept); then the package
     added with the remove file still there: `isn't installed`, then
     `installed 1`, so removals run first.
   - **Round 4, the updater updating itself** (usbupdate 2 over the
     manager's): `installed 2 (was manager)`, `selftest: ok` in `update.log`,
     the same pid now reading the new script (its fd 10 is the new
     `40-usbupdate.sh`), `.old` kept, the stick not handled again.
   - **A real replug** (topswipe 2 on the stick): unplugged, plugged back
     9 s later; mounted, then `installed 2 (was 1)` written 5 s after the
     mount. So "wait about a minute" in USB_UPDATES.md is generous.
   - **Found, and fixed the same day:** at the moment the stick was unplugged
     it was still in the handled list, which is cleaned only once per 5 s
     round. A stick plugged back in before the next round comes back at the
     same `/media/<UUID>`, so it was ignored until the next replug.
     - Nothing about the folder tells two mounts apart: the vfat root's
       inode is always 1, and the mount ID in `/proc/self/mountinfo` is
       reused (1183 on every plug-in here). The USB device number does
       change: the kernel counts it up on every plug-in (5, 6, 7, 8 here;
       it wraps after 127).
     - The handled list now holds `/media/<UUID>|<mount ID> <USB device number>`
       (`stick_id`: the device from `mountinfo`, then up from
       `/sys/class/block/<dev>` to the folder with `devnum`). A line that no
       longer matches is dropped, so the stick is handled again. A line
       without `|` comes from an older updater handing over to this one and
       is taken as the current mount.
     - Tests: two cases in `tools/test_usbupdate.py` with a fake `mountinfo`
       and sysfs (a replug between two rounds; an old-format line); 34 of
       34 on the build VM, 33 of 33 on the NAC.
     - On the bench, installed from the stick as usbupdate 3 by usbupdate 2:
       `installed 3 (was 2)`, the old updater's path-only line converted
       (not handled again). Then a replug with the loop paused
       (`kill -STOP`) so the old line was still there when the stick came
       back (devnum 7 → 8): handled again, `3 is already installed`.
   - **Still to do:** what the HMI shows when a stick with update files
     goes in, and an exFAT stick (should be ignored).
   - **Left on the bench NAC:** appserver 1, topswipe 2, usbupdate 3 (the
     repo's script), all recorded; the test files removed from the stick.
5. User instructions: a short page for the release (download, FAT32, copy,
   plug in, read the result file; how to remove an app).

   **Written (2026-11-29), before the stick test:** [USB_UPDATES.md](../guides/USB_UPDATES.md).
   It covers FAT32 and how to check it on Windows, installing, going back
   to an older version, removing, every line the result file can have and
   what to do about it, and what to check when there's no result file
   (exFAT, unplugged too soon, a browser that unpacks the `.tar.gz` or
   renames a second download to `... (1).txt`, a write-protected stick).
   Check it again after step 4: "wait about a minute" and "keep the
   ignition on" come from the open questions below, not from a test.

## Trade-offs taken

- **No signature:** anyone who can plug a stick into the car can install
  programs, or run an `install.sh`, as root on the NAC. That is physical
  access to the cabin. If that ever matters, a confirmation tap on the
  screen (through nac-appserver and the web app) is the cheaper fix, a
  signature the stronger one.
- **No automatic rollback:** the previous files stay as `.old`, and an
  older package on a stick puts the old version back. `nac-remove-all.txt`
  is the way out when that isn't enough.
- **Feedback only on the stick:** the user has to look at the result file
  on a PC.

## Later

- A notice on the NAC's screen: nac-appserver can bring Connected Apps to
  the front over D-Bus (`sltShowPortalBrowserScreen`, see
  `docs/research/HMI_SLOTS.md`) and the web app it serves shows the result (and,
  if wanted, an Install button before anything is replaced).
- The installed apps and versions (from `apps/`) on the NAC's screen: part
  of the NAC settings page, see [NAC_SETTINGS_PLAN.md](NAC_SETTINGS_PLAN.md)
  (a page served by nac-appserver, opened from the bridge's web app).

## Open questions

- Does the NAC stay awake long enough after the engine stops to finish?
  An install takes seconds, but the instructions say "car on".
- Does the HMI react to a stick with no media on it (a "no playable files"
  message)? Harmless, but worth knowing for the instructions.
- Should removing an app also delete its settings? This plan keeps them;
  a `nac-remove-<app>-settings.txt` could delete them too if users ask.
