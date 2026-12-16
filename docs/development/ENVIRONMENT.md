# The lab / development environment

One map of every machine, address, key and tool used to work on the NAC.
Deeper detail lives in the docs linked from each section; this is the
index and the quick reference.

The local addresses below are the bench setup (a UniFi network,
`192.168.100.0/24`). Real values for the build VM and the bridge live in
`config.toml`, which is git-ignored.

## Machines at a glance

| Machine | Address | Login | Purpose |
|---|---|---|---|
| **Windows PC** | — | — | Runs the Python manager, the browser pane, the editors; holds the repo and the firmware extract. |
| **The NAC** (head unit) | `192.168.100.29` | `root`, SSH port **2222** (Dropbear), no password; also a UART root console | The target device. |
| **Build VM** | `192.168.100.30` | `peti`, SSH, key `nac_buildvm_ed25519` | Ubuntu in VMware; cross-compiles the native ARM programs in `nac/`. |
| **VAN/CAN bridge** (ESP32) | `192.168.100.15` | HTTP + WebSocket (no login) | Separate project (PSAVanCanBridgeNext); feeds the NAC's CAN bus and serves a web app into Connected Apps. |

## The NAC (target)

| | |
|---|---|
| Hardware | NXP i.MX6, 4× ARMv7-A (VFPv3, hard-float) |
| Kernel | Linux 3.10.53 `-rt56` |
| C library | glibc 2.18 (`ld-linux-armhf.so.3`) |
| Userland | BusyBox 1.21.1 |
| Root FS | read-only UBIFS; **`/tmp` is writable (~400 MB)** |
| Persistent writable | `/Data/mnt-wt/…` (survives reboot); custom programs live in `/Data/mnt-wt/custom/bin` |
| Firewall | iptables, default DROP |
| Displays | `/dev/fb0` 1920×720 (main), `/dev/fb2` 800×480 (second), `fb1`/`fb3` 16-bit overlays |

**Getting SSH up** (first boot, from the UART console): the manager transfers
`dropbearmulti` to `/tmp/ssh` and starts it on port 2222 (Dashboard →
Transfers → Services, or the "Permanent SSH" task so it starts at every boot).
See [README.md](../../manager/README.md) (Permanent SSH).

Reach it directly:

```bash
ssh -p 2222 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null root@192.168.100.29
```

## The Python manager (Windows)

Textual TUI + CLI that drives the NAC over SSH (UART as fallback). See
[README.md](../../manager/README.md).

```bash
cd manager
pip install -e .        # development install
python -m nac_manager   # launch the TUI
```

Tabs (function keys): **F1** Dashboard · **F2** Console · **F3** Tasks ·
**F4** Transfers · **F5** Firewall · **F6** Services · **F7** Journal ·
**F8** Files · **F9** Monitor · **F10** Browser · **F11** VUC.

CLI entry points used in the session:

| Command | Does |
|---|---|
| `python -m nac_manager.screenshot` | Save NAC framebuffers as PNG (see below). |
| `python -m nac_manager.backup` | Back up `/Data` groups (also to USB). |
| `python -m nac_manager.liveview` | Live screen view. |
| `python tools/bridge_e2e.py` | Bridge ↔ NAC comparison from the command line. |

Run the PC tools from the repository root. The manager reads
`manager/config.toml` when launched in `manager/`. Copy the example there. Key
sections: `[serial]` (UART), `[network]` (`ssh_port = 2222`, transfer ports),
`[build]` (the VM), `[bridge]` (the ESP32), `[paths]`, `[timeouts]`,
`[journal]`.

## Screenshots of the NAC

`nac_manager.screenshot` reads a framebuffer over SSH and encodes a PNG
(`dd if=/dev/fb<n> | gzip` on the NAC → decoded and PNG-encoded on the PC):

```bash
python -m nac_manager.screenshot                 # fb0 -> screenshots/
python -m nac_manager.screenshot --fb 0 --fb 2   # both displays
```

In code: `screenshot.capture(ssh, index)` → `(FramebufferInfo, png_bytes)`.
Used throughout the session to see the HMI after injecting keys or opening a
URL.

To screenshot the **manager's own TUI** (not the NAC): run the app headless
with `app.run_test()` + `app.save_screenshot("x.svg")`, then convert the SVG
to PNG with headless Edge
(`msedge.exe --headless --screenshot=out.png file.svg`).

## Native programs for the NAC (`nac/`)

Small static ARM binaries built on the VM and installed to
`/Data/mnt-wt/custom/bin`. Full detail: [nac/BUILD.md](../../nac/BUILD.md).

- **Build:** `python tools/build_nac.py` — rsyncs `nac/` to the VM, runs
  `make` with the ARM cross-compiler, pulls the binaries back and installs
  them on the NAC. The VM is `[build]` in `config.toml`
  (`host = 192.168.100.30`, `user = peti`, key `~/.ssh/nac_buildvm_ed25519`).
- **Why static:** the cross-toolchain's glibc is newer than the NAC's 2.18;
  everything is linked `-static` so it carries its own libc. (An `LD_PRELOAD`
  library would instead link against the firmware extract's own libs — see
  BUILD.md.)
- Programs: `nac-topswipe` (gesture → volume knob), `nac-dbusmon`,
  `nac-vucspy` (the VUC link spy, below), `nac-liveview` (the live view's
  screen sender), `nac-appserver` (serves the bridge's web app from a local
  copy on `ws://127.0.0.1:18300`, and car data from `vuc_spy`, decoded or raw, see
  WEBAPP_ROADMAP.md), `nac-urlpsa` (prints
  the NAC's start page URL_PSA; the one dynamically linked program, see
  BUILD.md), `hello` (template).

