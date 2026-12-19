# Programs for the NAC: build environment

The C programs in this folder run **on the NAC** (the head unit). They are
cross-compiled on a Linux build machine and installed by nac-uart-manager.

| Folder | Program | What it does |
|---|---|---|
| `apps/topswipe/src/` | `nac-topswipe` | Change the volume by dragging along the top bar of the screen, with the head unit's own volume pop-up as feedback. Settings: `/Data/mnt-wt/custom/etc/topswipe.conf` |
| `tools/hello/` | `nac-hello` | Toolchain check: prints the kernel it runs on |
| `tools/dbusmon/` | `nac-dbusmon` | Prints D-Bus signals on the system bus (the NAC has no dbus-monitor). Built by the Makefile and copied to the NAC by hand, see below. Its D-Bus wire code is also used by the ELM327 endpoint in `nac-appserver`. |
| `tools/vucspy/` | `nac-vucspy` | Reads a `/dev/vuc_*` device (default `vuc_spy`) for N seconds and prints each message as hex: `nac-vucspy [-t seconds] [-k] [-S socket] [device]`. Streamed by the CAN tab (which copies it to the NAC). The driver hands each `vuc_spy` copy to only one reader, so while nac-appserver runs (it is the reader), nac-vucspy with no device named reads the copies from nac-appserver's socket (`/tmp/nac-appserver.spy`, printed as a `# copies from nac-appserver` first line) instead |
| `apps/appserver/src/` | `nac-appserver` | The NAC app service, steps 1–4 (`WEBAPP_ROADMAP.md`): serves the bridge's web app to the NAC browser from `/Data/mnt-wt/custom/www` (`bootloader.js`, `app-bundle.json`) on `ws://127.0.0.1:18300`, with the bridge's own protocol (startup socket, `chunks-v1` with resume by `bundleId`); `?api=1` and `/ws` (Telecoding) are relayed frame by frame to the bridge, or answered `bridge-offline` (API) / closed with 1011 (`/ws`) when it can't be reached. A failed connect is remembered for 4 s: calls in that time are answered `bridge-offline` at once instead of each waiting the 2-s connect limit (a silent bridge would otherwise slow the Dashboard's 2-s reads to 4 s). Only `Origin: null` (the `data:` start page) and `file://` (`file:` pages on the NAC, e.g. `share/appserver/nac-page.html`, which opens the NAC settings page on its own) may connect. With `-W 18303` (`60-appserver.sh`, firewall open on `unifi0` only) it also serves phones on the bridge's Wi-Fi while `PHONE=1` in `etc/appserver.conf`: `GET /` is that launcher over http, and WebSockets from `http://<Host>` get only `?nacpage=1` and `?api=1`, and `GET /logs.zip` streams the files a USB log copy has as one stored ZIP (`logcopy.h`), and `POST /update/<file>` puts an update into the USB updater's inbox (`upload.h`); `GET phone.json` (API) gives the NAC's `unifi0` address and that URL, which the App service view shows as a QR code (`nac/webapp/src/qr.js`) ([guide](../docs/guides/NAC_PAGE_ON_PHONE.md)). Its connections to the bridge say `User-Agent: nac-appserver`, which is how the bridge's `/nac` finds the NAC. It keeps the copy itself (`fetch.c`): at start, every 5 minutes, on `?refresh=1` (with `&wait=1` it answers only once that check has run, so the app's Reload gets the bridge's newest app; the answer and `?status=1` also give the IDs of its copy and of the bundle it last served, so the running app can tell a newer one has arrived) and on SIGUSR1 it reads the start page with `nac-urlpsa` and downloads the app from the bridge named there when its `bundleId` differs; failed checks are retried after 15 s, doubling. `-c` checks once and exits; `-n` never downloads (serves the copy in `www` as it is, for testing a local build of the web app on the NAC). Car data (step 4): it reads `/dev/vuc_spy` (`spy.c`), keeps the CAN frames the VUC forwards and passes every copy on over `/tmp/nac-appserver.spy` for nac-vucspy. It decodes nothing: `carstate.json` is asked of the bridge, and when it can't be reached the reply is `bridge-offline`; the web app then reads `GET canframes.json`, which the service always answers itself with the CAN frames as they are (`frames.c`), and decodes them with the table in `can_table/`. A decoding fix is a web app change, not a new nac-appserver. Android Auto turn-by-turn (`nav.c`): it is the one reader of `/tmp/nac-aanav.sock`, where `libnac-aanav.so` in the Android Auto service sends each turn and distance, and answers `GET navigation.json` itself with the latest ones (as the hook sent them) and whether guidance is active; every message is passed on to `/tmp/nac-aanav.sock.mon` for nac-aanavmon (`-A` sets the socket, `""` = none; see `ANDROID_AUTO.md`). With `CLUSTER=1` in `etc/aanav.conf` it also shows Android Auto's next turn on the car's displays (`cluster.c`): `0x169` (arrow, distance) and `0x229` (street name) through SensorFramework's `setSignals`, only while Android Auto guides (`-K` settings file, `-y` test sink). Started by `start.d/60-appserver.sh`; installed and removed by Tasks → Custom → App service (`tools/appserver_copy.py` copies the app from the PC by hand). `make test` runs `appserver/test_appserver.py` (with a fake bridge and start page) |
| `apps/appserver/src/urlpsa/` | `nac-urlpsa` | Prints the NAC's start page (coding value URL_PSA) and the bridge it points at (`URLPSA_KIND=`, `_HOST=`, `_PORT=`, `_URL=`). The one dynamically linked program: URL_PSA is in the NAC's "secure" persistence store, readable only through the NAC's own `libpersistence_client_library.so.7`. It uses no libc (its own `_start`, `write`/`exit` system calls) and links against a stub with the same soname (`pcl_stub.c`), so the build needs nothing from the firmware; on the NAC, ld.so loads the real library. Run it with `DBUS_SYSTEM_BUS_ADDRESS=unix:path=/run/dbus/system_bus_socket`. Run by nac-appserver to find the bridge; installed next to it by Tasks → App service: install. `make test` runs the URL parser's tests (`urlpsa/test_urlpsa.c`) |
| `apps/aanav/src/` | `libnac-aanav.so`, `nac-aanavmon` | Android Auto turn-by-turn: an `LD_PRELOAD` library for the Android Auto service that fills in the turn-by-turn callbacks the service leaves empty, so the phone sends turns and distances; `nac-aanavmon` prints them. The second shared library exception (below): linked against stubs of the NAC's `libc.so.6`, `libdl.so.2` and `libpthread.so.0`. Installed with `start.d/65-aanav.sh` and `etc/aanav.conf` (ENABLED, START) by Tasks → Custom → Android Auto turn-by-turn; the script loads it with a `/run` drop-in and takes it out again if the service fails with it. See `ANDROID_AUTO.md` |
| `apps/aafs/src/` | `libnac-aafs.so` | Android Auto full screen: an `LD_PRELOAD` library for `AndroidAutoApp` whose constructor patches `AAutoHMIUIFwkAdaptor::getVisibleArea` to the whole width (only if the code is 42.01.72.32's). Built like `libnac-aanav.so`, with its stubs (libc, libdl). Installed with `start.d/64-aafs.sh` and `etc/aafs.conf` (FULLSCREEN) by Tasks → Custom → Android Auto full screen. See `AA_FULLSCREEN.md` |
| `tools/liveview/` | `nac-liveview` | The NAC side of the live view (`nac_manager.liveview`): sends the changed tiles of a framebuffer, deflate-compressed by its own encoder (`deflate.c`; the NAC has no zlib to link), and writes touches. Copied to the NAC by the live view itself. `make test` checks it with Python's zlib (`liveview/test_liveview.py`, needs `python3` on the build machine) |

### nac-dbusmon

Speaks the D-Bus wire protocol itself (no libdbus), so it links statically
like the rest. To build just the monitor on the Linux build machine:

```bash
make out/nac-dbusmon
```

Copy it to the NAC (e.g. `/tmp`) and run it as root:

```sh
export DBUS_SYSTEM_BUS_ADDRESS=unix:path=/run/dbus/system_bus_socket
nac-dbusmon [-t seconds] ["sender='com.contiautomotive.Bluetooth.MgrService'" ...]
```

One line per signal: time, sender, path, interface.member, arguments
(byte arrays as hex). With no rule it prints every signal. Used to work out
the Bluetooth SPP procedure (`BLUETOOTH_SPP.md`).

## The target

| | |
|---|---|
| CPU | NXP i.MX6, 4 cores, ARMv7-A with VFPv3, hard-float ABI |
| Kernel | Linux 3.10.53 (`-rt56`) |
| C library | **glibc 2.18** (`ld-linux-armhf.so.3`) |
| Shell tools | BusyBox 1.21.1 |

## The build machine

Any Linux reachable from Windows over SSH that has the Debian/Ubuntu ARM
cross-toolchain. `tools/build_nac.py` only SSHes in, runs `make`, and copies
the binaries back (no rsync, nothing hypervisor-specific), so the machine can
be a VM, a minimal headless VM, or WSL — swapping it is just the `[build]`
address in `manager/config.toml`.

- The distribution's ARM cross-compiler, binutils and make:

  ```bash
  sudo apt install gcc-arm-linux-gnueabihf g++-arm-linux-gnueabihf binutils-arm-linux-gnueabihf make gcc g++ openssh-server
  ```

  `gcc-arm-linux-gnueabihf` is the cross-compiler (the programs are all C;
  `g++-arm-linux-gnueabihf` isn't needed by this build any more);
  `binutils-arm-linux-gnueabihf` gives
  `arm-linux-gnueabihf-objdump` / `-readelf`, used for reverse engineering the
  firmware too. Tested with `arm-linux-gnueabihf-gcc (Ubuntu 15.2.0-16ubuntu1) 15.2.0`.
- `gcc` (native) is for the unit tests (`make test`); `g++` (native) for the
  CAN table's cross-check against the bridge's C++ (`can_table/crosscheck.py`).

Keep it a **Debian/Ubuntu `arm-linux-gnueabihf`** toolchain (not musl/Alpine):
that is what the static builds here are tested against, so the output stays
identical whatever host you run it on.

### A minimal Debian VM (lighter than a desktop install)

A full Ubuntu-desktop VM is ~10–25 GB; a headless Debian build box is ~2–4 GB
and does exactly the same job (the toolchain is the same package). It keeps the
"copy the VM folder to preserve it across a Windows reinstall" convenience and
avoids the Hyper-V/VMware coexistence slowdown that enabling WSL can cause.

1. **Install Debian minimal.** Get the Debian *netinst* ISO, create a VM
   (1–2 vCPU, 2 GB RAM, ~8 GB dynamically-allocated disk is plenty). In the
   installer's "Software selection" step **untick everything except "SSH
   server" and "standard system utilities"** — no desktop. (On an existing
   desktop VM instead: `sudo apt purge` the desktop metapackage,
   `sudo apt autoremove --purge`, then zero-fill and compact the VMDK to
   reclaim the space.)
2. **Install the toolchain** (the `apt install` line above).
3. **Set a static address** (or note the DHCP one) so `manager/config.toml` can point
   at it; the bench uses `192.168.100.30`.
4. **Add the build key** — see *Access from Windows* below.

To back it up: with VMware, copy the VM's folder while it is powered off. (For
comparison, a WSL build box is backed up with `wsl --export <name> file.tar`
and restored with `wsl --import`; either way the build box holds no
irreplaceable state — the SSH key lives on Windows and the sources live in the
repo, so it is reproducible from these steps in a couple of minutes.)

