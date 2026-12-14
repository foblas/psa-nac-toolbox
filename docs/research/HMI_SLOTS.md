# HMI: opening screens, the MirrorLink slot, the side panels (research notes)

Bench NAC, firmware 42.01.72.32, 1920x720 screen. Looked at read-only,
except one test: `MediaHMI.sltOpenMediaScreen` (it only switches screens).
See IDEAS.md idea 15 for how the HMI is built.

## Opening existing screens over D-Bus

The HMI services can bring their screens up directly (system bus). Verified:
`sltOpenMediaScreen` switched from Connected Apps to the radio/media screen,
and `sltShowPortalBrowserScreen int32:0` switched back.

| Screen | Call |
|---|---|
| Media / radio (now playing) | `--dest=com.ovip.interHMI.Communication.MediaHMI /com/ovip/interHMI/Communication/MediaHMI com.ovip.interHMI.Communication.MediaHMI.sltOpenMediaScreen` (verified) |
| Video | `… MediaHMI.sltOpenVideoScreen`, also `sltOpenVideoAPPScreen` (no arguments; not tried) |
| Pictures | `… MediaHMI.sltOpenPictureBrowser`, `sltOpenPictureAPPScreen` |
| Media, secondary panel | `… MediaHMI.sltOpenMediaSecondaryPanel` |
| Connected Apps (browser) | `--dest=com.ovip.hmi.PortalBrowserService /OPortalBrowserHMIService com.ovip.hmi.PortalBrowserHMIService.sltShowPortalBrowserScreen int32:0` (verified) |
| Climate | `--dest=com.ovip.hmi.ClimateService /OClimateHMIService …ClimateHMIService.sltShowClimateScreen int32:<purpose>` |
| Drive (vehicle) | `--dest=com.ovip.hmi.DriveService /ODriveHMIService …DriveHMIService.sltShowDriveScreen int32:<purpose>` |
| Phone | `--dest=com.ovip.hmi.PhoneService /OPhoneHMIService …sltShowPhoneScreen int32:<purpose>` (also a variant with `s numberToDial`) |
| Settings | `--dest=com.ovip.interHMI.Communication.SettingsHMI /com/ovip/interHMI/Communication/SettingsHMI …SettingsHMI.sltRequestShowSettingsPrimaryPanel` |

The interface name of the `/O…HMIService` objects wasn't read yet (check
with Introspect before use); `purpose` 0 is probably "normal", as for the
browser. Navigation and Radio didn't show a "show" method:
`RadioHMI` has only `requestUpdateInformation`; Navigation not looked at.

Other HMI services on the bus: `com.ovip.interHMI.Communication.{AudioHMI,
AAutoHMI}`, `com.ovip.hmi.{MessagingService, AddressBookService,
ConnectivityService}`, `com.ovip.hmi.internet.InternetDataService`,
`com.ovip.veh.PpsHMILib.PpsHMILibService`.

## The MirrorLink slot: switched off on this car

- Back end: `/usr/bin/conn_mirrorLink.out -platform wayland`
  (`oip-pi-mirrorlink.service`, running). Fills the projection surface
  `LMM_PLAT_ID_MIRRORLINK`.
- HMI screen: `/usr/bin/ovip/Mirror/MirrorApp` (`ovip-sys-mirrorlink.service`,
  `Type=notify`), libraries `/usr/lib/ovip/Mirror/libMirrorAppLogic.so`,
  `libMirrorLinkHMILib.so`, group plugin
  `/usr/lib/ovip/GroupsPlugins/libMirrorLinkHMIGroupPlugin.so`.
- **`MirrorApp` starts at boot and exits** (status 0):
  `libMirrorLinkHMILib.so` has "MirrorLink is not coded as available". The
  unit's coding (telecoding, `/usr/lib/ovip/UIFramework/UIFwkTelecoding`)
  switches it off, so there is no menu entry or screen for it now.
- Using the slot would need MirrorLink coded on (a change in the car's
  configuration), or another slot. The same may apply to CarLife
  (`LMM_PLAT_ID_CarLifeProjection`).
- **MirrorLink and Apple CarPlay are either/or in the coding** (from the
  owner): coding MirrorLink on switches CarPlay off. On this car CarPlay is
  on. So taking the MirrorLink slot costs CarPlay; it's only worth it if
  CarPlay isn't used (Android Auto is separate and stays).

## Compositor: surfaces by name

