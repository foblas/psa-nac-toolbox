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

Key injection through `/dev/vuc_sim` works (see `docs/research/VUC_SIM.md`), but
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
no LD_PRELOAD tap, no root fs change. Format: `docs/research/VUC_SIM.md`,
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

Built like nac-topswipe: static ARM builds (`nac/`, `BUILD.md`,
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

**Done (2026-11-20):** `nac-liveview` (`nac/tools/liveview/`) replaced the
shell agent: changed tiles only, its own deflate on 4 threads, 5-bit colour
by default. Still possible: a lighter idle check (compare raw rows instead
of converting them), or sending tiles to the browser instead of whole rows.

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
`docs/research/BLUETOOTH_SPP.md`.

The first use case is Telecoding through a NAC-side WebSocket. A later web
app task adds the ESP32 / ELM327 selector and the adapter scan, PIN and
reconnect UI. See [the Telecoding design](../research/BLUETOOTH_SPP.md#telecoding-through-an-elm327).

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
`docs/research/HMI_SLOTS.md`).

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
   switches CarPlay (on now) off. See `docs/research/HMI_SLOTS.md`.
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
panel areas and call those. Details and options: `docs/research/HMI_SLOTS.md`.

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
tried, and how: `docs/research/NAV_MAPS.md`.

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
   same as a knob notch; see `docs/research/VUC_SIM.md`). The comparison follows
   each `0x21F` press into its `vuc_key` key instead (status "as keys"; the
   key table is in `docs/research/VUC_SIM.md`).
   `bridge.multimedia(host, "volumeUp")` (the bridge's app API,
   `POST multimediaControl`) makes such presses for tests.
   Changes get through in ~10–60 ms after the bridge reports them (the
   bridge's monitor runs ~20–60 ms behind the NAC's copy). Car-state values
   set through the API revert after ~0.3–0.6 s while the source bus is
   active (the source side overwrites them).