### Why everything is linked statically

The cross-compiler's C library is much newer than the NAC's glibc 2.18, and a
dynamically linked program would ask for symbol versions the NAC does not
have. So every program is built with `-static` and carries its own C library.
This works on the NAC's kernel: the toolchain's glibc needs Linux 3.2 or
newer.

The flags (see the `Makefile`):

```
-march=armv7-a -mfpu=vfpv3-d16 -mfloat-abi=hard -static
-O2 -std=gnu99 -Wall -Wextra -Werror
```

**Exception, for later:** a shared library that is loaded into one of the
NAC's own programs (such as the planned CAN tap, an `LD_PRELOAD` library)
cannot be static. It has to be linked against the NAC's own `libc.so.6` and
`libdl.so.2`, taken from the firmware extract
(`42.01.72.32_NAC-r0_extracted/lib`), and must not use any symbol newer than
`GLIBC_2.18`. Check with `arm-linux-gnueabihf-readelf -V`.

## Access from Windows

`tools/build_nac.py` drives the VM over SSH with a dedicated key:

- Private key on Windows: `%USERPROFILE%\.ssh\nac_buildvm_ed25519` (no
  passphrase, used only for this VM).
- Its public key is in `~/.ssh/authorized_keys` of the build user on the VM.

For a new VM: install the packages above, add the public key
(`%USERPROFILE%\.ssh\nac_buildvm_ed25519.pub`) to `~/.ssh/authorized_keys`,
and set the address in `manager/config.toml`:

```toml
[build]
host = "192.168.100.30"
user = "peti"
key = "~/.ssh/nac_buildvm_ed25519"
remote_dir = "nac-build/nac_src"   # relative to the user's home on the VM
```

## Building

From the repository root on Windows, with the build VM set in `manager/config.toml`

```bash
python tools/build_nac.py
```

This:

1. sends the Makefile and native sources and tests under `apps/`, `common/` and
   `tools/` to the VM (tar over SSH, replacing the remote build directory),
2. runs `make test` (unit tests, native) and `make VERSION=<git commit>`,
3. copies the programs to install into
   `nac/prebuilt/`,
4. writes `nac/manifest.json`: each program's SHA-256 and size, the git
   commit, the compiler version, and a hash of the sources,
5. refreshes the generated `payload/` in the repository root.

The built programs are committed (they are small), so nac-uart-manager can
install them without the VM. A test (`manager/tests/test_nac_src.py`) fails if a
source changed without a rebuild, or if a committed program doesn't match the
manifest.

The binaries stamped `3b6a0f7` predate the directory move. Their manifest
keeps the build-time hash in `original_source_sha256`. The current
`source_sha256` covers the relocated sources, include paths and Makefile.
The next cross-build writes a fresh manifest with a single source hash.

On a Linux machine with the toolchain, `make -C nac test all` works
directly.

