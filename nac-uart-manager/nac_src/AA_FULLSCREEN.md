# Android Auto across the full 1920x720 screen (research notes)

Stock, Android Auto shows in a 1200x720 window in the middle of the
1920x720 screen (x 360-1560), between the two 320-px side columns that
`HMIInternalApplication` draws (`HMI_SLOTS.md`).

Starting point: github.com/Steprant/peugeot-nac-android-auto-fullscreen
(firmware 44.07.33.32, offline/emulator only), especially issue 1, comment 3,
with a recipe that worked in QEMU. Its addresses are for 44.07; the bench runs
42.01.72.32, so everything below was looked up again in
`42.01.72.32_NAC-r0_extracted`.

## What limits the width on 42.01.72.32

| Where | What | 42.01.72.32 |
|---|---|---|
| `usr/share/ovip/ScreenManager/ScreenAreas.ini` `[WHD]` | every app area | `@Rect(320 0 1280 720)` |
| `libAAutoHMILib.so.1.0.0` `AAutoHMIUIFwkAdaptor::getVisibleArea` (`0x2ef49a14`) | caps the AA area and centres it | caps at **1200** (`cmp r3,#0x4b0` at `0x2ef49a98`; 44.07 caps at 1280) |
| `libAndroidAutoAppLogic.so` video configuration | the margins the phone is told | `videoResolution 2 (720p) widthMargin 80 heightMargin 0 DPI 240`, second config `480p` margin 0 (DLT `[CONN][AAP][SVC]: CConfiguration::setVideoConfiguration`) |
| `conn_AndroidAutoProjection.out` `CGraphic::onSetVideoParams` | crop of the decoded frame | knows only 480p/720p (log strings), as in 44.07 |
| `HMIInternalApplication` QML `qml/StatusBar/{L,R}WHDScreenUILogicZ5.qml` | the side columns | same files as 44.07, compiled into `libHMIInternalApplication.so.1.0.0` |