2. **A NAC-side agent the web app can use when present** (rooted NACs; idea
   6): keys/volume (`vuc_sim`), opening HMI screens, `vuc_spy`, browser
   settings, the ELM327 passthrough; hidden on stock NACs. Design
   (2026-11-17):

   **What root adds over the CAN side.** For car data, almost nothing: the
   bridge sees every frame, more than the NAC (the VUC forwards only a
   filtered set to `vuc_can`, ~9 IDs on the bench). Root adds the NAC's own
   side: control of the head unit (keys and panel keys through `vuc_sim`, HMI
   screens over D-Bus, volume, source, screenshots); the NAC's own data
   (navigation guidance and position, media, phone, settings, coding; some is
   in the WebPortal JS APIs without root); work while the browser is closed
   (logging, MQTT, alerts); local hardware (Bluetooth SPP/ELM327, which gives
   engine data an old car's comfort bus lacks; USB; storage); any HTTP(S)
   through a local proxy, not only WebSocket; drawing outside the browser
   (overlay, video). **Bridgeless** matters for cars with a factory NAC on
   native CAN, but is limited to what the VUC forwards: look at
   `/dev/vuc_canspy` first (unexplored; maybe a fuller CAN copy).

   **The agent speaks the bridge's protocol.** A native daemon on
   `ws://127.0.0.1:<port>` (with a token) implementing two contracts the
   bridge (and its PC test server) already has: the app download (bootloader
   + `chunks-v1` bundle transfer, `docs/WEBSOCKET-APP.md`) and the app API
   (`{method, path, data}`), starting with `GET carstate.json`. To the
   dashboard it is just another bridge (`socketBridge.js` is already
   swappable: socket / demo).

   **One web-app codebase, two builds** (no duplicate code, no growth on the
   ESP32):
   - core: today's bundle (under the 256 KiB limit), served by the bridge;
   - NAC extensions: a second webpack entry in the same repo that doesn't
     bundle Preact or the shared components again but uses what the core
     exposes (a small `registerPage` + API-version contract).

   At start-up the core probes the agent; if it's there, it loads the
   extension bundle from it and adds those pages (keys, screens, ELM327,
   logs). Stock NACs see no change. Extensions are installed by the manager
   or downloaded by the agent, never stored in the bridge's flash.

   **Bridgeless mode:** the browser's start page points at the agent, which
   serves core + extensions and answers `carstate.json` itself. The CAN →
   car state decoding was meant to be reused from the bridge repo: its C++
   handlers (`Parse()`, `CarState`, `CarStateJson`) build natively on the PC
   (`PSAVanCanBridgeNative.vcxproj`). But (checked 2026-11-22) the AEE2010
   handlers for the car frames the NAC receives have empty `Parse()` bodies;
   the bridge only generates them. See WEBAPP_ROADMAP.md, Phase 6.

   **Bridge + agent:** the core page talks to both: car data from the
   bridge, NAC actions from the agent (items 3 and 4).

   Order: (1) look at `vuc_canspy`, (2) a minimal agent: app download +
   `carstate.json` from a few decoded IDs, (3) the extension contract in the
   web app, (4) the rest.
   **Can a stock (rootless) NAC keep the web app itself?** (checked
   2026-11-17, so the bridge would only need a pre-loader.) **No, not beyond
   20 KiB:**
   - The bridge's start page is a `data:` URL, an opaque origin: from it
     localStorage, sessionStorage, WebSQL (`openDatabase`) and cookies all
     throw `SecurityError: DOM Exception 18`, and there is no IndexedDB
     (bench probe). The profile enables them (5 MB quotas) only for real
     origins.
   - The one store a page can write is `System.Settings` (QSettings,
     `/Data/mnt-wt/PortalBrowser/node/WebBrowser.ini`). `Save()`
     (`CSystemJsObject::Save`, `libBrwSystemJsPlugin`) writes
     `/tmp/WebBrowser.ini`, compares its size with **20480 bytes for the
     whole file** (all keys) and emits `NotSaved` ("file size excided")
     above it. Bench: a 16 KiB value was saved, 19 KiB and up stayed in
     memory only. Enough for a pre-loader (`L`, the installed loader, is
     ~1.5 KB), not for the app (~200 KiB). The copy to `/Data` also lags
     behind `/tmp` (later small saves didn't reach it at once; timing not
     worked out).
   - An https origin (AppCache + localStorage, `URL_PSA` →
     `https://…`) would solve it, but **a stock NAC can't load public https**:
     `importCertificates=` is empty, `/usr/lib/ssl/certs` is empty (no
     system CAs) and `sslErrorHandling=0` rejects on any SSL error without
     asking. Only PSA's own CAs exist (`/Data/mnt-wt/public/efs/
     SecurityFwkInstaller/ca/`), and the stock profile doesn't even import
     those. (The bench's `settings.ini` is not stock: `http` allowed,
     `sslErrorHandling=1`, the PSA CA imported.)
     **Tested 2026-11-17** with `tools/https_probe` hosted on a Let's
     Encrypt site, browser switched to stock values (https-only, reject):
     "SSL handshake failed". Also with SSL errors accepted
     (`sslErrorHandling=1`), and also for https://example.com: the
     browser can't complete TLS with any public site, while the NAC's
     `openssl s_client` (1.0.2k) connects fine (TLS 1.2, AES256-GCM) and
     only reports the missing issuer. So the problem is in the browser's
     own TLS setup (it calls `QSslConfiguration::setLocalCertificateChain`
     and `setCaCertificates` on the default configuration; not traced
     further). Public https is out for stock NACs.
   - **What works: a `file:` start page on a USB stick** (tested
     2026-11-17 with `tools/https_probe/index.html` placed where a stick is
     mounted, also with the stock browser settings). The NAC mounts FAT
     sticks read-only at `/media/<volume UUID>` (`50-mount-usb.rules`;
     labels are ignored), so the start URL is e.g.
     `file:///media/1234-ABCD/n/index.html`, well under `URL_PSA`'s 100
     bytes. A `file:` page gets:
     - the native bridges (`System.Settings` etc.);
     - localStorage: 1 MB fit (as much as asked; the quota is 5 MB),
       persisted across loads and a browser restart;
     - WebSQL: works, persisted;
     - `ws://` to the bridge (`carstate.json` answered).

     Limits:
     - The stick must be in at every start. A `data:` page can't hand over
       to a `file:` page: navigation and iframe are both blocked, so the
       bridge's start page can't say "use the stick if it's there", and
       without the stick the start page is an error page.
     - The path depends on the FAT volume UUID (changes on reformat).
     - USB ports: a stick in the port may be in the way of CarPlay / phone
       charging on cars with one port.
     - The `file:` origin's storage is shared with the stock portal
       (`file:///usr/share/brw/local/index.html`, which keeps its own
       `PSA_*` keys there): use namespaced keys, never clear it.

     **Confirmed with the real stick (2026-11-18):** same results from
     `file:///media/19F1-0940/nac-probe/index.html` on the user's stick.
   - **All `file:` pages share ONE internal, persistent storage origin**
     (2026-11-18). A marker written to localStorage AND a WebSQL row written
     by the page on the stick (`file:///media/.../writer.html`) were both
     read back by a different file: path (`file:///tmp/reader.html`). So the
     browser treats every `file://` URL as one origin; its localStorage and
     WebSQL live in the browser's own userdata on internal flash
     (`…/userdata/brw/uid0bcid0/temp/{LocalStorage,Databases}`), ~5 MB,
     surviving browser restarts. **This splits the problem in two:**
     - *the app payload* (up to ~5 MB) can live in internal file: storage,
       so it does NOT need the stick after a one-time install, and any
       file: page can read it back;
     - *only a tiny permanent entry HTML on internal storage* is still
       missing (the open problem below).
   - **Which file types the browser runs as a page** (2026-11-18, by
     extension): scripts execute in `.html .htm .xhtml .xml .svg .xsl`;
     `.txt .js .css .jpg .log` and no-extension open but don't run scripts;
     `.json .ini .vcf .db .dat` don't open at all. So a permanent entry
     point need not be named `.html` — an `.svg`/`.xml`/`.xsl` the browser
     opens by `file:` path would also bootstrap.

     **The open problem: a permanent entry on internal storage, without
     root.** The app payload is solved (file: storage). What's left is a way
     to run our code at boot without the stick. The browser runs a page only
     by **extension** (`.html .htm .xhtml .xml .svg .xsl`); it does not
     content-sniff (2026-11-18: a no-extension file isn't opened at all,
     even with SVG/XML content; SVG bytes named `.png`/`.jpg` open as a
     broken image, no script). So any route has to end in either a
     script-extension file at a fixed internal path, or a page that already
     runs and loads us.

     **Routes checked 2026-11-18 (both the ones suggested, ruled out):**
     - *Browser custom error page* (`[ErrorLogger] customErrorPagePath=`):
       dead end. The stock value is a placeholder
       (`/mnt/userdata/browser/uidXaidY/errorlogger/errorpage.html`,
       `uidXaidY` literal, `/mnt/userdata` doesn't exist), `errorPageEnabled`
       is `false`, nothing populates it, and enabling/pointing it needs an
       `settings.ini` edit (root). No better than a rooted drop.
     - *User profile picture import*: the picture lands at a **fixed
       writable internal path**, `/Data/mnt-wt/ovip-sys-hmi-settings/node/
       profilePicture{1,2,3}` (empty 0-byte placeholders until a user sets
       one; the picture browser is `SettingsApi::openPictureScreen` /
       `CUserPictureProvider::requestImage(path,QSize,QSize)` → resized, so
       likely re-encoded). But the stored file has **no extension**, so the
       browser won't run scripts in it even if we could place SVG bytes.
       Dead end for an entry page. (Still a useful proof that a stock,
       non-root action copies user bytes from USB to a fixed internal path —
       just renamed without a usable extension. No other such import found:
       no binary builds a `.html/.svg/.xml/.xsl` path under writable
       storage, and there's no USB→/Data copy in the binaries.)

     **The promising route (found 2026-11-18, not yet tried): ride the
     stock portal's own front-app cache.** `usr/share/brw/local/index.html`
     + `js/scripts.min.js` (the always-present portal on the ROM, a `file:`
     page sharing our storage) is a caching loader: it stores the
     downloaded front app in localStorage (`opaFront.saveHtml`:
     `setItem("FRONT_SRC_HTML", data); $("#divPortalContainer").html(data)`;
     scripts/css cached under the `FRONT_SRC` prefix by path), and on
     startup, when `FRONT_DOWNLOADED` is set and `PSA_FRONT_VERSION`
     matches, renders the app **from localStorage** via `loadScriptsAndStyles`
     — injecting and running the cached HTML/JS/CSS. It also reads
     `PSA_PORTAL_BASE_URL` / `PSA_NAC_COUNTRY` from localStorage (overriding
     the hard default `https://appsportal.p3cs.com`, which a stock NAC can't
     reach anyway). All of these keys live in the shared `file:` localStorage
     we can write from the stick's file: page in a one-time install. So:
     pre-seed `FRONT_SRC*` (+ `FRONT_DOWNLOADED`, `PSA_FRONT_VERSION`,
     `PSA_NAC_COUNTRY`) with our app, point `URL_PSA` at the stock portal
     page, and it would run our app at every boot with no stick, no network,
     no root. **To verify next:** the exact key set and manifest shape
     `loadScriptsAndStyles` expects (`frontScripts`/`frontCss`/`sharedScripts`
     lists + `FRONT_SRC_<path>` entries); whether the startup **update-check**
     network call (it GETs an update service for `frontversion`) blocks
     rendering when it fails offline, or whether `FRONT_DOWNLOADED` lets it
     use the cache; and the connectivity-off path (`connectivityOffEvent`
     may just `displayError`). If the offline path refuses the cache, this
     needs the bridge reachable at boot to answer the version check, but
     still never serves the bundle.

     **Traced in full 2026-11-18 — it works, but the boot gate blocks it on
     stock.** The cache render is real: `front.loadPortal` with
     `updateFrontSources` false does
     `$("#divPortalContainer").html(localStorage["FRONT_SRC_HTML"])` then
     `loadScriptsAndStyles`, and `asyncFileLoader` + `saveResource` inject
     every cached resource as `<script>localStorage[path]</script>` /
     `<style>…</style>` — so a primed cache runs with no network. The cache
     keys are: `FRONT_SRC_HTML` (the body HTML), and **the raw file path as
     the key** for each script/css (e.g. `js/nac.min.js` from
     `utilsPgen.getApi()` = `js/<target>.min.js`, `css/<disp>/<brand>/
     <theme>.min.css` from `getCss()`, plus the `frontScripts`/`frontCss`/
     `sharedScripts`/`sharedCss` manifest lists), with flags
     `FRONT_DOWNLOADED`, `PSA_FRONT_VERSION`, and `PSA_NAC_COUNTRY`
     (stored as `__NONE__` until a country is chosen).

     **But the boot sequence gates it twice, and stock can't pass both:**
     `initGenericPortalSecondPart` → `Device.GetInternetStatus()`:
     - **false (offline):** `displayError("connectivityError")` and renders
       nothing. So no stick-free offline boot from cache.
     - **true (online):** `front.updatePortalURLAndServicesPath(check…)` does
       an **XHR to `PORTAL_BASE_URL+UPDATE_PATH`** (default
       `https://appsportal.p3cs.com`, overridable via localStorage
       `PSA_PORTAL_BASE_URL`/`PSA_UPDATE_PATH`). Only on XHR **success** does
       it proceed to `loadPortal`; the error branch calls
       `errorOccuredDisplay()` and stops (it just avoids forcing a
       re-download when `PSA_FRONT_VERSION`+`FRONT_DOWNLOADED` are set).
       And if the XHR reaches the **real** PSA server, the returned
       `frontversion` won't match our cache → `updateFrontSources=true` →
       it re-downloads the real front, wiping our cache.

     So to render our cached app the update XHR must hit an endpoint **we**
     control that returns our `frontversion`, reachable under stock rules:
     `https` (needs a cert the NAC trusts — only PSA's chain; ours fails,
     proven), plain `http` (blocked by `enabledOnlyProtocols`), or `file:`
     (needs a file at a path → stick or a dropped file). The bridge can't
     MITM `appsportal.p3cs.com` either (no PSA private key). Bench check
     (2026-11-18): `Device.GetInternetStatus()` = **true**, country
     `__NONE__` — so a connected car passes the first gate but hits the
     update-XHR wall; an offline car fails the first gate. Same two walls as
     the direct-https route.

   **Overall conclusion (2026-11-18).** There is no stock, non-root way to
   boot our own app on the NAC without the stick:
   - the browser runs a script page only from a real file with a script
     extension (`.html/.htm/.xhtml/.xml/.svg/.xsl`), and no stock,
     non-root mechanism writes such a file to a fixed internal path we can
     target (profile-picture import gets closest — fixed writable internal
     path — but renames to no extension and re-encodes);
   - every network route to our own content needs `http` (blocked) or a
     NAC-trusted `https` cert (only PSA's; ours fails), so neither the
     direct load nor the stock-portal update check can reach us;
   - the NAC's own persistent store the app could live in (the shared
     `file:` localStorage/WebSQL, ~5 MB) can only be entered from a `file:`
     page, which again needs the stick or a dropped file.

   **What this leaves:**
   - **Rooted NAC (one-time):** drop a ~1 KB entry `.html` at a fixed
     internal path and point `URL_PSA` at it. Thereafter stickless and
     rootless: the app payload lives in `file:` storage (up to ~5 MB),
     updated over `ws://` from the bridge; the bridge serves only its API.
     Cleanest if any root access is available once.
   - **Non-rooted NAC, `System.Settings` launcher (proven, see
     `C:\GIT\NAC_RE_codex_prompt`):** the `data:` origin has no localStorage,
     but `System.Settings` (the native QSettings bridge) IS accessible and
     holds **≥64 KiB per value**, persists across reboot (confirmed EXP-0090).
     The working chain:
     `URL_PSA` (100-byte `data:` bootstrap, e.g. 71 bytes:
     `data:text/html,<body onload=document.write(System.Settings.Value('L'))>`)
     → loader in key `L` (can hold the full app HTML/JS) → boots offline.
     For online update: the bootstrap carries a host
     (`H='0xc0a86403:80/a/';eval(System.Settings.Value('L'))`, 82 bytes),
     the loader in `L` shows "Loading…" and connects `ws://<H>`, the server
     delivers the real app via `eval`. Seeding is done over the existing
     WebSocket command channel (`SetValue('L',…)+Save()`). **End-to-end
     user-confirmed** (EXP-0046 through EXP-0094). Limit: `URL_PSA` itself
     still needs a one-time diagnostic write (not yet browser-writable).
     The whole-file INI cap (~20 KiB for ALL keys) limits the app to
     ~16–18 KiB (a pre-loader, not the full app); the full app still comes
     from the bridge or from `file:` localStorage (5 MB) on rooted units.
   - **Non-rooted NAC, browser exploit path:** the WebKit
     memory-corruption / ROP / localhost-httpd research has moved to
     [`docs/research/BROWSER_SECURITY_RESEARCH.md`](../research/BROWSER_SECURITY_RESEARCH.md).
     It's a dead end for app delivery; the clean non-root path is the
     `System.Settings` launcher above.
   - **Non-rooted NAC, bridge-serves model (fallback):** if the above
     routes don't apply, the bridge serves the app each boot over `ws://`.
     The size problem stays on the bridge (see flash budget below).
   - Also ruled out: a `data:` page navigating or framing `file:` URLs
     (blocked, so a `data:` loader can't reach file: storage either — the
     loader must itself be a file: page); browser downloads (only the media
     plugin's `CResourceDownloader`; no "save file"); the Testing JS plugin
     (only runs code sent over D-Bus from outside, no listener wired:
     EXP-0100, re-confirmed 2026-11-17 from HTTP page — `executeCode` is
     a no-op in page context).

   **The bridge's flash budget (measured 2026-11-18).** Chip: **4 MiB**
   (`CONFIG_ESPTOOLPY_FLASHSIZE_4MB`, esp32-c6-devkitm-1). Partitions
   (`partitions.csv`): `app0` 1.25 MiB + `app1` 1.25 MiB (the two OTA slots)
   + `littlefs` 1.375 MiB + nvs/otadata/coredump. Firmware (with the web
   assets compiled in via `gzipped_webpage_data.h`) is ~1.24 MiB, i.e. ~67
   KiB free in a 1.25 MiB app slot. The whole web bundle is only **~83 KiB
   gzipped** (`app.js` 206 KiB → 64.5 KiB gz; css/html the rest). So it's
   not the web app eating the flash — it's the firmware code, and the app's
   growth is choked because it shares the nearly-full app slot (and is
   duplicated into both OTA slots).

   **Firmware vs littlefs is NOT the same free space** (the point that
   matters): compiled in, the app competes for the ~67 KiB left in the app
   partition and is copied into both OTA slots; on `littlefs` it has the
   whole 1.375 MiB data partition (holds only `settings.json` today),
   stored once, not per OTA slot. So moving it lifts the app's growth room
   from ~67 KiB to ~1.3 MiB gzipped — roughly **4–5 MiB uncompressed**,
   ~15–20× today's bundle. Not cosmetic.

   **But 4 MiB is the hard ceiling** (the user's real objection): on this
   chip the app can't exceed ~1.3 MiB gzipped no matter where it sits,
   because firmware + OTA already claim 2.5 MiB. To lift the ceiling itself:
   - **Bigger flash chip** — an 8 or 16 MiB ESP32-C6 module (e.g.
     C6-WROOM-1 in an 8 MiB variant) is a near drop-in: bump
     `CONFIG_ESPTOOLPY_FLASHSIZE`, grow `littlefs` in `partitions.csv`
     (upload already uses `--flash_size keep`). ~1–2 € of BOM for 4–12 MiB
     of app space. The clean fix if the app must grow large.
   - **Single app partition (drop A/B OTA)** — frees 1.25 MiB to give to
     `littlefs` (→ ~2.6 MiB) on the existing 4 MiB chip, at the cost of
     safe/rollback OTA. A software-only option if a bigger chip isn't wanted.
   - **Stream from the internet via the bridge** — if the bridge has its
     own uplink, it fetches the app from a URL and relays it over `ws://`
     to the NAC, storing nothing on flash. Needs the bridge online; more
     moving parts.
   - **Rooted NAC** — app lives in the NAC's `file:` storage (~5 MiB), off
     the ESP32 entirely; bridge serves only the API (see the stickless note
     above). Only for rooted units.

   Regardless of the ceiling, **move the bundle to `littlefs` now**: the
   firmware keeps the bootloader/pre-loader and the transfer code and serves
   the bundle from `/littlefs`; the app updates on its own (uploaded from
   Setup on a phone/PC, or fetched by the bridge). Gzipped + lazy-loaded
   modules keep it within the NAC's 256 KiB per-resource limit. Same app
   for the bridgeless (rooted-NAC) mode, served by the NAC agent.
   **Design and roadmap (2026-11-22):** [WEBAPP_ROADMAP.md](WEBAPP_ROADMAP.md)
   (zip updates, loader v4, the NAC service, car data from the NAC's CAN).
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
