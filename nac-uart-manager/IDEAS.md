# Ideas for later

Features that build on what the manager and the NAC programs can already do.
Ordered by how much they help compared with the work they take.

## 1. Reconnect by itself after a reboot (small)

After **Tasks > System > Reboot the NAC**, the Dashboard keeps trying SSH
and connects as soon as the NAC answers again. Meanwhile it shows "waiting
for the NAC (2:10)…".

- The NAC reaches the network over Wi-Fi (`unifi0`). After a reboot SSH
  answered only after about 4 minutes, although Dropbear was running after
  about 40 s: the Wi-Fi has to reconnect and get an address first.
- Give up after a few minutes, with a hint to check the Wi-Fi or use the
  UART.

## 2. Map more keys, and a remote-control panel (medium)

Key injection through `/dev/vuc_sim` works (see `nac_src/VUC_SIM.md`), but
only the volume knob is mapped (`05 01 0c|0d <state>`).

- Capture the other buttons on `/dev/vuc_key3`, as was done for the knob:
  mute, source, next/previous track, home, the steering-wheel keys. Write
  them into `VUC_SIM.md`.
- Add a panel of buttons beside the live view, to drive the head unit from
  the PC.
- The same key list lets swipe gestures do more than volume, e.g. a
  two-finger swipe for next track (nac-topswipe).

## 3. Your own app in Connected Apps (larger)

The browser engine loads JavaScript plugins that give pages access to the
car. They are listed in `[Plugin] activated` of the browser's
`settings.ini`, editable in the Browser tab:

| Plugin | JS name | Library |
|---|---|---|
| VehicleJsPlugin | `Car`, `AIRQ` | libBrwVehicleJsPlugin.so |
| RadioJsPlugin | `Radio` | libRadioServicesPlugin.so |
| MediaJsPlugin | `Media` | libMediaJsPlugin.so |
| MediaConfigJsPlugin | `MediaAudio` | libBrwMediaPlugin.so |
| HmiJsPlugin | `HMI` | libBrwHmiJsPlugin.so |
| PhoneJsPlugin | `Phone` | libBrwPhoneJsPlugin.so |
| NavigationJsPlugin | `Navi` | libNaviJsPlugin.so |
| SystemJsPlugin | `System`, `Device` | libBrwSystemJsPlugin.so |
| TestingJsPlugin | `Testing` | libBrwTestingJsPlugin.so |

A page kept on `/Data` and opened with `file://`, through **Browser: open a
URL**, could be a small dashboard on the head unit itself: speed, fuel,
outside temperature, media info.

- First find out what each plugin exposes: from the libraries, or by
  listing the objects from a test page.
- `http` isn't in `enabledOnlyProtocols`; `https`, `data`, `file` and `ws`
  are.
- **Local files (tested 2026-11-16):** a page loaded from `file://` can
  read any file it knows the name of with `XMLHttpRequest`
  (`file:///etc/hostname` worked). Folders return nothing (no directory
  listings). `<input type="file">` does nothing: the PSA browser overrides
  `chooseFile` (`/usr/bin/WebBrowser`, `CPageView`) and no picker opens. For
  browsing files, the page needs a helper on the NAC (e.g. the local server,
  idea 6).

## 4. Live vehicle data on the PC (medium; overlaps with the CAN research)

**Verified:** the driver (`ntw.ko`) copies all traffic between the NAC and
the VUC to `/dev/vuc_spy` (0x26), without taking anything from the other
readers. A 5 s bench capture with `nac-vucspy` had every `vuc_can` frame at
its full rate (`0x0E6` every 100 ms) and the VUC's text log. So a CAN
monitor is a reader on `vuc_spy` that unwraps channel 02, plus a relay to
the PC (or a WebSocket, like `nac-serialws`, for a Connected Apps page):
no LD_PRELOAD tap, no root fs change. Format: `nac_src/VUC_SIM.md`,
"Capturing real messages"; details in `CAN.md` (not in the repo).

