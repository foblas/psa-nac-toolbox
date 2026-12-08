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
taps (edge taps opened climate and settings).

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

## Wired Android Auto doesn't work on the bench's USB socket

The phone on the bench's socket (bus 3, behind the hub, port 1.2) is seen by
the USB manager (`Protocol AOAA : 2`), but `AndroidAutoApp` refuses it:
`CAAPUSBManagerController::isURLInPortUSBOTG ... not OTG deviceURL` then
`sltDeviceAdded ... device was not added on USB1`. Wired AA only accepts the
OTG port, USB1 (`ci_hdrc.0`, bus 1), which has nothing on the bench. The icon
stays grey; use wireless AA (`AA_WIRELESS.md`) on the bench.

## Still to do

1. Touch under the side columns (x < 320, x > 1600): the columns still take
   those taps.
2. The side columns: moved off-screen while AA is in front (resizing them
   breaks input or spins the CPU, per the issue), and a way to reach
   notifications/settings/A/C (hard keys, AA's exit, an edge swipe).
3. Persistent, as an option like wireless AA (`66-aawifi.sh`,
   `etc/aawifi.conf`, Tasks install / settings / remove): switched on, it is
   applied at every boot; switched off, everything is undone and the NAC is
   back to its factory state (nothing on the root filesystem changes, all of
   it lives in `/run` and memory). A `start.d` script / setting that bind-mounts the cfg and
   patches getVisibleArea before `AndroidAutoApp` reads the area (checking
   the library hash first), without leaving Bluetooth stuck. Probably a
   `/run` drop-in for `ovip-sys-connsrv-androidauto.service` plus one
   restart, or doing it before the unit starts at boot. Then (re)start
   `oip-pi-androidauto.service`, so its surface is 1920x1080 and touches
   are right.
4. Check: priority screens (reverse camera, calls, climate pop-ups),
   decoder load at 1080p, reconnects.