`/etc/wayland/compositor.conf` (ivi-shell, `ivi-shell-gid=10579`):

```
input[1] = /dev/input/localgestures0
input[2] = /dev/input/handwriting0
ignore-evdev = /dev/input/globalgestures0, /dev/input/keys0
plugin = ivi, viv-output, xkb, screenshooter, notify
opaque-surface-pattern = WelcomeSurface:NavigationAppHMILibMap-1:LMM_PLAT_ID_ANDROIDAUTO:
  CARPLAY_LOW_NOTIFICATION_ZONE:CARPLAY_MAIN_ZONE:LMM_PLAT_ID_MIRRORLINK:
  LMM_PLAT_ID_CarLifeProjection:v4lcapture:CinemoVideo:/Browser/IWebPageWindow*:NaviMiddleware
```

- Surfaces are known by name; `CinemoVideo` hints at a video player (Cinemo
  media framework) that the video screen uses (idea 14).
- Apps get their ivi surface number from `WAYLAND_IVI_SURFACE_ID`
  (string in `libHMIInternalApplication.so`), so an own Qt/Wayland app can
  probably be given one the same way.
- Seat filtering for clients: `WL_SEAT_FILTER` (see
  `/etc/default/oip-pi-mirrorlink-service`).

## The side panels

The 1920x720 screen has a 320-pixel panel on each side; apps get the middle
(`ScreenAreas.ini` `[WHD]`: `@Rect(320 0 1280 720)`). Seen on screen:

| | Top (y ≈ 85–200) | Middle (y ≈ 200–460) | Bottom (y ≈ 460–620) |
|---|---|---|---|
| Left (x 0–320) | notifications | empty | empty |
| Right (x 1600–1920) | settings | empty | **A/C** |

They are drawn and handled by `HMIInternalApplication`
(`/usr/lib/ovip/HMIInternal/HMIInternalApplication/libHMIInternalApplication.so`,
unit `ovip-sys-hmi-uifwkappprocess.service`):

- It reads `/dev/input/globalgestures0` (event1, "Continental Global
  Gestures"; only it has it open). The compositor gets
  `/dev/input/localgestures0` (event0; nac-topswipe reads it too).
- `CCarouselHandler`: `openCarousel`, `sltHandleMultiFingerTap`,
  `registerInputCommands`, `sltInputCommandReceived(InputEvents::SOutputLine,
  SExtraParam)`, `getClimateButtonVisibility`, a `QMap<QString,
  ECarouselApplications>`. Carousel app names: `CLIMATE`, `DRIVE`,
  `INTERNET`, `MEDIA`, `NAVIGATION`, `PHONE`, `RADIO`, `SETTINGS`,
  `VIDEOTV`. Also `STATUSBAR_LEFT`, `STATUSBAR_RIGHT`.
- The panels' QML is **not** compiled into that library: it holds only the
  paths. The columns themselves are plain files on the read-only datastore,
  `/media/datastore/ui/HMIApplications/UIFramework/UIFwkApplications/HMIInternalApplication/qml/StatusBar/{L,R}WHDScreenUILogicZ5.qml`,
  and can be replaced by bind-mounting a copy from `/run` and restarting
  `ovip-sys-hmi-uifwkappprocess.service` (done for Android Auto full
  screen, `AA_FULLSCREEN.md`, "The side columns"). The groups inside them
  (climate, time, ...) come from group plugins.

### Ways to make them open other apps

1. **A tap-zone daemon (no patching):** like nac-topswipe, read the touches
   from `/dev/input/localgestures0` (event0; several readers are fine with
   evdev), recognise taps in chosen side-panel areas (e.g. the empty left
   middle/bottom) and call the D-Bus "show" methods above. Works at once for
   the empty areas. For the A/C area, the HMI would still open climate
   first and our call would then replace it (a flicker), unless the input
   can be kept from the HMI.
2. **Patch `libHMIInternalApplication.so`:** change the QML resource or the
   carousel table. Real buttons, but binary patching on the read-only root
   fs, lost with firmware updates.
3. **Find the input-command configuration:** if `registerInputCommands`
   reads its table from a file, remapping may be a config change. Not found
   yet (no matching file in `/etc` or `/usr/share`).

Open: what exactly a tap on each panel area does (only A/C confirmed by the
user: "they bring up the AC panel"), which events the global gestures
device sends for it (capture event1 while tapping), and the coordinates of
each area.