**Done for the PC: the VUC tab (F11)** streams `nac-vucspy -t 0 -k` over
SSH (`nac_manager.canmon`, `tui/can.py`), one stream for two views:
**CAN** (one row per ID with count, period and the data, changed bytes
highlighted) and **Channels** (one row per VUC channel and direction, e.g.
"from 05 vuc_key", "to 81 vuc_sys", with the last message). Each has a
change log ("Only new values" hides cycling/multiplexed payloads like
`0x120`'s); the VUC's text log on request. Seen on the bench: the NAC sends
`0C 32` to `vuc_sys` every 5 s. Still to do: recording to a file, and the same stream for a
Connected Apps page. The VUC forwards most CAN IDs only when their data
changes (plus once at the start); only `0x0E6`, `0x0F6`, `0x120` come
periodically. With the simulated BSI changing values, 26 IDs showed up (see
`CAN.md`).

## 5. Smaller ones

- **Health on the Dashboard:** uptime, memory, CPU load (often around 4),
  browser restarts.
- **Save and restore everything this tool changed on the NAC, in one go:**
  the browser's `settings.ini`, `topswipe.conf`, the SSH files and the boot
  hook.
- **Home page for Connected Apps:** set `[BrowserSettings] startUrl`, so
  the browser opens a chosen page after a reboot (check whether it is used
  when no page is restored).

# Native programs on the NAC

Built like nac-topswipe: static ARM builds (`nac_src/`, `BUILD.md`,
`tools/build_nac.py`), running as root, started at boot from
`/Data/mnt-wt/custom/start.d/`.

## 6. A small server on the NAC: HTTP / WebSocket (the base for several others)

A native daemon offering, through one network API, what the manager now
does with shell commands:

- inject keys and turn the knob (`/dev/vuc_sim`);
- set the volume, open a URL in Connected Apps;
- take a screenshot, read status.

Uses:

- The PC tool could use it instead of long shell commands (faster than the
  UART, no 1000-byte line limit).
- A phone on the same Wi-Fi could be a remote.
- A Connected Apps page could reach it at `ws://localhost` (`ws` is allowed):
  pages then get what the JS plugins don't give, such as key presses or raw
  vehicle data. This is the missing piece for idea 3.

Needs authentication (at least a token), and listening only on chosen
interfaces.

## 7. A native overlay on the screen (Wayland)

The apps draw through Wayland with `ivi-shell` (the browser service runs in
the `ivi-shell` group). A small client with its own surface on a top layer
could show a clock, a gauge, notifications or a key-press preview without
touching the HMI.

- Link against the NAC's own `libwayland-client`, or build it statically.
- Find a free layer and surface ID.
- Harder, but the only way to draw something of our own outside the
  browser.

## 8. A home Wi-Fi bridge: MQTT / Home Assistant

When the car joins the home Wi-Fi, a daemon publishes its state (volume,
source; mileage, fuel and position once the CAN data is decoded) and could
take simple commands back. Useful once idea 9 is in place.

## 9. A trip and data logger

Record decoded vehicle data, and GPS if the navigation exposes it over
D-Bus, to `/Data` or USB; export as CSV or GPX. Depends on the CAN research
for the vehicle data.

## 10. A general gesture engine (nac-topswipe, extended)

Turn the swipe helper into a configurable gesture daemon: edge swipes,
two-finger swipes, long presses, each mapped to a key (idea 2), a D-Bus
call or a URL. Most of the input handling is there already.

## 11. A faster live view

A native screen grabber that sends only the changed parts, instead of the
shell agent (`liveview_agent.sh`). Remote control would be smoother.

## 12. A boot helper

Get SSH reachable sooner after a reboot: find out why the Wi-Fi takes about
4 minutes to come back (idea 1), and help it along.

## 13. OBD data from an ELM327 over Bluetooth SPP

**Works by hand:** an ELM327 clone ("OBDII") was found, paired (PIN 1234),
connected to the `COM1` SPP port over D-Bus and answered on `/dev/pts/0`
(`ATZ` → `ELM327 v1.5`, `ATRV` → `11.4V`). The link doesn't reconnect by
itself after a drop or a reboot, but a recipe brings it back.

Next: two native parts. `nac-serialws`, a plain serial ↔ WebSocket
passthrough (the browser has no Web Serial, QtWebKit 5.5; no OBD logic in
it, web apps do the rest), and `nac-btspp`, a dongle manager (list, find,
pair, connect, keep connected) with a localhost JSON API. Then a Task to set
up a dongle, and a test page in Connected Apps. The procedure, the
reconnect recipe, the design and the open questions:
`nac_src/BLUETOOTH_SPP.md`.

## 14. Play videos from USB while parked

Nothing on the NAC plays video files today, but the hardware can.

What's there (looked at only, read-only):

- **Hardware decoder:** the i.MX6 VPU (H.264, MPEG-4, …): `/dev/mxc_vpu`,
  module `mxc_vpu`, library `/usr/lib/libvpu.so.4` (NXP imx-lib). Software
  decoding isn't an option: the CPU load is already around 4.
- **Display paths:** extra framebuffer planes `/dev/fb1–3`, the IPU video
  output `mxc_vout` (`/dev/video16–19`, V4L2 output with hardware scaling),
  and Wayland with `ivi-shell` + EGL (`galcore`), as Android Auto and
  MirrorLink use.
- **Missing:** a player. GStreamer is 0.10 with only its core plugins (no
  demuxers or decoders); no ffmpeg; `MediaApp` has no video support.
- **USB:** drives are mounted automatically, read-only;
  `backup_usb.find_usb_drives()` already finds them.
- **"Only when parked":** `com.contiautomotive.sensor` offers
  `getDrivingState` and the signal `drivingStateChanged`
  (`libAfwSensorFwService.so`; the media app's `CDCanDriver` uses it).

Steps:

1. **Cheap test first:** open a video from USB in Connected Apps ("Browser:
   open a URL", `file:///…/video.mp4` or a page with `<video>`). Probably
   fails, since the browser's HTML5 video most likely relies on that
   GStreamer.
2. **Native player, video only:** a small MP4 reader → H.264 into the VPU
   through `libvpu` (headers from NXP's open-source imx-lib matching
   `libvpu.so.4`, linked against the NAC's library) → frames on the
   `mxc_vout` output (simplest; may clash with the compositor) or a Wayland
   ivi surface (cleaner, more work). Stop when `getDrivingState` says the
   car moves.
3. **Sound (the hard part):** audio goes through the NAC's AudioManager,
   which routes sources. Either register as a source there, or play through
   ALSA/PulseAudio directly, which may clash with radio and media.

Unknown: whether `mxc_vout` or the spare planes are free while the HMI
runs, and which formats the VPU accepts in this setup.

Look first: the NAC also has `/usr/bin/media-player`, `avutility-player`,
`xslim-player` (and `ipod-player`, `msc-player`). Check what they can play
before writing an own player. The media HMI has a video screen
(`MediaHMI.sltOpenVideoScreen`, `sltOpenVideoAPPScreen`) and the
compositor knows a `CinemoVideo` surface (Cinemo media framework): there may
be a built-in video player that is only switched off (see
`nac_src/HMI_SLOTS.md`).

## 15. Own screens in the HMI

How the HMI is built (looked at only, read-only):

- **Every screen area is its own Qt 5.5 program,** started by systemd and
  drawing through Wayland (`-platform wayland`): `RadioApp`, `MediaApp`,
  `SettingsApp`, `NavigationApp`, `AndroidAutoApp`, `MirrorApp`, … in
  `/usr/bin/ovip/<Area>/`. Units like `ovip-sys-hmi-settings.service`:
  `Type=notify`, `WatchdogSec=120s`, `QT_PLUGIN_PATH` with
  `/usr/lib/ovip/AppFwk/{Core,Domains}` and `/usr/lib/ovip/UIFramework`.
- **`UIFwkMasterProcess` and `SurfaceManager`**
  (`/usr/bin/ovip/UIFramework/ZoneManagement/SurfaceManager`) decide which
  app's surface is shown. Screen areas: `/usr/share/ovip/ScreenManager/
  ScreenAreas.ini` (full screen, under the status bar, …, for SD/HD/WHD).
- **Screens are compiled in:** each app's QML (`SETTINGS_0003SkinLogic.qml`,
  …) is a resource inside its library, e.g.
  `/usr/lib/ovip/Settings/SettingsHMILib/libSettingsHMILib.so`. Changing them
  means patching binaries.
- **Shared QML is plain files** in `/usr/lib/qt5/qml`: widgets (`OVIPWidgets`,
  `UiKit`, `BaseWidgets`, `LayerWidget`) and car APIs (`RadioApi`,
  `MediaApi`, `ClimateApi`, `SettingsApi`, `PhoneApi`, `PortalBrowserApi`,
  …). An own app could use them and look native.
- **UI framework plugins:** `/usr/lib/ovip/UIFramework/` (HMIApplicationBaseClass,
  HMIMasterClientLib, ScreenManager, ZoneManagement, LayerWidget) and status
  line / group plugins in `/usr/lib/ovip/GroupsPlugins/`.
- **D-Bus:** `org.ovip.uifwk`, `org.ovip.uifwk.screenmanagerserver`,
  `org.ovip.uifwk.hmilc`. The only extension point found,
  `com.ovip.uifwk.internalApplicationService`
  (`sltAddNotificationListItem(v appId, i id)`, `sltAddStatusLineGroup(i)`,
  signal `sgnNotificationListItemTriggered`), works only for apps the HMI
  knows: no custom content.

Ways in, easiest first:

1. **The browser** (works today): HTML in Connected Apps.
2. **A native overlay** (idea 7): an own Wayland surface on top.
3. **Take over an unused app's slot**, e.g. MirrorLink: the HMI keeps its
   screen (`MirrorApp`), `libMirrorLinkHMIGroupPlugin` and a projection
   surface that `conn_mirrorLink.out` fills. But on this car MirrorLink is
   coded off ("MirrorLink is not coded as available", `MirrorApp` exits),
   so there's no menu entry to reuse without changing the coding. And
   MirrorLink and CarPlay are either/or in the coding: coding MirrorLink on
   switches CarPlay (on now) off. See `nac_src/HMI_SLOTS.md`.
4. **Patch the shared QML widgets:** affects every app; breaks with
   firmware updates.

Unknown: a Qt 5.5 cross-build setup (linking against the NAC's Qt), the
surface and layer IDs, and the protocol between apps and the master
(`HMIMasterClientLib`).

## 16. Side panels that open other apps

The 320-pixel panels left and right of the screen (notifications,
settings, A/C, and empty areas) are drawn by `HMIInternalApplication`. The
HMI services can open their screens over D-Bus (Media, Video, Climate,
Drive, Phone, Settings, Connected Apps; verified for Media and Connected
Apps). A tap-zone daemon, like nac-topswipe, could watch taps in chosen
panel areas and call those. Details and options: `nac_src/HMI_SLOTS.md`.

## 17. Custom POIs in the navigation (OV2)

The map is TomTom NDS 2.4.3 (SQLite with a `ZV` page wrapper, signed
package, read-only partition): custom maps aren't realistic. But NavKit
reads TomTom **OV2** POI lists, a simple open format.

**Parked (2026-11-16).** OV2 files are read (from NavKit's own folders, and
as `navigation/poi` content such as the Peugeot dealers folder, tested
through an in-memory overlay of the map), but none showed on the screen:
the POI menu only shows the map's fixed category tree, and the Peugeot
entry asks NavKit for category 1282, which the OV2 content never becomes.
To pick it up again: decompile how NavKit builds its POI categories (where
1282 comes from), or trace the HMI's "personal POI" feature. Everything
tried, and how: `nac_src/NAV_MAPS.md`.

## 18. Working with the PSA VAN/CAN bridge (ESP32)

The bridge (a separate project, PSAVanCanBridgeNext) feeds the NAC's CAN bus
from an older car and serves a web app into Connected Apps over WebSocket.

1. **Done: what the bridge sends next to what the NAC receives.** VUC tab
   (F11) → "Bridge" switch → **Bridge ↔ NAC** view (`nac_manager.bridge`:
   stdlib WebSocket client for the bridge's monitor `ws://<host>/ws?monitor=1`,
   `POST /api/setmonitor` destination/outgoing; `canmon.LinkCompare`).
   Per ID: status, forwarding (periodic / on change / not forwarded), both
   data with differing bytes in red, delivered/missed, latency; a log of
   each bridge change and whether the NAC got it. `[bridge] host` in
   config.toml. Automated check: `python tools/bridge_e2e.py [--set
   Field=value]` drives the bridge's car state (`POST /api/carstate`) and
   reports which changes reached the NAC and how fast.
   Seen on the bench: periodic `0x0E6`, `0x0F6`, `0x120`, `0x128`; on change
   `0x036`, `0x0B6`, `0x161`, `0x168`, `0x276`; **`0x21F` (steering-wheel
   radio controls) never reaches `vuc_can`: the VUC turns its buttons into
   key messages** on `vuc_key` (a volume+ press gave `01 0c 00/10/05/09`, the
   same as a knob notch; see `nac_src/VUC_SIM.md`). The comparison follows
   each `0x21F` press into its `vuc_key` key instead (status "as keys"; the
   key table is in `nac_src/VUC_SIM.md`).
   `bridge.multimedia(host, "volumeUp")` (the bridge's app API,
   `POST multimediaControl`) makes such presses for tests.
   Changes get through in ~10–60 ms after the bridge reports them (the
   bridge's monitor runs ~20–60 ms behind the NAC's copy). Car-state values
   set through the API revert after ~0.3–0.6 s while the source bus is
   active (the source side overwrites them).
2. **A NAC-side agent the web app can use when present** (rooted NACs; idea
   6): keys/volume (`vuc_sim`), opening HMI screens, `vuc_spy`, browser
   settings, the ELM327 passthrough; hidden on stock NACs.
3. **NAC → bridge:** navigation, media, phone data from the WebPortal JS
   APIs (or the agent) to the bridge, for the old car's displays.
4. **Bridge → NAC actions** through the agent: old-car buttons as NAC keys
   or screens, warnings as pop-ups.
5. **One tool for both:** find the bridge, show its car state/config, OTA
   (`POST /api/update`), a Task to make its loader the browser's start page.

## Cautions for anything native

- **CPU and memory:** the load is often around 4, and the browser is
  restarted above 200 MB (`irreversibleMemoryThreshold`). Keep daemons
  light.
- **System channels:** leave `vuc_sys`, `vuc_pers`, `vuc_dia` and
  `vuc_lcevent` alone (power, persistence, diagnostics, lifecycle).
- **Distraction:** keep anything drawn on the screen while driving
  minimal.