The screen is identified as `m_eEcranType 10` ("EcranPrincipale 10,25 inch
HD", `m_thd = 1920`), from DLT `[CONNSRV][AAPL][VIDEO] CAAPScreenType`.

Processes: both AA libraries are loaded by `AndroidAutoApp` (unit
`ovip-sys-connsrv-androidauto.service`, don't restart it: `AA_WIRELESS.md`);
the side columns by `HMIInternalApplication`; the crop by the AA service
`conn_AndroidAutoProjection.out` (`oip-pi-androidauto.service`, restartable,
already carries `libnac-aanav.so`).

## Test 1 (2026-12-08): getVisibleArea patched in the running process

The libraries are prelinked and load at their link address
(`libAAutoHMILib` at `0x2ef10000`), so file addresses are live addresses.
Seven words at `0x2ef49ab4` (the clamp and centring) replaced with
`mov r3,#0x780; mov r2,#0; str r3,[r4,#0x2c]; str r2,[r4,#0x24]; nop x3`
(x=0, width=1920, y/height unchanged). Written into `AndroidAutoApp` through
`/proc/<pid>/mem`. BusyBox `dd` here has no `conv=notrunc` and truncates (and
fails) with `of=`; writing to its stdout opened read-write works:

```sh
P=$(pidof AndroidAutoApp)
dd if=/tmp/aafs_patch.bin bs=4 seek=$((0x2ef49ab4/4)) 1<>/proc/$P/mem   # undo: aafs_orig.bin
```

Original words: `9a000005 e2437e4b e3a0ce4b e1a0300c e584c02c e08220a7 e5842024`.
`AndroidAutoApp` kept running; gone after a reboot.

**Result: the window moved to the left edge** (owner's photo, 23:01: the
1200-px picture at x ~40-1240, the right side empty). `nac_manager.screenshot`
showed a stale AA frame at that time, so don't trust it for the AA layer; use
a photo. The video itself stayed 720p with `widthMargin 80` (1280 - 80 =
1200) and surface `windowsize=1280x720`: that configuration is built in
`AndroidAutoApp` (`CAAPVideoScreenSize`), not by getVisibleArea.

**Timing:** `AndroidAutoApp` reads the visible area once and keeps it
(`AAutoHMIUIFwkAdaptor` fields `+0x24` x, `+0x28` y, `+0x2c` w, `+0x30` h).
A patch applied ~25 s after a restart was too late (surface at x=360); one
applied ~0.5 s after the start (poll `pidof` and `/proc/<pid>/maps` for the
library, then write) was in time.

## The supported knob: /home/root/cfg

`libAndroidAutoAppLogic.so` has `CAAPReadConfig` (`readFile`,
`isFileConfigurationSupported`, `getScreenWidth/Height`,
`getVideoWMargin/HMargin`, `getVideoDPI`, `getVideoResolution`) reading
`/home/root/cfg`, `key=value` lines. Keys (the other repo, and the strings in
the 42.01 library): `readFromFile=true`, `screenWidth`, `screenHeight`,
`widthMargin`, `heigthMargin` (sic), `videoDPI`, `videoResolution`
(`480p`/`720p`/`1080p`). It is read when `CAAPVideoScreenSize` is built, i.e.
at `AndroidAutoApp` start. Not yet checked on 42.01: the exact parsing.

On the bench `/home/root/cfg` doesn't exist and `/` is read-only UBIFS, so the
file has to come in by a bind mount (of a copy of `/home/root` with `cfg`
added) before `AndroidAutoApp` starts, or followed by an `AndroidAutoApp`
restart plus `bluetooth.service` restart.

## Test 2 (2026-12-08): /home/root/cfg, 720p with heigthMargin 240

`/home/root` copied to `/run/aafs-home`, `cfg` added, bind-mounted over
`/home/root`; `ovip-sys-connsrv-androidauto.service` restarted, then
`bluetooth.service`; getVisibleArea patched again in the new process.

```
readFromFile=true
screenWidth=1280
screenHeight=720
widthMargin=0
heigthMargin=240
videoDPI=160
videoResolution=720p
```

**The file is read.** DLT: `CConfiguration::setVideoConfiguration
videoResolution 2 widthMargin 0 heightMargin 240 frameRate 1 videoDPI 160
cfgIndex 0 videoRealDPI 0` (stock: margin 80/0, DPI 240, realDPI 240). The
phone (wired, OTG port) connected and drew its **widescreen layout** (rail
on the left, map and media card side by side): screenshot
`screenshots/nac-fb0-20261208-231710.png`.

But the surface stays `windowsize=1280x720` and is shown 1:1, not scaled:
the picture is 1280 wide (x ~360-1630) and its wide part sits at y ~250-710,
with the top 240 px black. So 720p can't fill 1920x720; the frame has to be
1920 wide: 1080p with `heigthMargin 360` (the issue's recipe), which also
needs the 1080p crop in `CGraphic::onSetVideoParams` and the y offset.

## Test 3 (2026-12-08): 1080p, heigthMargin 360 -> full screen

```
readFromFile=true
screenWidth=1920
screenHeight=1080
widthMargin=0
heigthMargin=360
videoDPI=240
videoResolution=1080p
```

plus the getVisibleArea patch applied right after the `AndroidAutoApp`
start. **Android Auto fills the whole 1920x720 screen** (owner's photo
23:26: rail at the left edge, map, media card to the right edge, full height).

DLT: `CGraphic::onVideoConfig videoResolution 3 widthMargin 0 heightMargin
360 ... videoDPI 240`; `AAutoHMIUIFwkAdaptor::sltScreenSize ... surface 1920
x 1080 x: 0 y: -178`. The logged position is `this+0x34 + this+0x24` (surface
offset + visible-area x), y likewise; the offset is -hm/2 + 2 (`subgt ..., #2`
at `0x2ef4df0c`/`0x2ef4df34`), so the picture sits 2 px low (not visible).
The service's own crop falls to the default branch
(`CGraphic::onSetVideoParams: default source ltrb 0 180 800 300`) but this
made no visible difference: the surface offset does the cropping. So on
42.01.72.32 **no patch in `conn_AndroidAutoProjection.out` is needed**.

Left over: the side columns' icons (notifications top left, settings top
right) are drawn on top of the picture, and their touch zones still take
taps (edge taps opened climate and settings). Solved by HIDE_COLUMNS (below).

### Touch: restart the projection service after the 1080p switch

The service (`oip-pi-androidauto.service`, `conn_AndroidAutoProjection.out`)
gets touches from its own Wayland surface (`wl_touch`) and passes them to
the phone unscaled. Raw touchscreen (`/dev/input/event0`, 0..799 on both
axes over 1920x720) against the service's `[CONN][AAP][MEDIA]: touch x .. y
..` gave:

- **Service started before the 1080p cfg** (log `CInputHandler::
  setVideoResolution videoFrameResolution 3 SFC: 1280 x 720 VFR: 1920 x
  1080`): the service sees `x = sx * 2/3`, `y = (sy + 178) * 2/3`. The phone
  reads that in 1920x1080 frame space (visible part from y=180), so the
  control that reacts is up and left of the finger: a tap at screen
  (1017, 245) hit the Maps dropdown at ~(678, 102).
- **Service restarted after the 1080p cfg** (log `SFC: 1920 x 1080 VFR:
  1920 x 1080`): the service sees `(sx, sy + 178)`, which is right (2 px off).
  Taps hit what is touched (checked by hand on the bench).

So no touch scaling is needed: `oip-pi-androidauto.service` only has to
(re)start once `AndroidAutoApp` has the 1080p setup. Restarting it is safe
(unlike `AndroidAutoApp`); it drops the running AA session, which
reconnects. A ×1.5 wrapper of the service's `wl_touch` listener in
`libnac-aanav.so` was tried (commits 12e01b9, 46c228a, then removed): it
was right only for the stale 1280x720 surface and threw taps far down and
right once the service had restarted.

### The 720p/480p fallbacks: their margins too

AndroidAutoApp offers the phone a list of configurations, built by
`CAAPVideoScreenSize::getListOfAllPossibleVideoConfigurations()`
(`libAndroidAutoAppLogic.so`, `0x2ee57d80`): the configured one first, then
for 720p a 480p one (stock: `720p/80`, `480p/0`), for 1080p a 720p and a
480p one. Those copy the 1080p margins: DLT `onSetMultipleVideoConfigurations
listSize 3` then `1080p/360`, `720p/360`, `480p/360`. Over the cable the
phone took 1080p; **over Wi-Fi it took 720p** (`onVideoConfig config_id 1`;
the phone refuses 1080p on a 2.4 GHz link: `AA_WIRELESS.md`, "2.4 GHz also
caps the picture at 720p"),
and with 360 rows of margin in a 720-row frame it drew 1280x360 of picture,
scaled x1.5 into the 1920x1080 surface: letterboxed (bars ~90 px top and
bottom), too big and squashed (owner's screenshot 2026-12-09).

The fix, in `libnac-aafs.so` beside the getVisibleArea patch: three words of
the 1080p branch store the height margin per fallback, from registers that
already hold the right numbers there (`r3 = 0xf0`, `r2 = 0xa0`):

| at | stock | patched |
|---|---|---|
| `+0xec` | `mov r4, #0` | `str r3, [sp, #0xc]` (720p: margin 240) |
| `+0xfc` | `str r4, [sp, #0x20]` (additional depth 0) | `nop` (inherits 0) |
| `+0x118` | `str r4, [sp, #0x20]` | `str r2, [sp, #0xc]` (480p: margin 160) |

(`CE_CONF_VideoProperties`: `+0` resolution, `+4` width margin, `+8` height
margin, `+0x10` DPI, `+0x14` frame rate, `+0x18` real DPI, `+0x1c`
additional depth; the list entry is built at `sp+4`.) Now the list is
`1080p/360`, `720p/240`, `480p/160`: the right picture size, 1280x480 for a
720p phone. The surface stays 1920x1080 at `y = -178` (`getHMIScreenSize`
takes it from the screen settings, not from the chosen entry), so the AA
service still has to scale that picture up and the touches down: the next
section. The numbers fit the cfg's margin 360 only. The log line says
`fallbacks=patched|already|mismatch|...`; a mismatch there leaves full
screen on (1080p phones are fine).

### The 720p picture and touches in the AA service

With the margins right, a 720p phone's picture still sat unscaled in the
top left (owner: "still wrong"), and then most taps did nothing. Both are in
the AA service, `/usr/bin/conn_AndroidAutoProjection.out` (stripped, not
position independent, SHA-256 `50a5b763…d8`), which assumes its surface is
as big as the frame (stock: 1280x720 surface for a 720p cfg).

**The picture.** `CGraphic::onSetVideoParams` (`0x762c4`, found through its
log strings) crops a 720p frame to its picture and places it at the same
coordinates in the surface: DLT `720P source ltrb 0 120 1280 600 target ltrb
0 120 1280 600`. Eight words of its 720p branch (`cmp r1, #2` at `+0xb4`)
become six `mov`s and one `stm` that write source `0,120,1280,600` and
target `0,180,1920,900`: the picture x1.5 on the visible rows of the
surface. The log then says `target ltrb 0 180 1920 900`.

**The touches.** `CInputHandler::sendTouchEvent` (`0x78638`) sends a
finger's surface position minus half the margins. It scales only one
case, an 800x480 frame on a 1280x720 surface (`CorrectionFactor 1.5`);
everything else goes 1:1. The phone reads touches in pixels of its picture
(the frame minus margins), whatever touch screen size it was told
(`CINEMO_METANAME_ANDROIDAUTO_TOUCHSCREEN_X/Y`, from the cfg's screen:
1920x1080). So a 720p phone got coordinates up to 1920 for a 1280-wide
picture and ignored most taps. A first try that only changed the y offset
(8a97b22) was wrong for that reason. Now 13 words from `+0x98` compute

    k = 0xaaab / 65536 (2/3) for a 1280-wide frame, else 1
    x = x_surface * k        y = (y_surface - 180) * k

(180 = the 1080p margin 360 / 2 in surface pixels, the same rows the crop
shows). The 800x480 branch they replace can't happen with the 1080p cfg
(its surface is 1920 wide). A 480p phone is not scaled yet; none chose it.

**Patching it.** Both changes are made by `libnac-aafs.so` too, preloaded
into the service by `65-aanav.sh`, which owns that service's `LD_PRELOAD`
(turn-by-turn and wireless libraries). It adds ours while `64-aafs.sh`'s
drop-in exists, and `64-aafs.sh` restarts the service through it
(`NAC_AA_LOCKED=1 NAC_AA_RESTART=1`). The constructor runs before `main()`,
checks every word first and reports `pid=<pid> crop=<…> touch=<…>` in
`/tmp/nac-aafs-crop.log`. **Don't patch the running service** through
`/proc/<pid>/mem`: a test write of the crop crashed it (signal 11 at
`0x763b0`) when the phone connected, likely a thread running half-old,
half-new code.

Bench (2026-12-09, wireless phone at 720p): full screen, normal-sized UI,
taps under the finger.

The library also takes itself out of `LD_PRELOAD` after patching: before,
every `AAPMediaPlugin` AndroidAutoApp starts (one per session) loaded it and
logged `nosymbol` (774 lines after two hours of wireless reconnects).

## Wired Android Auto doesn't work on the bench's USB socket

The phone on the bench's socket (bus 3, behind the hub, port 1.2) is seen by
the USB manager (`Protocol AOAA : 2`), but `AndroidAutoApp` refuses it:
`CAAPUSBManagerController::isURLInPortUSBOTG ... not OTG deviceURL` then
`sltDeviceAdded ... device was not added on USB1`. Wired AA only accepts the
OTG port, USB1 (`ci_hdrc.0`, bus 1), which has nothing on the bench. The icon
stays grey; use wireless AA (`AA_WIRELESS.md`) on the bench.

## The option: FULLSCREEN in etc/aafs.conf

Tasks → Custom → Android Auto full screen (install / settings / remove), or
the switch on the NAC settings page. Like wireless AA: switched on, it is
applied at every boot; switched off, everything is undone and the NAC is
back to its factory window. Nothing on the root filesystem changes: all of
it lives in `/run` and memory.

- `bin/libnac-aafs.so` (source `aafs/aafs.c`): preloaded into
  `AndroidAutoApp` through `/run/systemd/system/ovip-sys-connsrv-androidauto.service.d/50-aafs.conf`.
  `libAAutoHMILib.so.1` is one of the app's `DT_NEEDED` libraries, so it is
  mapped when the library's constructor runs, before `main()`: the
  constructor finds `AAutoHMIUIFwkAdaptor::getVisibleArea` with `dlsym`
  (no fixed address) and writes the Test 1 patch at +0xa0, only if the cap
  word at +0x84 and the 7 words at +0xa0 are 42.01.72.32's. No race with
  the app's first read. One line per start in `/tmp/nac-aafs.log`
  (`pid=<pid> patched|already|mismatch|nosymbol|mprotect <address>`).
- `start.d/64-aafs.sh`: `start.sh` runs after `unfocussed.target`, when
  `AndroidAutoApp` already runs, so switching on (at boot too) means: check
  the SHA-256 of `libAAutoHMILib.so.1.0.0`; copy `/home/root` to
  `/run/nac-aafs/home` with the Test 3 cfg and bind-mount it over
  `/home/root`; write the drop-in; restart `AndroidAutoApp`, then
  `bluetooth.service` (stuck otherwise), then `oip-pi-androidauto.service`
  (touches right). Then the app must stay up patched for 20 s, or all of it
  is undone and the library's SHA-256 written to `etc/aafs.failed` (the
  manager's apply deletes it to retry). Switching off: drop-in out,
  `umount -l /home/root`, the same three restarts, only if anything was on.
  Nothing restarts when the NAC already runs as the settings ask.
- `64-aafs.sh`, `65-aanav.sh` and `66-aawifi.sh` restart the same services
  and `start.sh` starts them all at once: each takes `/run/nac-aa.lock`
  (`flock`, up to 300 s) first. 66 starts its daemon without the lock's fd.

Bench (2026-12-09): off cleaned up the hand-made setup; on: patched, cfg
mounted, a second run restarted nothing; after a clean reboot it came on by
itself (AndroidAutoApp restarted 54 s after start, Bluetooth, the AA
service, then 65's hook) with full screen and taps right; off again left no
mount, no drop-in and no library in the app. Not on the bench: the
manager's Tasks (files copied by hand over SSH) and a USB-stick install.

## The side columns: HIDE_COLUMNS

The columns are drawn by `HMIInternalApplication`
(`ovip-sys-hmi-uifwkappprocess.service`) from **plain QML files** on the
read-only datastore, not from the library (it only holds their paths):
`/media/datastore/ui/HMIApplications/UIFramework/UIFwkApplications/HMIInternalApplication/qml/StatusBar/`
(`/media/datastore` links to `/mnt/mmc_ovip/media/datastore`, and
`/proc/mounts` shows that real path). This car uses `LWHDScreenUILogicZ5.qml`
and `RWHDScreenUILogicZ5.qml` (the `_DS` ones are for the DS universe; a
logging copy of both showed only the Z5 one loaded).

What says "Android Auto is in front" (logged from a copy of the right
column, AA opened and left twice): `StatusLineApi.statusBarState` is
`"SMALL"` and `StatusLineApi.isTimeGroupVisible` false while AA is in front,
`"NORMAL"`/true on every other screen; the switch comes ~0.4 s before
`screenManager`'s focus signals. Probably the same for CarPlay (the
status-line code knows "offboard" devices in general): not tested.

`HIDE_COLUMNS=1` (default, with `FULLSCREEN=1`): `64-aafs.sh` checks both
files' SHA-256 (42.01.72.32), writes copies to `/run/nac-aafs/qml/` with
three lines after `width: 320` in the root item:

```qml
property bool aafsHide: StatusLineApi.statusBarState === "SMALL"
y: aafsHide ? ScreenInfo.height : 0
opacity: aafsHide ? 0 : 1
```

bind-mounts them over the originals and restarts the columns' process
(it reads the QML at start); it must stay up 10 s, or only the columns are
undone. Moving them below the screen (not resizing: 0 px takes all input,
1 px spins the process at ~375 % CPU, per the issue) takes their touch zones
along, so the edges belong to Android Auto. On the bench (2026-12-09): both
columns gone while AA is in front, edges reach AA, both back with every
other screen; the process idles at 0 % CPU; switching `HIDE_COLUMNS` alone
restarts only that process; after a clean reboot all of it came on by
itself. Notifications, settings and A/C: leave Android Auto (its own exit,
or any hard key) and the columns are back.

## Still to do

1. CarPlay with `HIDE_COLUMNS=1`: if its status line also goes `SMALL`, the
   columns hide around CarPlay's window too (no iPhone on the bench).
2. Check: priority screens (reverse camera, calls, climate pop-ups),
   decoder load at 1080p, reconnects, and that the boot's Bluetooth restart
   doesn't bother a phone call or a wireless AA phone.