## App manifests and installation paths

Each `apps/<id>/app.toml` lists the files for one USB package in archive order.
The directory name is the installed app ID. The manager uses the same list
for its installation records. `order` preserves the order shown in the manager.
`requires` records companion apps for individual updates. A full release
includes every app.

* Each file path is relative to `/Data/mnt-wt/custom`. Scripts, default
  settings and data live at that relative path inside the app directory.
* Native programs under `bin/` come from `prebuilt/`. Shell helpers stay in
  the app. The settings page comes from `webapp/dist/`.
* Each directory under `system/` mirrors the filesystem starting at `/`.
  The manager also installs standalone tools on demand. These files stay
  outside the app archives.

To inspect the assembled filesystem, run `python nac/nac_payload.py` from
the repository root. Commit the inputs. The generated tree is ignored.
The manager wheel includes its own copy and works outside the checkout.

## Installing

From nac-uart-manager (Tasks, category *Custom*): **Swipe volume: install**
copies the program and its start-up script to the NAC, writes the default
settings file if there is none, and starts it. **Swipe volume: settings**
changes the settings file and makes the running program re-read it
(`SIGHUP`). **Swipe volume: remove** stops and deletes it.

**App service: install** copies `nac-appserver`, `nac-urlpsa` and the
start-up script, starts the service and reports its first check (from its
log). It asks nothing about the bridge: the service follows the bridge named
in the NAC's start page, so it can be installed before or after the bridge's
Setup writes it. **App service: remove** stops it and deletes both programs,
the script and the app copy (optionally keeping the copy).

Programs go to `/Data/mnt-wt/custom/bin/`. Each one has a start-up script in
`/Data/mnt-wt/custom/start.d/`, run at every boot by the boot hook (see
`permanent_ssh.py`).

## Line endings

Sources here and the scripts in `payload/` must keep LF line endings (make
and the NAC's shell break on CRLF). `.gitattributes` enforces it. The built
programs in `nac/prebuilt/` are marked binary.