## The VUC link (keys, CAN, injection)

The VUC is a separate microcontroller the NAC talks to over a serial link;
its `ntw.ko` driver exposes `/dev/vuc_*` nodes. Full detail:
[docs/research/VUC_SIM.md](../research/VUC_SIM.md).

- **`/dev/vuc_spy`** — a read-only copy of every VUC link frame.
  `nac-vucspy` (`/Data/mnt-wt/custom/bin/nac-vucspy`) streams it as hex; the
  VUC tab (F11) and `canmon.py` parse it (`STREAM_COMMAND =
  "killall nac-vucspy; exec … -t 0 -k"`). Channel 2 = CAN (`vuc_can`),
  5 = keys (`vuc_key`), 7 = text log. The driver hands each copy to only
  **one** of its readers (two readers each get part), so `nac-appserver`, when
  installed, is the reader (it keeps the CAN frames for the web app) and passes every copy on
  over `/tmp/nac-appserver.spy`; `nac-vucspy` with no device named reads that
  socket when it exists.
- **`/dev/vuc_sim`** — inject a message *into the NAC* as if from the VUC
  (receive-only; nothing reaches the car). Used for key presses: the VUC tab's
  Keys view and `nac_manager.vuckeys` write `05 01 <key> <state>` here.
- **`/dev/vuc_<name>`** — writing sends *to the VUC*; reading drains that
  channel's queue (only safe on a channel nobody else reads).

## The VAN/CAN bridge (ESP32)

A separate project at `C:\GIT\espidf\PSAVanCanBridgeNext_github_build` —
retrofits a NAC to older cars and serves a web app into Connected Apps over
WebSocket. On the bench at **`192.168.100.15`** (`[bridge]` in `config.toml`).
`nac_manager.bridge` speaks to it:

| Endpoint | Use |
|---|---|
| `ws://<host>/ws?monitor=1` | Live CAN frames of one network/direction. |
| `POST /api/setmonitor` | Choose which network/direction the monitor sends. |
| `GET /api/carstate.json`, `POST /api/carstate` | Read / drive the simulated car state. |
| `ws://<host>/?api=1` | App API: one `{method, path, data}` message (e.g. `POST multimediaControl`). |

Compare what the bridge sends with what the NAC receives: VUC tab (F11) →
"Bridge" switch → **Bridge ↔ NAC** view, or `python tools/bridge_e2e.py`.

## The firmware extract (reverse engineering)

`C:\GIT\Priv\Pug\dropbear\42.01.72.32_NAC-r0_extracted/` — the unpacked NAC
root filesystem (firmware 42.01.72.32). Used to read binaries, configs and
strings offline (e.g. the browser profile `usr/share/brw/…`, the HMI
libraries, the stock portal `usr/share/brw/local/`). For symbols/disassembly,
copy a binary to the build VM and use `arm-linux-gnueabihf-objdump`/`readelf`
(the PC has no ARM toolchain).

## Research notes

| File | Topic |
|---|---|
| [IDEAS.md](IDEAS.md) | Feature ideas, incl. working with the bridge and the stock-portal / storage research. |
| [docs/research/VUC_SIM.md](../research/VUC_SIM.md) | The VUC link, channels, key codes, injection. |
| [nac/BUILD.md](../../nac/BUILD.md) | The cross-build environment. |
| [docs/research/HMI_SLOTS.md](../research/HMI_SLOTS.md) | HMI screens, side panels, MirrorLink slot. |
| [docs/research/NAV_MAPS.md](../research/NAV_MAPS.md) | NDS maps, OV2 POIs. |
| [docs/research/BLUETOOTH_SPP.md](../research/BLUETOOTH_SPP.md) | ELM327 over Bluetooth SPP. |
| [docs/research/NAC_BROWSER.md](../research/NAC_BROWSER.md) | Writing pages for the NAC's browser (Connected Apps): what's documented and what's measured on the bench (viewport, JS and CSS support, touch, keyboard, frames, native objects). |
| [docs/research/ANDROID_AUTO.md](../research/ANDROID_AUTO.md) | Android Auto: why no turn-by-turn or speed limit reaches the NAC, the Cinemo callbacks, a hook design, reading DLT logs. |
| [can_table/README.md](../../can_table/README.md) | The AEE2010 CAN table (both directions), the web app's decoder, the cross-check against the bridge. |
| [USB_UPDATE_PLAN.md](USB_UPDATE_PLAN.md) | Installing, updating and removing NAC apps from a USB stick, without SSH (plan for a later session). |
| [SPEED_LIMIT_PLAN.md](SPEED_LIMIT_PLAN.md) | Speed limits from OpenStreetMap: the map script, the comparison with TomTom, what is left to do on the NAC. |
| [NAC_SETTINGS_PLAN.md](NAC_SETTINGS_PLAN.md) | A settings page for the NAC's apps on the NAC's screen: a Preact SPA in `nac/webapp/`, served by nac-appserver from `share/appserver/`, opened from the bridge's web app (plan for a later session). |
| [docs/research/SELF_TELECODING.md](../research/SELF_TELECODING.md) | The NAC changing its own coding zones (future idea, plan for a later session). |
| `tools/https_probe/` | The browser storage / https probe page and its results. |
