# Android Auto: turn-by-turn and speed limit (research notes)

Bench NAC, firmware 42.01.72.32, a phone with Android Auto 1.7 over USB,
2026-11-29. Goal: read the speed limit and the turn-by-turn directions
while a phone navigates in Android Auto.

**Result:** neither reaches anything on the NAC as shipped; turn-by-turn works
with a hook (2026-11-30, on the bench).

- **Speed limit:** not in this protocol version at all. Android Auto 1.5 (what
  the NAC speaks) has no speed-limit message. `SpeedData` / `ReportSpeed` go
  the other way: the car's speed to the phone. In Google Maps the limit exists
  only as pixels in the projected video.
- **Turn-by-turn:** the protocol has it (`NavigationNextTurnEvent`,
  `NavigationNextTurnDistanceEvent`), and the NAC has a D-Bus API for it. But
  the projection service deliberately leaves Cinemo's turn callbacks empty, so
  the head unit never offers the phone a turn feed. **`libnac-aanav.so`**
  (`aanav/`), loaded into that one service, fills them in: the phone then sends
  a turn and a distance about every 1-2 s while a route runs. See "The hook"
  below.

## What else the phone can tell the NAC (2026-11-30)

Everything the phone can send the head unit in Android Auto 1.5, and where it
stands on this NAC. From the service's D-Bus API (all of
`com.contiautomotive.AAPService`), the message types compiled into Cinemo's
`libNmeAndroidAuto.so`, which Cinemo endpoints the NAC's log shows as skipped
(`CheckPrerequisites() Missing ... will not be registered`), and the callback
table the service builds (`0x45240`, the offsets below are Cinemo's view of it).

**Already delivered over D-Bus, nothing to add** (system bus,
`com.contiautomotive.AAPService`, object `/com/contiautomotive/AAPService`; a
D-Bus listener such as `nac-dbusmon` can read them today):

| What | Signal | Contents | Seen on the bench |
|---|---|---|---|
| **Now playing: track, artist, album** | `Media.newPlaybackMetadata` | `s deviceID, s song, s album, s artist, s album_art, s playlist, u duration_seconds, u rating`. `album_art` is a file path: the HMI turns the feed on with images in `/tmp/androidauto/media` (`getMediaStatusActivation`: activation 1, `(10000, "/tmp/androidauto/media")`; "kB reached, image not saved" in the service suggests a size limit in kB) | not yet (no track playing then) |
| **Player status** | `Media.newPlaybackStatus` | `s deviceID, i playbackState, s mediaSource (the app, e.g. "AIMP"), u playback_seconds, b shuffle, b repeat, b repeat_one` | yes: `"" 2 "AIMP" 0 false false false` |
| Media feed on/off | `Media.newMediaStatus` | `s deviceID, i mediaStatus` | |
| **Phone battery** | `CEDevice.newBatteryStatus` | `s deviceID, (ubu) batteryStatus, i error`: probably level, charging, time left (Android Auto's `BatteryStatusNotification`); Cinemo's battery callback (+0x30) is set | not yet |
| Connection | `CEDevice.newConnectionState` | `s deviceID, i connType (1 USB), i connState (1 connecting ... 4 gone), i errorCode` | yes |
| Phone details | `CEDevice.getCEDevProperties(deviceID)` (a method) | `(sss)`: probably name, manufacturer, model (not called yet) | |
| Phone's Bluetooth address | `Phone.newBluetoothPairingRequest` | `s deviceID, s btAddress, i pairingMethod` | yes: `D0:49:7C:41:C1:3C` |
| What is playing through the car | `ResourceSynchronization.newAudioStatus`, `newAudioFocusReq` | stream type (media, guidance, voice, call), direction, active or not; the phone asking for audio focus (e.g. a guidance prompt starting) | focus request yes |
| Assistant | `ResourceSynchronization.newVoiceRecognitionSession` | voice session started or stopped | |
| Projection | `ResourceSynchronization.newVideoStatus`, `newVideoFocusReq`, `CEDevice.newVideoProperties` | the projected screen on or off, its size and frame rate | yes |
| Navigation focus | `ResourceSynchronization.newNavigationFocusReq`, `newNavigationStatus` | the phone's navigation wants the car's guidance (route started) | yes (focus) |

**Delivered with our hook:** the next turn and the distance to it
(`navigation.json`, see below). The service's own `newNavigationNextTurn` /
`...Distance` signals still stay silent, since the hook doesn't feed them.

**In the protocol, but the NAC switched it off** (the endpoint isn't
registered, so the phone never sends it). The same trick as for the turns
would enable each one: fill its callbacks in the table before the link starts.
Each still needs its callback's arguments read from Cinemo, as was done for the
turns.

| What | Cinemo endpoint, callbacks (table offset) | What the phone would send | Worth it? |
|---|---|---|---|
| **Calls** | PhoneStatus: `fnPhoneStatus` (+0x7c) | `PhoneStatus`: the list of calls (`PhoneStatus_Call`: state such as ringing, in call, on hold; duration; number; caller name; contact photo) and signal strength. Cinemo passes a struct with the call list, its length and one more value (`FUN_00046a3c`) | partly: the NAC already gets calls over Bluetooth HFP (its phone app shows the caller); Android Auto would add the contact name as the phone shows it and the photo |
| **Notifications** | Notification: `fnNotificationAck`, `fnNotificationNotification`, `fnNotificationSubscriptionStatus` (+0x70 ... +0x78) | `GenericNotificationMessage`: an id, a text, an icon. Cinemo calls it with `(ctx, id, ?, text, flag, icon, icon length)` (`FUN_00045c24`) | unknown: what Google's app sends on this channel isn't known (messages are normally read out by the Assistant instead) |
| Phone's music library | MediaBrowser: `fnMediaBrowserRootNode`, `...SourceNode`, `...ListNode`, `...SongNode` (+0x48 ... +0x58) | the tree of sources, playlists and songs, but only for nodes the head unit asks for (`MediaGetNode`): a hook would also have to send requests | a larger project |
| Radio | Radio: 12 callbacks (+0x80 ... +0xac) | the other way round: the phone controls the car's radio (tune, seek, presets) | no (nothing to read) |
| Vendor extension | VEC: `fnVendorExtensionDataAvailable` (+0xb0) | a private data channel to an app of the car maker on the phone | no (needs such an app) |

**Not in Android Auto 1.5 at all** (whatever the phone shows on its own
screen): the speed limit, lane guidance, the destination, ETA and the distance
left, traffic, the current road (only the road of the next turn), the phone's
GPS position, and message texts (SMS reach the NAC over Bluetooth MAP, if at
all). Newer Android Auto versions added some of these for instrument clusters,
but the NAC's Cinemo stack is 1.5 and the phone talks 1.5 to it.

**The other direction, for completeness:** the NAC sends the phone car data
(`SensorSourceService`: speed, RPM, gear, fuel, odometer, night mode, driving
status, parking brake, location, compass, gyro and more, as configured with
`Configuration.setSensorConfiguration`), and its keys and touches.

**Next steps, cheapest first:** a D-Bus listener in nac-appserver for the media
and battery signals (`nac-dbusmon`'s wire code is already in nac-appserver for
the ELM327 work), as `media.json`; checking `getCEDevProperties`; then, if
wanted, the phone status endpoint through the hook.

## The pieces

| Piece | What |
|---|---|
| `/usr/bin/conn_AndroidAutoProjection.out` | The projection service (Continental), `oip-pi-androidauto.service`, D-Bus `com.contiautomotive.AAPService`, `Type=dbus`, `WatchdogSec=10`, `Restart=on-failure` |
| `/usr/lib/libNmeSDK.so` | Cinemo SDK: `CinemoCreateAndroidAuto`, C wrappers `ICinemoAndroidAuto_*` (they show the vtable slots) |
| `/usr/lib/cinemo/libNmeAndroidAuto.so` | Cinemo's Android Auto stack, receiver-lib v1.5 (`src/NmeAndroidAuto/v1.5/...`); exports only `NmeCreateCinemoAndroidAuto` |
| `/usr/lib/libGAL.so` | not Google's GAL: the Vivante GPU library |
| `/usr/lib/ovip/Android/libAndroidAutoAppLogic.so`, `.../AppFwk/Domains/libAndroidAutoAppFramework.so` | the HMI side; calls `setNavigationConfiguration` and has `sgnNewNavigationNextTurn` / `...Distance` |

## The D-Bus API that exists but gets no data

System bus, `com.contiautomotive.AAPService`, object `/com/contiautomotive/AAPService`:

| Interface | Member | Arguments |
|---|---|---|
| `...AAPService.Navigation` | signal `newNavigationNextTurn` | `s deviceID, (siisuu) nextTurn` (road, side, event, image path, turn number, turn angle, matching the Cinemo callback below) |
| | signal `newNavigationNextTurnDistance` | `s deviceID, (uu)` (metres, seconds) |
| | `setNavigationStatusActivation` | `s deviceID, i activation (1 = on), s imagePath` (a folder, like the media feed's `/tmp/androidauto/media`) |
| | `getNavigationStatusActivation` | `-> i rc, s deviceID, i activation` (0 after boot) |
| `...AAPService.ResourceSynchronization` | signals `newNavigationStatus`, `newNavigationFocusReq` | `s deviceID, i` |
| `...AAPService.Configuration` | `setNavigationConfiguration` | `(uuuui)`; the HMI sends minInterval 1000, height 0, width 0, colorDepth 0, navigationType 2 |

What a capture showed (`nac-dbusmon` with `sender='com.contiautomotive.AAPService'`
and the AAutoHMI service; a route started in Google Maps): connection states,
audio and video focus, Bluetooth pairing request, video properties, media
playback status, and `newNavigationFocusReq ... 1` when the route started.
**No `newNavigationStatus`, no next turn, no distance.** Setting the activation
to 1 (accepted, read back as 1, service unharmed) changed nothing, also after
a replug with the activation already on.

## Why: the callbacks are NULL

The service's own log says it (DLT, see "Reading the logs" below), at every
link start:

```
[CONN][AAP][SVC]: CConfiguration::onSetNavigationConfiguration minInterval 1000 height 0 width 0 colorDepth 0 navigationType 2
NmeAndroidAutoNavigation ... CheckPrerequisites() Missing fnNavigationNextTurn callback -> navigation endpoint will not be registered
GalReceiver ... Starting link, car major=1 minor=5
GalReceiver ... Phone reported version major=1 minor=7
```

The same check also skips the phone, notification, radio, media browser and
vendor extension endpoints ("Missing fnPhoneStatus callback" and so on): PSA's
build wires only what it uses.

**Cinemo's check** (`libNmeAndroidAuto.so`, `FUN_000444ec`, Ghidra addresses
from the file's own base) reads the service's callback table through
`*(this+4)` and needs four entries, then the `NAVIGATION_TYPE` metapool item
(type 1 also needs width, height and colour depth; other types don't):

| Table offset | Callback |
|---|---|
| +0x18 | `fnNavigationFocusRequest` |
| +0x64 | `fnNavigationStatus` |
| +0x68 | `fnNavigationNextTurn` |
| +0x6c | `fnNavigationNextTurnDistance` |

**The service fills the table** in `0x45240` (`conn_AndroidAutoProjection.out`,
ELF addresses, linked at `0x8000`). Every entry is a small wrapper
(`0x44c10`…`0x45138`) that forwards to a `CDevice` handler; the addresses are
computed PC-relative, so no data pointer to them exists. It stores the focus
wrapper `0x44d90` at +0x18 and a wrapper at +0x64, and then explicitly:

```
45364  str r3, [r0, #0x68]   ; r3 = 0: fnNavigationNextTurn
45368  str r3, [r0, #0x6c]   ; r3 = 0: fnNavigationNextTurnDistance
```

The D-Bus end is complete: `CDBusAccess::newNavigationNextTurn` /
`...Distance` (`0x75390`, `0x75418`) are called from `FUN_00064aa4` /
`FUN_00064c24`, which convert the service's struct (QString, two ints,
QString, two ints) and are reached from listener stubs at `0x40168` /
`0x401d8`. Only the link from Cinemo to that code was never made. The service
also never imports `ICinemoAndroidAutoNavigation::iid`, so it can't send the
phone `Start` either (it imports only the Input, Sensor and Bluetooth IIDs).

## The callback signatures (from Cinemo's call sites)

`FUN_0004428c` (next turn, checks side and event first) and `FUN_00044164`
(distance, checks the unit first) call through the table with its first word
as the context:

```c
/* table + 0x68 */
void fnNavigationNextTurn(void *ctx, const char *road, int turnSide, int turnEvent,
                          const void *image, int imageLen, int turnAngle, int turnNumber);
/* table + 0x6c */
void fnNavigationNextTurnDistance(void *ctx, int distanceMeters, int timeToTurnSeconds,
                                  int displayDistance, int displayUnit);
```

`road` and `image` are the data of COW `std::string`s (Cinemo passes the
image's length from the string header). The enums are Android Auto's own
(checked against real events for the ones marked):

| | Values |
|---|---|
| `turnSide` | 1 left, 2 right, **3 unspecified** (seen) |
| `turnEvent` | 0 unknown, **1 depart** (seen), 2 name change, 3 slight turn, 4 turn, 5 sharp turn, 6 U-turn, 7 on-ramp, 8 off-ramp, 9 fork, 10 merge, 11 roundabout enter, 12 roundabout exit, 13 roundabout enter and exit, 14 straight, 16 ferry boat, 17 ferry train, 19 destination |
| `displayUnit` | 0 unknown, **1 metres** (seen), 2 km, 3 km (one decimal), 4 miles, 5 miles (one decimal), 6 feet, 7 yards |

**`turnAngle` comes before `turnNumber`** (the D-Bus signature's order is the
other way round; the hook's first version followed it and had them swapped):
on the bench's roundabouts the 1st, 2nd and 3rd exits came as angle 90, 180,
270 with number 1, 2, 3 (side 2, events 13). The angle is that of the exit,
counter-clockwise from the entry, for right-hand traffic. The hook's JSON
(`"number"`, `"angle"`) has them right since 2026-11-30.

`displayDistance` is ×1000. With `navigationType 2` (what the HMI configures;
the hook changes it to 1 with `TURN_IMAGE=1`, see "Turn pictures" below)
there is no image (`imageLen` 0).

Vtable slots (from the C wrappers in `libNmeSDK.so`): `ICinemoAndroidAuto`
+0 AddRef, +4 Release, +8 `QueryInterface(this, void **out, iid)` (the IID by
value: the 4-byte content of `ICinemoAndroidAutoNavigation::iid`, which
`libNmeSDK.so` exports), +0x14 `Setup`, **+0x18 `SetCallbacks`**, +0x1c
`SetURL`; `ICinemoAndroidAutoNavigation` **+0x14 `Start`**, +0x18 `Stop`.

**`SetCallbacks(self, a1, table)`** (seen on the bench): the table the service
built is the **third** argument, without the context word Cinemo puts in front
of its copy, so every offset is 4 less than in Cinemo's check: focus +0x14,
status +0x60, next turn **+0x64**, distance **+0x68**. Example as passed:
`44c10 44c58 44d48 0 45138 44d90 0 44dd8 ...` (focus wrapper `0x44d90` at
+0x14). The second argument points into the caller's stack and the fourth isn't
a pointer at all: reading it crashed the service at start-up.

## The hook: libnac-aanav.so (built, works on the bench)

`aanav/aanav.c`, an `LD_PRELOAD` library for `conn_AndroidAutoProjection.out`
only (a no-op in any other process, and when
`/Data/mnt-wt/custom/aanav.disabled` exists):

1. It defines `CinemoCreateAndroidAuto`, calls the real one
   (`dlsym(RTLD_NEXT)`), and gives the new object a copy of its vtable with its
   own `SetCallbacks`.
2. Its `SetCallbacks` fills table +0x64 / +0x68 with its own functions, but only
   when the table looks exactly as expected (focus set and pointing into the
   service's code, `0x8000`-`0x987dc`; both turn entries empty), and then calls
   the real one. Anything else is passed on untouched. It also wraps the focus
   entry, to log focus changes and (with `NAC_AANAV_START=1`) call
   `ICinemoAndroidAutoNavigation::Start` from a thread of its own. **Not
   needed:** the phone sent turns without it.
3. Each callback sends one JSON datagram to `/tmp/nac-aanav.sock` (dropped when
   nothing is bound there) and appends it to `/tmp/nac-aanav.log` (at 512 KB
   it becomes `.log.1`, replacing the older one, and a new one starts).
   Turns and distances are logged only with `LOG=1` (below):

   ```
   {"t":3359122,"type":"status","msg":"SetCallbacks","filled":3,"start":0}
   {"t":3436255,"type":"turn","road":"toward Kelemen u.","side":3,"event":1,"number":0,"angle":0,"imageLen":0}
   {"t":3436260,"type":"distance","meters":0,"seconds":0,"display":0,"unit":1}
   {"t":3436310,"type":"focus","mode":2}
   ```

   `t` is the NAC's monotonic clock in ms.

`aanav/aanavmon.c` (`nac-aanavmon [-t seconds]`, static) binds that socket and
prints every datagram. The service runs as user `conaap`, so it makes the socket
world-writable.

**Build:** a shared library inside a firmware process can't carry its own libc,
so it links against stubs with the NAC's sonames (`aanav/lib_stub.c`: `libc.so.6`,
`libdl.so.2`, `libpthread.so.0`) and `-z defs`. The toolchain's armhf default of
64-bit `time_t` and file offsets is switched off (`-U_TIME_BITS
-U_FILE_OFFSET_BITS`): it gave `__clock_gettime64` and `open64`, which glibc 2.18
doesn't have, and a different `struct timespec`. Every import was checked
against the firmware's `libc-2.18.so`, `libdl-2.18.so` and `libpthread-2.18.so`.

**Installed (Tasks → Custom → Android Auto turn-by-turn: install / settings /
remove):** the library and nac-aanavmon go to `/Data/mnt-wt/custom/bin/`, with
`start.d/65-aanav.sh` and the settings `etc/aanav.conf`:

```
ENABLED=1          # 1 = load the hook, so the phone sends its turns (nac-appserver: navigation.json)
START=0            # 1 = also ask the phone to start the feed (not needed with the phones tried)
```

The script runs at every boot (after the App service's 60) and whenever the
manager writes the settings; it can also be run by hand after editing the file:
`sh /Data/mnt-wt/custom/start.d/65-aanav.sh`. It reads the file without
sourcing it (KEY=0|1, the last one wins, a broken file gives the defaults) and
makes the service match it:

- **on:** it writes `/run/systemd/system/oip-pi-androidauto.service.d/50-aanav.conf`
  (`Environment=LD_PRELOAD=/Data/mnt-wt/custom/bin/libnac-aanav.so`, and
  `NAC_AANAV_START=1` with `START=1`), then `daemon-reload` and one restart of
  the service. `/run` is tmpfs: nothing on the read-only root filesystem
  changes, and nothing is left after a reboot.
- **off:** it removes the drop-in and restarts the service only if it still
  has the hook.
- **nothing to change** (the drop-in and the running service already match):
  no restart.
- **self-healing:** after the restart the service must stay up with the same
  pid for 20 s. If it doesn't, the drop-in is removed again, the service
  restarted without it, and the library's SHA-256 written to
  `etc/aanav.failed`: that build isn't tried again (at the next boot either)
  until the library changes or the manager writes the settings (which also
  clears the marker).
- Its result is in `/tmp/nac-aanav.state` (`on: hooked into pid N` /
  `off: <why>`), its log in `/tmp/nac-custom/65-aanav.log`.

A restart drops a connected phone, which reconnects by itself. For a USB stick
it is the app `aanav` (`nac-update-aanav-N.tar.gz`). Removing it with a stick
deletes the files but can't take the drop-in out of a running service; the
service keeps the deleted library mapped until its next restart (at the latest
the next boot), and a drop-in pointing at a missing library is only a warning
for `ld.so`.

**By hand (bench, without installing):** the same drop-in, written yourself:

```sh
D=/run/systemd/system/oip-pi-androidauto.service.d; mkdir -p $D
printf '[Service]\nEnvironment=LD_PRELOAD=/tmp/libnac-aanav.so\n' > $D/50-aanav.conf
systemctl daemon-reload; systemctl restart oip-pi-androidauto.service
# undo: rm $D/50-aanav.conf; systemctl daemon-reload; systemctl restart oip-pi-androidauto.service
```

The phone has to connect after the restart: Cinemo checks the table at each link
start.

**Bench result (2026-11-30):** loaded, the service stayed up (same pid
throughout), `filled: 3`. After a replug Cinemo no longer logged the missing
callback, and with a route started in Google Maps (phone not moving) the phone
sent a turn and a distance every 1-2 s: `"toward Kelemen u."`, side 3
(unspecified), event 1 (depart), 0 m, unit metres. Cinemo's own log confirms each
call (`navigationNextTurnCallback()`, `navigationNextTurnDistanceCallback()`).
**Movement test (2026-11-30):** the phone "drove" a short route with a
mock-location app (Lockito, set as the mock location app in Developer options;
NAC still on the bench). 91 events in 64 s, decoded:

```
  0.0s  depart          "toward Ihász u."   0 m
 12.1s  turn right      "Ihász u."          93 m, 17 s (shown 90 m) ... 84 m, 15 s (shown 80 m)
 42.5s  depart          "toward Ihász u."   0 m          (a reroute)
 54.3s  turn left       "Mongol u."         17 m, 2 s (shown 20 m)
 55.5s  turn right      "Ugor u."           4 m, 0 s
 56.5s  destination     "Ugor Street"       73 m, 16 s -> 44 m, 10 s
 63.6s  focus mode 1, then nothing more
```

- **Confirmed:** event 1 depart, 4 turn, 19 destination; side 1 left, 2 right,
  3 unspecified; the distance arguments in the order above (metres, seconds,
  shown distance ×1000 rounded to 10 m, unit 1 = metres). A turn comes with
  every distance (both about every 1-2 s), also when nothing changed.
- **The end of guidance shows:** the focus wrapper logged mode 2 when a route
  started and mode 1 after it ended, and the turn feed stopped then. So "mode 1
  or no event for a few seconds" means no guidance.
- The mock position moved unevenly (about 1 m per second towards the first turn,
  then jumps); the reroute is probably Maps reacting to that, not the hook.
- `number` and `angle` are 0 for everything but roundabouts (event 13 "enter
  and exit" before one, 12 "exit" while in it, with 0 and 0). Not seen yet: km or miles, long distances, an image. The road text is
  Maps' own (`"toward ..."` for depart, and English `"Ugor Street"` for the
  destination next to Hungarian street names).
- The HMI didn't visibly react to anything.

**Mistakes made on the way (fixed):** the first version took the second
argument for the table, found its "turn entries" non-empty and overwrote a word
of the caller's stack (the service kept running). A debugging version that
dumped all four arguments read the fourth, not a pointer, and crashed the
service at every start: about 8 restarts in 40 s before the drop-in was removed.
The recovery unit (`recovery@oip-pi-androidauto:5`) counted them and took no
action ("No action executed"; system restarts are off for this unit).

## Lane guidance: what a patch would take (research, 2026-12-10)

Not tried on the bench yet. The question: can the hook make the phone send
lanes, which Android Auto 1.5 doesn't carry?

**Where the lanes are.** In newer Android Auto the phone sends
`NavigationNotification` (0x8006) on the navigation channel: a list of steps,
each with the maneuver, the instruction text, the **lanes** (each lane a list
of directions: a shape, STRAIGHT / SLIGHT_LEFT ... U_TURN_RIGHT, and an
`is_recommended` flag) and road names; and `NavigationNextTurnDistanceEvent`
in a new layout (0x8007). The old turn (0x8004) and distance (0x8005) messages
are the ones the NAC gets now. Source: the community-reversed protocol
definitions in github.com/mrmees/open-android-auto (`docs/channels/nav.md`,
`oaa/navigation/NavigationNotificationMessage.proto`), not a Google spec.
That reference says the phone sends 0x8006 only to head units with "CarInfo
PDK >= 1.6" and keeps 0x8004/0x8005 for older ones. Whether "PDK" is the
protocol version the head unit reports isn't stated; it is the obvious
candidate. Some notes there doubt that current Maps puts lanes on the wire at
all (16.x: "semantic-only").

**What the NAC reports.** `libNmeAndroidAuto.so` (Cinemo, its sources under
`src/NmeAndroidAuto/v1.5/`) builds the version request as six fixed bytes,
`00 01 | 00 01 | 00 05` (message 1, major 1, minor 5), in two functions
(file offsets 0x61734 and 0x617f4; the minor is the `mov r2, #5` at
**0x61754** and **0x6180c**, bytes `05 20 a0 e3`). The phone answers 1.7
("Phone reported version major=1 minor=7" in the DLT log), so the link runs
at 1.5. Patching those two immediates to 6 or 7 (in memory from the hook:
mprotect the page, write one byte) would make the NAC claim the newer version.

**What Cinemo does with the new messages.** The navigation endpoint's message
dispatch (0x6c48c, the vtable slot at file offset 0x17119c in
`.data.rel.ro`) handles 0x8003, 0x8004 and 0x8005 and returns -252 for
anything else: 0x8006/0x8007 would be dropped. Its arguments: `r2` the
message type, `r3` the message buffer (data pointer at +0, offset at +8,
length at +12; the payload starts 2 bytes in, after the type). The hook could
put its own function in that vtable slot (mprotect, as it already does for
SetCallbacks), decode 0x8006/0x8007 itself (plain protobuf) and pass every
other type to the original.

**The plan, as an experiment behind a switch (off by default):**

1. In `libnac-aanav.so`: patch the minor version to 6, and wrap the
   navigation endpoint's dispatch to log the raw type and payload of every
   message it gets.
2. Bench: connect the phone, run a route, see whether 0x8006 arrives, with
   lanes, and whether 0x8004/0x8005 stop. Watch for side effects of the
   higher version on the other channels (video, audio, input, media, the
   phone's behaviour at connect); the switch off must restore 1.5.
3. If lanes arrive: decode them into `navigation.json`, and send them to the
   MATT as `ID_EXPORT_NAV_LANE` (0x229 TYPE_INFONAV + LANE_GUID_1..8, signals
   919-927, see above). If 0x8004/0x8005 stop, the turn and distance must come
   from 0x8006/0x8007 too.

Risks: the phone may also change other channels at 1.6+, which Cinemo's 1.5
code can't follow (the link could fail; the switch then has to stay off), and
Maps may send no lanes even then.

**Built: `LANES` in `etc/aanav.conf`** (off by default; on the NAC settings
page as "Experiment: ask the phone for lane guidance", and in the manager's
settings Task). With it on, `libnac-aanav.so` patches the version and wraps
the dispatch as above (after checking the expected bytes), and with `LOG=1` writes every
navigation message to `/tmp/nac-aanav-raw.log` as `{"t","msg","len","hex"}`
(0x8004 without its hex, it carries the picture). At 2 MB the file becomes
`.log.1` and a new one starts, so the newest messages are always kept. It keeps 0x8006/0x8007 from
Cinemo and passes the rest on. Takes effect at the next phone connect (the
start script restarts the Android Auto service when the switch changes).

First bench run (2026-12-10, wireless Android Auto, Android 13 phone): the
hook logged `lanes: version 1.6`, the phone connected and projected as
usual, and its log lists the car as `Peugeot,...,1.6,...,NAC WAVE 4.1`: the
reported version is what the phone keeps as CarInfo, so the "PDK >= 1.6"
gate above is very likely this. The first message logged was 0x8003
(NavigationState) `08 02`: inactive, no route yet. **But the NAC never showed the
projection**: it stayed at "Android Auto Connecting", and 80 s after the
phone started projecting it gave up (`SocketTimeoutException: Read timed out`,
`FRAMER_READ_IO_EXCEPTION_TIMEOUT`, `PROJECTION_END_BY_DISCONNECT_WIFI`): the
NAC stopped answering. So at 1.6 the phone does something Cinemo's 1.5 code
can't follow. `LANES` was switched off again on the bench. Next step, if
pursued: the NAC's DLT log of a 1.6 connect (which channel stalls), and the
hook logging every channel's messages, not only navigation.

Second run (01:11, same setup): the NAC did show the projection, about a
minute after the restart. Why the first one stalled is still open; the logs
of both sides had rolled over by the time they were read (the DLT buffer
holds only seconds, because of the sensor messages, and the phone's logcat
is 256 KB). For the next stall the DLT has to be captured live, filtered to
`AAP-`/`AAPL` without `SENS]`/`VEHICLE]` lines.

**Lanes arrive at 1.6** (route with Lockito + Maps, 2026-12-10). And the
phone switches completely: **no 0x8004/0x8005 any more**, only 0x8006 and
0x8007, each about once a second. So with `LANES` on, the hook's turn feed
(and the MATT pop-up) gets nothing until it reads the new messages.

0x8006 (NavigationNotification), at a left turn:

```
1 {                         step
  1 { 1: 7 }                maneuver type: 7 = turn left (1 = depart, 8 = turn right seen)
  2 { 1: "Kőbányai út" }    instruction (the cue text)
  3 { 1 { 1: 4  2: 1 } }    lane: direction shape 4 = normal left, recommended
  3 { 1 { 1: 1  2: 0 } }    lane: shape 1 = straight, not recommended
  4 { 1: "Kőbányai út" }    road
}
2 { 1: "" }
```

Lanes are listed left to right; each lane can hold several directions
(repeated field 1). Steps without lane data have no field 3. Maneuver type
values seen: 1 at the start ("toward Kelemen u."), 7 for a left turn with a
left-turn lane, 8 for right turns; they fit the community enum (0 unknown,
1 depart, 2 name change, 3/4 keep left/right, 5/6 slight, 7/8 normal, 9/10
sharp, 11/12 U-turn, then ramps, merge, fork, roundabouts, ferry,
destination); not all checked yet.

0x8007 (NavigationNextTurnDistanceEvent, new style):

```
1 { 1 { 1: 72  2: "70"  3: 1 }  2: 15 }     step: 72 m, shown "70" m, 15 s to go
2 { 1 { 1: 184497  2: "184"  3: 2 }  2: "3:09"  3: 6592 }
                                            destination: 184.5 km, shown "184" km, ETA text, s
```

Field 1.1 (meters) is left out when it is 0 (proto3 default).

**Built (6cd873e): the hook reads 0x8006/0x8007** (`aanav/navpb.c`, tested
with the bench payloads). It turns them into the same `turn` and `distance`
lines as 0x8004/0x8005, so navigation.json, the pop-up and the 0x169 frame
work at 1.6 unchanged. The maneuver type is mapped to the old event and side
(keep left/right as a fork, counter-clockwise roundabouts as side 2, as 1.5
sent them); the turn line also carries `maneuver` (the new type) and `lanes`.
`lanes` is text: lanes left to right, `,` between lanes, `+` between a lane's
directions, `*` after a recommended one, e.g. `4*,1`. The distance line adds
`destMeters`, `destSeconds` and `eta`. There is no turn picture at 1.6
(`imageLen` 0).

### The 2-minute start at 1.6, and the fix (2026-12-11)

With `LANES` on, every connect took about 2 minutes longer: on the bench, from
the USB attach to the picture, 2 min 14 s at 1.6 and a few seconds at 1.5. The bench
phone goes through a wireless adapter (smartBox) plugged into the NAC's USB,
so the phone sees a wireless link. Found with a live DLT capture
(`AAP`-filtered, see "Reading the logs") and the phone's logcat side by side:

- The session itself is up at once: version 1.6 ↔ 1.7, TLS, service
  discovery, channels open. The phone asks for video focus within half a
  second.
- **The NAC holds the projection until the phone's Bluetooth pairing
  request** (0x8001): `CAAPVideoManager::sltNewVideoFocusReq` sees
  `getConnectRequested CONNECT_STATE_UNKNOWN` and waits. Only the request
  leads to `CAAPPhoneController::initiateBTPairingAndSetVideoFocusProjected`,
  and the picture follows within a second.
- **The phone holds that request back for exactly 2 minutes.** Its log:
  `CAR.BT` state `STATE_REQUESTING_CAR_PAIRING_PREPARATION`,
  `Bypassing the initial pairing request on purpose`, then
  `EVENT_STATE_TIMEOUT` 120 s later, `Sending pairing request using method: 2`.

Why, from Android Auto 18.1 (`com.google.android.projection.gearhead`,
pulled from the phone with adb, `classes.dex` read with androguard; obfuscated
names of that build): when the phone enters that state (`sba.d`, state 5), it
skips its first pairing request if **the connection type is 2 (wireless), the
head unit's protocol is 1.6 or later, and the phone is already bonded with the
car** (`sbo.h`: bond state 12). The state's timeout is 2 minutes. Its
transition table (`sba`'s constructor) leaves the state on
`EVENT_CAR_READY_FOR_PAIRING` (→ `STATE_HFP_CONNECTION_CHECKING`),
`EVENT_CAR_CANNOT_BE_PAIRED` (back in after 1 s), `EVENT_CAR_DELAYING_PAIRING`
(after 2 min) and the timeout. The first three come only from the car's
BluetoothPairingResponse (`moj.run`), and the Bluetooth endpoint (`snc.d`)
drops any 0x8002 that answers no request it sent (`Have not sent pairing
request`). **So nothing the car sends ends the wait.** Over USB (type 1) or
at 1.5 the phone sends the request at once.

First attempt, didn't help (`d6adbaa`): the hook called Cinemo's
`ICinemoAndroidAutoBluetooth::OnReadyForPairing(1)` (vtable +0x14; in the
library it sends 0x8002 `{status 0, already_paired}` at once, with no check
for a pending request) once a second from 2 s to 12 s after service
discovery. All 11 arrived, and the phone dropped each one with "Have not
sent pairing request".

**The fix (`4c2acf2`, per phone since `12ac584`, only with `LANES` on): the
hook hands the service the pairing request itself.**

- Cinemo calls `serviceDiscoveryRequestCallback` (Cinemo's +0x1c, the
  service's +0x18, NULL in the service's table: "No callback registered!") at
  every session start, as `fn(ctx, small_icon, len, medium_icon, len,
  large_icon, len, label, device_name)` (`0x25dec`; the last two are the
  phone's ServiceDiscoveryRequest strings as `std::string` data). The hook
  fills it, keeps the context word, and makes the phone's key from label and
  device name: the bench phone is `Android|OnePlus_DN2103`.
- Cinemo calls the service's pairing callback as `fn(ctx, const char *address,
  int method)` from Cinemo's table +0x40 (`0x23ba8`, onPairingRequest; the
  service's table +0x3c). The hook wraps it and remembers each real request's
  address and method under the session's key in
  `/Data/mnt-wt/custom/var/aanav-phones` (`<address> <method> <key>` a line,
  most recent first, at most 8 phones; the service runs as root).
- 5 s after service discovery, if no real request has come in that session
  and the key is remembered, the hook calls the service's callback with that
  phone's address. A phone not remembered gets nothing injected: the hook never
  hands the service another phone's address.
- The phone's own request still comes 2 minutes later and is passed on.

Bench, 23:37: USB attach 23:37:05, service discovery 10.6, injected request
15.6, `initiateBTPairing error: CE_ERR_NO_ERROR`, picture 16.1. **11 s from
plugging in, not 2 min 14 s.** A second session (23:38:24) was again projected
5 s after service discovery. Its phone's own request came at 23:40:25, 2
minutes later as expected: the service handled it (`initiateBTPairing` without
error), the picture stayed, and the phone went on to `STATE_HFP_CONNECTED` and
`STATE_HFP_MONITORING` as usual. (The first session had ended at 23:38:03
with a USB read error from the adapter, nothing touched. The owner sees such
dropouts with the stock NAC too, and neither log points at the hook.)

Bench, 2026-12-12, `12ac584` after a reboot with no phone remembered: first
connect "phone not remembered yet, nothing injected", the phone's own request
2 min later, saved as `D0:49:7C:41:C1:3C 2 Android|OnePlus_DN2103`. After the
next reboot: service discovery, the same key, injected 5 s later.

Limits: the first 1.6 connect of each phone still takes the 2 minutes. The
label is `Android` for every phone, so the key is in effect the model name:
two phones of the same model share it, and the second would get the first
one's address (the service's `isCurrentConnectedOnHFCSamePhoneBTAddress`
check then fails and the NAC would try to pair with the wrong phone; not
tested). Its own request 2 minutes later then puts its address in the file.

### Lanes on the MATT: 0x229 ID_EXPORT_NAV_LANE (built 8f5f3cc, sent again 2026-12-11, car test pending)

The NAC's own navigation sends lanes in 0x229 as a third message type, next
to NOMRUE (street) and ZOOM (pop-up). Decoded from the firmware
(`libAfwNavExport.so`, NavigationApp), not from a capture:

- `NavLaneMsg` appends signals **919-942** in order: 919 TYPE_INFONAV
  (`init()` sets 3, so the first byte's top two bits are 3), 920-927
  LANE_GUID_1..8 (4 bits each, 1 = no lane), 928 CARREFOUR, 929
  JUNCTION_VIEW, 930-937 SEG_DEC_1..8 (the bar), 938 DISTANCE_CONS (as the
  zoom's), 939 PICTO_BIFURCATION, 940 FIN_CONSIGNE, 941 NOM_SORTIE and 942
  PANNEAU (strings).
- NavigationApp's lane type → LANE_GUID table gives **6 straight, 7 left,
  8 right, 9 U-turn right, 10 U-turn left** for the lane to take, and
  **11 straight, 12 left, 13 right, 14 U-turn left, 15 U-turn right** for the
  others (the U-turn pairs are the least sure: the QML state names were
  matched by their string order).
- `CNavExportDisplayProxy::setLaneGuidance` takes at most 8 lanes and centres
  them: N lanes go in slots (8-N)/2+1 onwards, the other slots stay 1.

nac-appserver (`cluster_lanes`, `put_lane`): the lane's recommended
direction, else its first one; slight and sharp count as left/right, unknown
as straight; more than 8 lanes → the 8 around the recommended ones. The
lanes go out **only while the pop-up (ZOOM) is open and the step has lanes**,
in a setSignals call of their own right after the zoom, again when the lanes,
distance or bar change, and end with every lane 1, FIN_CONSIGNE 0 and the
distance invalid when the pop-up closes. As TomTom's motorway exit (below):
CARREFOUR from the lanes (table below; always 2 until 2026-12-16), JUNCTION_VIEW 0, PICTO_BIFURCATION from the turn (PSA: 1 exit
by right, 2 exit by left, 3 junction; off-ramp by its side, fork 3, else 0),
and while the lanes show 0x169 has no arrow and no distance and the zoom no
bar (the "takeover"). The strings: NOM_SORTIE 16 zeros, PANNEAU empty.

**Bench, 2026-12-10: the MATT doesn't draw our lanes; the sender holds them
back** (`CLUSTER_SEND_LANES` 0 in `cluster.h`, since the commit after
36b71b4; on again since 2026-12-11, see "The bench MATT is another unit"). With `LANES` on, a real route (Lockito + Maps) gave turns like
`"maneuver":14,"lanes":"1,1,3*"`, and the sender's frame reached the bus as
intended (bridge monitor, NAC side): `10 0A C0 11 BB 81 11 00` /
`21 00 01 00 00` (type 3, slots 1 1 11 11 8 1 1 1). Hand tests with
nac-clustertest, the owner watching the MATT:

- lanes with the street name (no pop-up): nothing changes;
- lanes with the pop-up: the usual pop-up, **with a blank picture**;
- the same with JUNCTION_VIEW 1-9 (`--view`) and with CARREFOUR 1-9
  (`--crossroad`): no change, still blank.

What the NAC's own navigation shows for lanes is a different screen (owner's
photo, TomTom): a motorway **junction view**, the road in perspective with
the lanes and the exit arrow, a blue sign panel above it with the exit
pictogram, the distance and the bar. In NavigationApp that is
`CJunctionViewState::showJunctionView`: it sets, through
`INavExportDisplay`, `setJunctionView(type)` (NLaneGuidanceCoding junction
type 0-9 mapped 1:1; maneuver 5 forces 2, 7 forces 1),
`setJunctionViewExitPictogram`, `setJunctionViewType(0)`,
`setJunctionViewVisibility`, `setJunctionViewExitName`, the shield text and
the lanes; `CNavExportFunctionJunctionView` writes them into NavLaneMsg (and
`Nav2JVMsg`, the same signals in `0x0A9`, which SensorFramework rejects here
and nothing on the bench acknowledges). Which value makes the MATT switch
from the pop-up to that screen is still unknown.

**TomTom's own frames (owner's capture of a motorway exit, 2026-12-11):**
0x229 type 3 is **25 bytes**, ours was 10. NOM_SORTIE is a fixed 16 bytes
(zeros, no exit name), PANNEAU 1 byte. During the junction view:

```
229 10 19 C0 11 BB 8D 11 20   type 3, lanes 1 1 11 11 8 13 1 1, CARREFOUR 2 / JUNCTION_VIEW 0
229 21 7F 63 00 00 00 00 00   SEG_DEC 7F (bar), byte 7 = DISTANCE(5) PICTO_BIFURCATION(2) FIN_CONSIGNE(1): 12, 1, 1
229 22 00 ... / 23 00 ...      NOM_SORTIE (16 zeros), PANNEAU
229 10 08 6E 00 00 00 00 00 / 21 01 00   the zoom alongside: distance 14, no bar, PICTO 1, no name
```

- Byte 5: CARREFOUR is the high nibble (`--crossroad 2` gives `20`); TomTom
  sent 3 earlier on the route, 2 at the exit. JUNCTION_VIEW stayed 0.
- The bar moves to the lane frame. The zoom's SEG_DEC is 0 while lanes show.
- Lanes end with every lane 1, bar 0, distance 31 (`F8`), FIN_CONSIGNE 0.
  The zoom's end also uses distance 31.
- TomTom also sends the same lane frames as `0x0A9` (first byte `30`). Only
  their first frames are on the bus: nothing sends a flow control for
  `0x0A9`, so the MATT reads 0x229 (its flow control is `269 30 00 0A`).

Since 0fd146d nac-appserver sends NOM_SORTIE as 16 bytes and ends the lanes
with distance 31, so its frame is TomTom's layout byte for byte (checked on
the bus with `nac-clustertest --lanes '1,1,5*,5' --crossroad 2 --jpicto 1`).

- While TomTom's junction view shows, its `0x169` has no arrow and no
  distance (`BF 3F FF .. .. FF FB ..`: NUM_PICTO_PRECONS 63, DISTANCE_PRECONS
  0x1FFF). It is the ordinary arrow frame turned off. (`nac-clustertest --takeover`
  sends that, and puts the bar only in the lanes.)
- 0x1E9, as `--sig` showed: byte 0 VITESSE_LIMITE (153), byte 1
  VITESSE_CONSEIL (154), PICTO_POI_RADAR (155) in byte 2 from `10`, and
  DISPO_AFF_VIT (156) is byte 2's `08`.

**Bench, 2026-12-11, the owner watching the MATT:** with the 25-byte frame
the blank picture became a **simple junction** (an arrow drawing with the
lanes), never the motorway picture. Tried, each still the simple junction:
300 m instead of 800 m, the street frame `M5` before it (`04 81 4D 35 00`,
as TomTom), no bar in the zoom, `--takeover`, 0x129 and 0x1E9 set
byte for byte to the capture's (`--sig 21=000000`, `--sig
153=FF,154=46,155=00,156=01`), and a replay of TomTom's whole exit
sequence at its timing (`/tmp/replay.sh`: zoom 100 m, 300 m, street, then
lanes every second from 300 m with 8 segments down to 150 m with 5).
What still differed from the capture: the NAC's own `0x264` (`FD E8 70 02`
then, `FF FF 80 C2` now), `0x2E9` (`01 06 50 00` / `01 00 00 00`), `0x224`
(`77 70 A0` / `77 70 80`) and `0x31C` (4 bytes then, 3 now), all constant
through TomTom's route. The capture holds only what the NAC sends on the
destination network, so a frame from elsewhere (the car side) could also be
the one.

**The bench MATT is another unit (2026-12-11).** The MATT on the bench is not
the one in the car (the owner; it is also why its `0x31C` is 3 bytes and the
car's 4). A second car capture with the bridge's both directions
(`AEE2010_dest_both_2026_12_11_18_37_12.txt`: what the bridge sends the MATT
and what it receives from the NAC) was replayed to the bench MATT from start
to end at its timing, with the bench bridge's own frames muted (bridge
Lawicel `/slcan?bus=dst&mute=1`; the lawicel client's `capture_to_script.py`).
That is everything the car's MATT got, car side included: speed, engine,
0x361 configuration, VIN, and TomTom's 0x229/0x169/0x264/0x2E9/0x224. The
bench MATT still drew no motorway picture. So the simple junction was the
bench unit, not our frames, and "a frame from the car side" is ruled out.
In the car, the junction view came with TomTom's lane frame at 18:36:58.5
(`C0 11 BB 8D 11 20 | 00 23 ..`: four lanes, CARREFOUR 2, bar 0, distance
code 4, PICTO_BIFURCATION 1, ongoing) and went with its end frame at
18:37:01.4, about 3 s. Its earlier lane frames on the same approach
(distance codes 13 and 11, bar `03`) didn't bring it up, as far as the
owner saw. The sender sends the lanes again, with TomTom's values; whether
the car's MATT draws them is the next test (in the car, or with its MATT on
the bench).

### CARREFOUR is the junction's picture (car log and firmware, 2026-12-16)

In the car the MATT draws the lanes, but always with the way to the right
(the owner). The log showed the phone's lanes were right (`4,4*,5` for a left
turn, `1,1,5*` for a right one, `4*+1,1` for a left one). The sender had a
fixed CARREFOUR 2, which is the motorway exit **on the right**.

NavigationApp picks it in `CLaneGuidanceInfoEncoder::encode`
(`libNavigationAppLogicLib.so` 42.01, `0x2fcfd02c`), from which of left,
right and straight the lanes have (a U-turn counts as its side) and the way
to follow; `showJunctionView` then overrides it for exits (maneuver 5 → 2,
7 → 1):

| CARREFOUR | Ways the lanes have | Way to follow |
|---|---|---|
| 0 | one, or nothing to follow | no picture |
| 1 / 2 | an exit | left / right |
| 3 | two | right |
| 4 | straight and right | straight |
| 5 | two | left |
| 6 | straight and left | straight |
| 7 / 8 / 9 | all three | straight / right / left |

It fits the capture above: TomTom sent 3 before the right exit, then 2.
Releases up to 17 used this table. **The car's MATT doesn't follow it for 4-9**,
see below. With 0 nac-appserver leaves the lanes out, so the pop-up keeps its
arrow.

**Picture 5 is wrong on the car's MATT (owner's photo, 2026-12-16).** At
Kőbányai út the phone's lanes were `4*,1` (left to take, straight on), so the
sender gave CARREFOUR 5, as NavigationApp would (read again in `encode`). The
MATT drew a blue arrow **straight on**, with roads off to both sides. So the
MATT's pictures don't follow NavigationApp's table. (Release 18 left the lanes
out when it would be 5.)

**`LANE_TEST=1`** (an experiment, off by default): switched on without a route,
the sender shows pictures 1-9 for 5 s each, twice, each with its number in the
texts. Off and on again repeats it.

**What the car's MATT draws** (the owner's photos of that test, 2026-12-16):

| CARREFOUR | Branches off the road straight on | Blue arrow | NavigationApp's meaning |
|---|---|---|---|
| 1 | left | left; exit sign by NOM_SORTIE | the same |
| 2 | right | right; exit sign by NOM_SORTIE | the same |
| 3 | right | right | the same |
| 4 | left | **left** | straight (straight and right) |
| 5 | left and right | **straight** | left of two |
| 6 | left and right | **right** | straight (straight and left) |
| 7 | left and right | **left** | straight of three |
| 8 | left | **straight** | right of three |
| 9 | right | **straight** | left of three |

`cluster_lane_crossroad` picks by this table since then: the branches the lanes
have and the way to follow. Left and right without straight on has no picture;
6 and 7 stand in. The exit sign in 1 and 2 came with PICTO_BIFURCATION 2 and 1,
so either may be what draws it.

The picture is a fixed one: the photos show the same road for two lanes and for
three, so this MATT doesn't draw the LANE_GUID lanes themselves.

### The lane message's texts: NOM_SORTIE and PANNEAU (2026-12-16, both are drawn)

**Car, 2026-12-16 (photo): the MATT draws both.** PANNEAU is the large blue
panel on top, with room for more than one line; NOM_SORTIE is the narrow blue
bar under it, just above the road. `1:Köbányai ú` was cut by our 13 bytes,
not by the MATT. Since then PANNEAU gets the street and NOM_SORTIE what is left
to the destination and the arrival time, `1.5 km 13:55` (`cluster_trip_text`,
from 0x8007's destination), without marks.

The lane message has two texts, both UTF-8: **NOM_SORTIE** (exit name, bytes
9-24, 16 bytes filled with 0; `NavLaneMsg::setExitStreetName` refuses more than
15) and **PANNEAU** (road sign, byte 25 on, ends with a 0;
`setRoadPanelName` refuses more than 99). NavigationApp's `showJunctionView`
fills them from the maneuver's `getExitName()` and `getSignPostText()`. TomTom
sent both empty in the car capture of 2026-12-11. The bench MATT doesn't draw
the motorway picture, so it shows neither.

**`LANE_TEXT=1`** in `etc/aanav.conf` (off by default, at once) switches the
texts on. In release 17 both had the next road's name, marked `1:` and `2:`, to
find out where each is drawn. Off, the message is TomTom's 25 bytes as before.

Bench, 2026-12-16 (`nac-clustertest --lane-text`, read on the bus): accepted,
and sent whole with both texts, 36 bytes for a short street and 98 for the
longest; the MATT acknowledges it (`269 30 00 0A`).

**The phone goes quiet while it reroutes** (same log). The phone's
navigation status, 0x8003, was 3 (rerouting) right after its last turn, three
times; no turns or distances followed until a new Android Auto session
started 20-25 s later, or the log ended after 54 s. After 5 s without a turn
nac-appserver clears the displays (`NAV_STALE_MS`). While guiding, also
standing still for 20 s, the longest gap between turns was 2.3 s, so standing
still doesn't clear them.

### Rerouting ended the session (car logs, 2026-12-16)

The afternoon's system log shows why the phone went quiet. Each time:

```
414.910  phone -> NAC   0x8003 08 03          status 3, rerouting
414.912  GalReceiver    Failed to parse proto at .../NavigationStatusEndpoint.cpp:28
416.163  kernel         usb 1-1: USB disconnect
435.689  kernel         usb 1-1: new device, a new session
```

Status 3 exists only since 1.6, which the hook reports with `LANES=1`; Cinemo's
1.5 code knows 0-2. All 7 times the phone sent it in the four logs of the day,
nothing more came in that session. In the 3 with a system log the USB device (the
owner's wireless adapter, "smartlinkBox") dropped off 0.9-1.3 s after the parse
error. What exactly ends it, Cinemo's answer, the phone or the adapter, isn't
in the log. In those two logs no session that had started guiding ended any other way
before the owner's own unplugging.

Since then the hook keeps every status above 2 from Cinemo (`my_dispatch`,
`navpb_status`) and notes it in its log. To be confirmed in the car: after a
wrong turn the hook logs "navigation status 3 kept from Cinemo" and the turns
go on.

**Any other message could do the same.** Every channel's messages go through
Cinemo's `MessageRouter::routeMessage` (`0x6b908`). When the channel's endpoint
answers -253, for a type it doesn't know and for content it can't parse alike,
the router sends the phone "unexpected message" (`0x00ff`,
`sendUnexpectedMessage`, `0x6b87c`). A phone that was told 1.6 may send such
things on any channel: a new message, or a new value of an enum. In the two
system logs rerouting was the only one in a running session.

So with `LANES=1` the hook replaces `routeMessage` (a jump at its start, after
checking its words) by one that does the same but, in a running session, only
logs such a message ("message Cinemo can't read, dropped", with channel and
type) and drops it. Before the phone's service discovery the answer on channel 0
stays: in the second log it came at 76.4 s, at a start that had gone wrong after
the service's restart. Not covered: a broken frame ("Framing error"), which isn't
a matter of versions.

Bench, 2026-12-16, in a separate process with the NAC's own library: patched, and
Cinemo's own navigation code given `80 03 08 03` answers -253, with no reply
sent. Not yet run with a phone.

## In nac-appserver: GET navigation.json

nac-appserver (`appserver/nav.c`) is the one reader of `/tmp/nac-aanav.sock`
while it runs. It binds it world-writable (the Android Auto service is user
`conaap`), takes only one well-formed JSON object of a type the hook sends
(the objects go into the reply unchanged, and anything on the NAC may write to
the socket), and keeps the latest turn, distance and focus. Every message it
takes is passed on to `/tmp/nac-aanav.sock.mon`; nac-aanavmon listens there
instead when it finds the service holding the socket (first line
`# copies from nac-appserver`). `-A` sets the socket, `""` turns it off.

`GET navigation.json` (app API, `?api=1`) is always answered by the NAC, never
passed to the bridge:

```json
{"ok":true,"data":{"source":"android-auto","active":true,"messages":51,
 "turn":{"t":5290583,"type":"turn","road":"Kelemen u.","side":2,"event":4,"number":0,"angle":0,"imageLen":0},
 "turnAgeMs":28,
 "distance":{"t":5290584,"type":"distance","meters":26,"seconds":2,"display":30000,"unit":1},
 "distanceAgeMs":27,"focus":2,"focusAgeMs":32902}}
```

`active`: a turn in the last 5 s (`NAV_STALE_MS`) and no focus release (mode 1)
after it. Missing values are `null`. The enums stay numbers, decoded by the web
app (tables above), as the CAN frames are.

**Bench test (2026-11-30):** the new nac-appserver from `/tmp`, run with the
installed one's arguments, with the hook loaded and a Lockito route: polled
every 3 s, `navigation.json` followed the route (`Ihász u.` right 54 m,
`Gergely u.` right 74 → 32 m, `Kelemen u.` right 107 → 26 m), `active` true,
ages under 1.5 s; nac-aanavmon got the copies. UTF-8 street names come through
unchanged (`Ihász`: `c3 a1`). Tests: `test_navigation` in
`appserver/test_appserver.py`.

**Still open:** a next-turn widget in the web app (bridge repo); whether to
also feed the service's own D-Bus signals.

### Turn pictures: navigationType 1 and GET navturn.json (2026-12-01)

Android Auto 1.5 has two kinds of turn feed for the car: type 2 "enum" (the
event and side as numbers, what the HMI asks for: `setNavigationConfiguration`
`minInterval 1000, height 0, width 0, colorDepth 0, navigationType 2`, sent
once when the service starts) and type 1 "image", where the car names a size
and colour depth and the phone draws its own picture of the next manoeuvre.

**By hand first:** `setNavigationConfiguration((1000, 256, 256, 32, 1))` on
`com.contiautomotive.AAPService.Configuration` (system bus, a small static
test tool: `dbus-send` can't send the struct) was accepted
(`CConfiguration::onSetNavigationConfiguration ... navigationType 1` in the
service's log) and held across phone reconnects (the HMI doesn't send it
again). After a replug the phone sent a **256×256 PNG, 8-bit RGBA** (white,
with grey for the part of a roundabout driven, on transparency; 2-6 kB) with
every turn, and still all the enums, road, exit number and angle, so the MATT
sender is unaffected. Seen: plain turn arrows, roundabouts drawn with the
entry at the bottom and the exit taken as an arrow (2nd exit straight up, 3rd
left, the driven part anticlockwise in grey), a dashed arrow for "depart",
a road with a pin for the destination. Repeats of the same picture are
byte-identical. Not a lane view: Android Auto 1.5 has no lanes.

**Where the service puts it:** `CConfiguration::onSetNavigationConfiguration`
(`FUN_00020b00` in `conn_AndroidAutoProjection.out`) writes each value into
Cinemo's metapool (made with `CinemoCreateMetapool(&pool)`, libNmeSDK.so):
`pool->SetValue(name, 2, 0, 0, 0, &value, 4, 0)`, vtable slot `+0x3c`, under
`CINEMO_METANAME_ANDROIDAUTO_NAVIGATION_MININTERVAL`, `_HEIGHT`, `_WIDTH`,
`_COLORDEPTH` and `_TYPE` (libNmeSDK.so data symbols: 4-byte IDs it fills in
at start-up, read through the service's GOT).

**Built in:** `TURN_IMAGE=1` in `etc/aanav.conf` (the default; the manager's
settings Task has a checkbox) makes 65-aanav.sh put `NAC_AANAV_IMAGE=1` in the
drop-in. The hook then also wraps `CinemoCreateMetapool`, gives the pool a
vtable copy with its own `SetValue`, and passes type 1, 256, 256 and 32 bits
where the service writes those four names (logged as `"navigation
configuration"` status lines, `from` / `to`); every other value goes through
unchanged. In each turn, the hook keeps a picture that differs from the last
one in `/tmp/nac-aanav-turn.img` (through a temporary file and a rename) and
counts it: `imageSeq` in the turn's JSON.

`GET navturn.json` (nac-appserver, `-T` names the file, default `NAV_IMAGE`):

```json
{"ok":true,"data":{"seq":2,"type":"image/png","width":256,"height":256,"bytes":2769,"png":"iVBORw0KGgo..."}}
```

`seq` is the latest turn's `imageSeq`, so the web app fetches this only when
`navigation.json`'s turn has a new one, and shows it as a `data:image/png`
URL. No picture (`TURN_IMAGE=0`, none yet, not a PNG): `"data":{"seq":null,
"png":null}`.

**Bench (2026-12-01):** after installing, the service's start logged all four
values rewritten (type 2 → 1, width and height 0 → 256, colour depth 0 → 32),
the phone sent pictures after its next connect with no other step, and
`navturn.json` through the appserver gave the same 2769 bytes as the file.
Tests: `test_navturn` (appserver), `test_boot_script` (the drop-in with and
without `TURN_IMAGE`).

**Still open:** showing it in the web app's next-turn widget (bridge repo).

## The NAC's guidance frames for the cluster: 0x169, 0x1E9, 0x129 (2026-11-30)

Question: with the built-in TomTom navigation the NAC can put guidance on the
CAN bus for the instrument cluster. Does the hook make that work for Android
Auto, and if not, can we send Android Auto's turns in those frames?

**Short answer:** the hook doesn't do it (nothing of Android Auto reaches the
NAC's own export), but **we can send them**, through the same supported path
the NAC's navigation uses: SensorFramework's `setSignals`, which builds the
frames and hands them to the VUC. Nothing has been sent yet: it puts frames on
the car's bus, so it waits for an explicit go-ahead and a bench test.

### The frames (PSA MESSAGERIE_HABITACLE_AEE2010 3.44, pp. 1398-1411)

All on the INFODIV network, "P1000+E" or "P500+E" (periodic plus on change),
the NAC (`OVIP`) one of the producers, the cluster (`CMB`) a consumer of the
first two:

| Frame | Name | Fields |
|---|---|---|
| `0x169`, 8 bytes, 1000 ms | ID_INFO_NAV | `ETAT_NAV` (guidance active), `ETAT_CALCUL` (route being calculated), `NUM_PICTO_PRECONS` (6 bits: 0 straight road, 1/2 fork left/right, 3/4 U-turn left/right, 5 roundabout, 6/7 turn left/right, 8...23 heading S...SSW in 16 steps, 24 flag, 25 stage flag, 26...37 stage flags 1-12), `ALT` (altitude, 14 bits, -999 offset), `PICTO_DRAP_ARRIVEE`, `PICTO_HEURE_ARRIVEE`, `ARRIVEE` (distance to destination, a coded table: 0-9999 km or mile, 0x2710... = 10 m ... 2.8 km steps), `DISTANCE_PRECONS` (13 bits, distance to the next instruction: 0x00 = 0 m, 0x01...0x0A = 10...100 m, then 150, 200 ... 800 m, 1 km, 1.2 ... 3 km, 4 ... 8 km, then 1 km steps; 0x1FFF invalid), `HEURE`/`MINUTE` of arrival |
| `0x1E9`, 6 bytes, 500 ms | ID_INFO_NAV_2 | **`VITESSE_LIMITE`** (speed limit, km/h, 0xFF invalid), `VITESSE_CONSEIL` (advised speed), `PICTO_POI_RADAR` and `_2` (speed camera and danger zone types), `DISPO_AFF_VIT` (speed display allowed), `DUREE_INFO_TRAFFIC` / `DISTANCE_INFO_TRAFFIC` (next traffic jam: minutes, km) |
| `0x129`, 7 bytes, 1000 ms | ID_INFO_NAV_3 | `CODE_PAYS` (ISO 3166 alpha-3, ASCII), `DIST_PROCHAINE_INTERS` (next intersection, 10 m units), `DIST_PROCHAIN_RADAR`, `SOURCE_VITESSE` (speed limit implicit/explicit), `COTE_ROULAGE` (driving side), `TYPE_VOIE` (road type), `ZONE_AGGLOMERATION` (built-up area), `NBR_VOIES_SENS` / `_OPPOSE` (lanes) |

### Who sends them on the NAC

```
TomTom NavKit -> NavigationApp (/usr/bin/ovip/Nav/NavigationApp)
   libNavigationAppLogicLib.so: CNavExport, CNavExportFSM, CNavExportDisplayProxy, ...
   -> libAfwNavExport.so (afw::sensor::navexport): InfoNavMsg, InfoNav2Msg, InfoNav3Msg, ...
   -> SensorFwkService -> SensorFramework: ISensorServer.setSignals(a(iiay))
   -> libCanPlugIn.so -> /dev/vuc_can -> VUC -> CAN (INFODIV)
```

- `libAfwNavExport.so` knows more than the three frames: `0x229`
  ID_EXPORT_NAV_ZOOM / _NOMRUE (street name) / _LANE (lane guidance), `0x0A9`
  ID_EXPORT_NAV2_JV (junction view) / _NOMRUE / _ZOOM, `0x3A1`
  ID_EXPORT_NAV_ROSACE (compass rose), `0x35A` ID_CDE_CMM_PHEV. Only
  NavigationApp loads it (bench: pid 4255).
- The parts are gated by coding (`CNavExportBaseState::setInstructionPictogramIfAllowed(..., ETelecodingUsageStatus)`,
  "telecoding checking"). The coding keys, each one byte (public PCL keys
  `ERG_OVIP_<name>`), read on the bench with the PCL reader from
  `SELF_TELECODING.md`: `D9G_BTEL_ATT_DG_EXP_NAV_CSR_000` 00,
  `D9H_..._EXP_NAV_CAR_000` 01, `D9I_..._EXP_NAV_JVAR_000` 01,
  `DLD_BTEL_DG_EXP_NAV_JVRP16_000` 01, `DM4_..._EXP_NAV_ILV_000` 01 (ILV =
  the speed limit information). So the export is coded on here.
- **Not sent while TomTom isn't guiding:** a 15 s `vuc_spy` capture with no
  route had no CAN frame at all from the NAC to the VUC (only link acks), so
  NavigationApp sends only while its own guidance runs. Not yet captured during
  a TomTom route (to do: start one and capture direction 0, channel 02).
- **Android Auto doesn't feed it:** the Android Auto HMI logic talks to the
  navigation only through `com.ovip.NavigationApplicationService.IGuidanceSync`
  (`sltIsExternalGuidanceActive`, `sltRequestStopExternalGuidance`,
  `sltInternalGuidanceStopped`): arbitration, so that TomTom and the phone don't
  guide at the same time. No Android Auto turn goes into the export.

### SensorFramework's API (system bus and peer-to-peer)

`com.contiautomotive.sensor`, `/com/contiautomotive/sensor`,
`ISensorConnection.getSockAddress()` returns a fresh peer-to-peer address
(`unix:path=/tmp/ovip-SensorServer<N>`, one connection each). On it,
`/com/contiautomotive/sensorserver`, interface
`com.contiautomotive.sensor.ISensorServer`:

| Member | Signature |
|---|---|
| `setSignals` | `a(iiay) signalList` in |
| `getSignals` | `ai signalIdList` in, `a(iiay)` out (received signals only: export IDs give "do not exist or not supported for reception") |
| `getHistory`, `registerFor`, `unRegisterFor` | by signal ID |
| `getSensorInfo`, `getSensorList`, `getDrivingState`, `getCanVersion` (bench: `2`), `getControllerList` | |
| signals `newSignalNotification(a(iiay))`, `sensorStateChanged`, `drivingStateChanged` | |

`dbus-send --peer=<address> --print-reply /com/contiautomotive/sensorserver ...`
works on the NAC. SensorFramework checks every ID it is asked to send
(`CSensorDataProvider::isValidTxSignalId`, against the coded CAN catalogue) and
packs the frame (`CCanProvider::mSendFrames`: `mSendUudtFrame` /
`mSendUsdtFrame`).

**The signals navexport sends** (from its constructors: each message is a list
of `SSignal = (id, 0, value bytes)`, one per field, in the document's order;
2-byte values big-endian, as `setPreInstructionDistance` writes them):

| Frame | Signal IDs | In order |
|---|---|---|
| `0x169` | 0x5a-0x63 (90-99) | ETAT_NAV, ETAT_CALCUL, NUM_PICTO_PRECONS, ALT (2 bytes), PICTO_DRAP_ARRIVEE, PICTO_HEURE_ARRIVEE, ARRIVEE (2 bytes), DISTANCE_PRECONS (2 bytes), HEURE, MINUTE |
| `0x1E9` | 0x99-0x9f (153-159) | VITESSE_LIMITE, VITESSE_CONSEIL, PICTO_POI_RADAR, DISPO_AFF_VIT, PICTO_POI_RADAR_2, DUREE_INFO_TRAFFIC, DISTANCE_INFO_TRAFFIC |
| `0x129` | 0x15-0x1d (21-29) | CODE_PAYS, DIST_PROCHAINE_INTERS, DIST_PROCHAIN_RADAR, SOURCE_VITESSE, COTE_ROULAGE, TYPE_VOIE, ZONE_AGGLOMERATION, NBR_VOIES_SENS, NBR_VOIES_SENS_OPPOSE |

**Confirmed (bench capture, 2026-11-30, see below):** NavigationApp's own log
names every signal it sends, with these IDs and values: `ID_INFO_NAV(0x169).ETAT_NAV(90) = 0x00`
... `ALT(93) = 0x3F 0xFF` (2-byte values high byte first) ... `MINUTE(99) = 0x3F`;
`ID_INFO_NAV_2(0x1E9).VITESSE_LIMITE(153)` ... `PICTO_POI_RADAR_2(157)`;
`ID_INFO_NAV_3(0x129).CODE_PAYS(21) = 0x00 0x00 0x00` ... `NBR_VOIES_SENS_OPPOSE(29)`;
also `ID_EXPORT_NAV_LANE(0x229).TYPE_INFONAV(919)`, `LANE_GUID_1..8(920-927)`,
`CARREFOUR(928)` ... `NOM_SORTIE(941)` (16 bytes) ... `PANNEAU(942)`, and
`ID_EXPORT_NAV2_JV(0x0A9).TYPE_INFONAV(975)` ... .

### Sending Android Auto's turns in them

Only `0x169` has something to carry: Android Auto 1.5 has no speed limit,
destination distance, ETA, country, lanes or cameras (see the list above), so
`0x1E9` and `0x129` stay unsent (or invalid). For `0x169`, from
`navigation.json`:

| `0x169` field | From Android Auto |
|---|---|
| ETAT_NAV | 1 while `active`, 0 when it ends |
| ETAT_CALCUL | 0 |
| NUM_PICTO_PRECONS | event + side: depart/straight/name change -> 0 (straight road); turn, slight turn, sharp turn -> 6 left / 7 right; U-turn -> 3 left / 4 right; fork, on-ramp, off-ramp, merge -> 1 left / 2 right; roundabout enter/exit -> 5; destination -> 24 (flag) |
| DISTANCE_PRECONS | metres -> the document's code (0x00 = 0 m, 10 m steps to 100 m, then 150, 200 ... 800 m, 1 km, 1.2 ... 3.0 km, 4 ... 8 km, then 1 km steps) |
| ALT, ARRIVEE, HEURE, MINUTE, arrival pictos | invalid / not asked (0x3FFF, 0x3FFF, 0x1F, 0x3F, 0, 0) |

**How:** a small sender, best inside nac-appserver next to `nav.c` (it already
has the turns and a D-Bus implementation for the ELM327 work), that opens its
own peer connection and calls `setSignals` with those ten signals when the turn
changes, and once more with ETAT_NAV = 0 when guidance ends. The NAC then
builds and times the frame itself, exactly as for TomTom. Writing raw frames to
`/dev/vuc_can` instead would bypass SensorFramework's checks and fight its own
frame handling: not recommended.

**Before anything is sent** (needs your OK, bench first):

1. Capture what NavigationApp itself sends during a TomTom route:
   `vuc_spy` direction 0, channel 02 (the frames as they go to the VUC), and
   the bridge's CAN monitor on its outgoing side (the frames as they reach the
   bus). This confirms the ID order and encoding above, and that the VUC passes
   these frames on with this coding.
2. One `setSignals` call by hand with ETAT_NAV = 1 and a picto, watched in the
   same two places, then ETAT_NAV = 0.
3. Only then the sender in nac-appserver, switched by a setting (like
   `aanav.conf`), and only while TomTom isn't guiding (its own frames would
   otherwise alternate with ours).

Open: what the cluster in a car does with them (whether it shows guidance at
all depends on its own coding); whether NavigationApp sends "inactive" frames
while Android Auto guides, which would overwrite ours; the meaning of
`getCanVersion` = 2.

### Bench capture during a TomTom route (2026-11-30)

Three views at once, read-only, for 10 minutes while a TomTom route was started
and cancelled on the bench NAC: the VUC link (`nac-vucspy`, through
nac-appserver's copy), the bus as the bridge receives it from the NAC
(`ws://<bridge>/ws?monitor=1`, network 2 = destination, direction 1 =
incoming), and NavigationApp's DLT log.

- **The frames are on the bus all the time.** Before the route the bridge saw
  `0x169`, `0x129` (about 1 s) and `0x1E9` (about 0.5 s) with fixed values:
  `0x169 = 84 3F FF 00 02 00 9C DE` (guidance active, picto 4, about 2 km
  left: a state left from an earlier route), `0x1E9 = FF 30 00 00 FF FF`,
  `0x129 = 00 00 00 FF FF 42 F8`. Nothing went from the NAC to the VUC for
  them meanwhile. So **the VUC keeps sending the last values it got**, at the
  document's period, and it keeps them across NAC reboots (the VUC stays
  powered); Linux sends a frame only when a value changes.
- **How the NAC hands a frame to the VUC:** channel `02`, type `01`, the CAN
  frame as it is: `02 01 <ID, 2 bytes> 08 <8 data bytes>`, e.g.
  `02 01 01 69 08 00 3f ff 3f ff ff ff ff`. (Also seen: `02 01 02 64 ...`
  for `0x264` and a type `02` multi-frame for `0x328`.) This is the frame
  SensorFramework built from the signals; the `setSignals` route above ends
  here.
- **What the route produced:** at one moment (19:31:40) NavigationApp sent
  `0x169 = 00 3F FF 3F FF FF FF FF` (guidance inactive, everything invalid) and
  `0x129` with the driving-side bit cleared; the bus showed both changes
  within the same second. Its log lists the same values, plus `0x1E9`, `0x229`
  and `0x0A9` resets. **No "guidance active" frame was sent:** the bench has no
  GPS fix, so TomTom probably never got past calculating; what was captured is
  NavigationApp resetting the export when the route ended.
- So the encoding, the signal IDs, the path to the bus and the VUC's role are
  confirmed; what NavigationApp sends *during* real guidance is still to be
  seen (in a car, or on the bench with a route that actually guides).

### First own frame: setSignals by hand (bench, 2026-11-30, with the owner's OK)

A small test client (`sigset`: connects to the system bus, gets a peer address
with `getSockAddress`, authenticates EXTERNAL, calls `setSignals` with
`(id, 0, bytes)` structs; standalone C, no libdbus) sent the ten `0x169`
signals twice, while the bridge recorded the NAC's side of the bus:

| Time | Sent (IDs 90-99) | On the bus, `0x169` |
|---|---|---|
| 19:41:42 | ETAT_NAV 1, ETAT_CALCUL 0, picto 7 (turn right), ALT 3F FF, flags 0 0, ARRIVEE 3F FF, DISTANCE_PRECONS 00 0A (100 m), HEURE 1F, MINUTE 3F | from 19:41:44.5: **`87 3F FF 3F FF 00 57 FF`**, 16 times in 15 s |
| 19:41:57 | the inactive set NavigationApp sends (90-92 = 0, DISTANCE_PRECONS 1F FF) | from 19:41:59.6: `00 3F FF 3F FF FF FF FF` again |

- Both calls answered `ok`; the frame on the bus is exactly the one worked out
  from the document's bit layout, about 2 s after the call, and the VUC then
  repeated it once a second until the next change.
- So **anything on the NAC can put Android Auto's next turn into `0x169`**
  through SensorFramework, with the NAC building, timing and repeating the
  frame itself.
- **The display shows it:** the bench's MATT display (a consumer of `0x169`
  in PSA's document) showed **a right arrow and 100 m** (seen by the owner).
- It also showed the street name **"Green Lane"**, which this test didn't send:
  most likely the last street name NavigationApp exported during the TomTom
  route before (`ID_EXPORT_NAV_NOMRUE` `0x229` / `ID_EXPORT_NAV2_NOMRUE`
  `0x0A9`, multi-frame, `NOM_RUE` up to 16 bytes), kept by the VUC or the
  display. The bridge's monitor showed neither ID (maybe it doesn't show
  multi-frame messages): not confirmed. Android Auto gives the next turn's road
  name with every turn, so that could be sent too (the NOMRUE signal IDs are in
  NavigationApp's log format, `ID_EXPORT_NAV_LANE(0x229)...` shows the lane
  variant from 919; the NOMRUE variant's IDs are still to be read).
- The VUC-link copy (`nac-vucspy`) recorded no NAC-to-VUC message during this
  test, although NavigationApp's sends were recorded the same way earlier and
  the frames reached the bus; possibly copies dropped by the driver's queue
  (it drops the oldest when full). Not explained yet.
- The bench was left as NavigationApp had set it (`0x169` inactive).

### The sender in nac-appserver (built, works on the bench, 2026-11-30)

`appserver/cluster.c`. While Android Auto guides (`navigation.json`'s
`active`), it gives SensorFramework the export signals, in its own peer
connection (`dbus_open_peer` in `dbusmon/wire.c`), polling the turn state twice
a second and sending changes at once (and everything shown again regularly, see
"The pop-up needs repeating"):

- **`0x169`** (90-99): ETAT_NAV 1, the pictogram from Android Auto's event and
  side (table above), DISTANCE_PRECONS from the metres (the nearest value of
  PSA's table, `cluster_distance_code`), the rest invalid.
- **The street name, `0x229` ID_EXPORT_NAV_NOMRUE** (943 TYPE_INFONAV = 02,
  944 ZONE_CARTO = 1, 945 NOM_RUE): Android Auto's road of the next turn, UTF-8
  as PSA's document asks (`NOM_RUE`: "Unicode field over 72 bytes max, UTF8"),
  cut at a character boundary, with its 0.
- When guidance ends (focus released or 5 s without a turn), or `CLUSTER` is
  switched off while guiding: the "inactive" values once, and an empty name.
  Nothing is sent while it isn't guiding, so the NAC's own navigation is left
  alone.
- **Switched by `CLUSTER=1`** in `etc/aanav.conf` (off by default; Tasks →
  Custom → Android Auto turn-by-turn: settings), re-read when the file
  changes, no restart. `-K` names the file (`""` = never), `-y` writes the
  calls to a file instead (tests).

**What the bench taught (each found by a route test with the MATT):**

- **`0x0A9` (ID_EXPORT_NAV2_NOMRUE, 999-1001) is rejected here:** with those
  IDs in a call, SensorFramework answers "One or more signals are not supported
  by setSignals" (and still sends the `0x169` part). Only `0x229` is used.
- **The street name needs a call of its own.** In one call with the `0x169`
  signals it was accepted (no error) but `0x229` never reached the bus; alone,
  it goes out at once, as an ISO-TP message the VUC builds: e.g.
  `10 0C 81 47 65 72 67 65` / `21 6C 79 20 75 2E 00` = 12 bytes, `0x81` (type 2
  "current street", mapped) + "Gergely u.\0". On the VUC link that is channel
  02, type 02: `02 02 02 29 <length> <data>`. SensorFramework's log string
  "setSignals buildUSDTFrame with first ID" suggests the multi-frame decision
  is taken from the first ID of a call.
- **The MATT** (the bench's display, a consumer of `0x169` and `0x229`) showed
  the arrows (right `87`, left `86`, the flag `98` at the destination) and the
  distance counting down in PSA's steps, and took the street name from `0x229`
  (a hand-sent "TEST STREET" replaced the "Green Lane" a TomTom route had left).
- A whole route on the bench: every turn and distance on `0x169`, every road on
  `0x229` ("toward Kelemen u.", "Gergely u.", "Kelemen u.", "Mongol u.",
  "Ugor u. 5"), and the end of guidance sent; no failed calls. The MATT showed
  the street names changing with the turns (seen by the owner).

**Non-ASCII street names** (route to Lámpagyár utca, 2026-11-30): all went
out as UTF-8 ("Lámpagyár u." `4c c3 a1 6d ...`, "Kápolna tér", "Ihász u.",
"Vaspálya u", "Kőér u" `4b c5 91 c3 a9 72 ...`). The MATT showed "á" and "é"
correctly, but "Kőér" as "K_ér": its font seems to lack "ő" (U+0151, outside
Latin-1; "á", "é" are in it), so "ű" most likely shows as "_" too.

**Street name replacements** (`STREET_MAP`, `MAP` in `etc/aanav.conf`): with
`STREET_MAP=1` (the default) nac-appserver replaces text in the street name
before sending it, as the `MAP=from>to` lines say (one per line, UTF-8, each
side at most 15 bytes, at most 64; the first match from the left wins at each
position); with `STREET_MAP=0` names go as they are. No `MAP` line at all
means the defaults `ő>ö`, `Ő>Ö`, `ű>ü`, `Ű>Ü` (`CLUSTER_DEFAULT_MAP` in
`cluster.h`, `DEFAULT_MAP` in the manager); `MAP=` alone means no replacements.
A `#` after a blank starts a comment. Re-read when the file changes, and a
changed name is sent again at once. The manager's settings Task has a checkbox
and the table as one line ("ő>ö Ő>Ö ű>ü Ű>Ü"). Bench (route to Lámpagyár
utca): "Kőér u" went out as "Köér u" (`4b c3 b6 c3 a9 72 20 75`) and the MATT
showed "Köér u"; names without those letters were unchanged.

**Signal IDs per firmware:** the IDs in this document are those of 42.01.72.32.
`nac-appserver` has a table of how far they move on the other firmwares
(`sigmap.c`) and picks the line by `/etc/os-release`. `CLUSTER_OFFSET` in
`etc/aanav.conf` (default 0) is only used on a firmware that isn't in it. See
[FIRMWARE_FILES.md](FIRMWARE_FILES.md#display-signal-numbers).

**Roundabouts: the exit on the MATT** (`ID_EXPORT_NAV_ZOOM`, 2026-11-30).
`0x169`'s pictogram 5 is only a circle. The MATT also takes the zoom variant
of `0x229` (TYPE_INFONAV 01, "Export Z2 combine"), which the NAC's own
`NavZoomMsg` (libAfwNavExport.so) sends as 29 signals, **946-974**:
TYPE_INFONAV, FIN_CONSIGNE (1 ongoing, 0 end of instruction), DISTANCE_CONS
(5 bits, PSA's table to 2.4 km, the same codes as DISTANCE_PRECONS),
SEG_DEC_1-8, **SEG_ANGLE_1-15** (957-971: 0 off, 1 basic, 2 arrow, 3 one way),
SEG_MQ_RP (972, the roundabout), NUM_PICTO_CONS (973), NOM_RUE (974). By hand
on the bench (photos by the owner):

| Sent | The MATT showed |
|---|---|
| SEG_MQ_RP 1, segments 2-15 basic, 1 arrow, NUM_PICTO_CONS 5 | a circle with an arrow down: pictogram 5 is PSA's "U-turn at a roundabout", the segments ignored |
| the same with only segment 5 an arrow | the same arrow down |
| **NUM_PICTO_CONS 0**, segment 5 arrow | the roundabout drawn from the segments: the entry from the bottom, the arrow up-right (112.5°) |
| NUM_PICTO_CONS 0, segments 4, 8, 12 arrows | an exact cross: right with the arrow head, up and left as plain spokes |
| then `0x169` turn right and NOMRUE "BACK" | still the roundabout: NOMRUE doesn't replace the zoom |
| a ZOOM with FIN_CONSIGNE 0, everything off, then NOMRUE "BACK" | the right arrow and "BACK" |

So the segments are 22.5° apart, counter-clockwise from the entry (segment n
at n × 22.5°: 4 right, 8 straight on, 12 left), the convention of Android
Auto's angle. Only one arrow head is drawn (with several arrow segments, the
first one); the others become spokes.

nac-appserver encodes the exit as the angle / 22.5, rounded to segment 1–15
and mirrored for side 1. The ZOOM sets the exit segment to arrow, with
`NUM_PICTO_CONS=0` and `SEG_MQ_RP=1`. `0x169` keeps pictogram 5. Side 1
(left-hand traffic) is an inference. SensorFramework accepts ZOOM in a
call of its own, like NOMRUE.

### MATT guidance over another screen

The capture `can_capture/AEE2010_dest_in_2026_12_03_19_06_25.txt` covers
19:06:17.640–19:06:25.101. Its eight `0x169` frames have guidance active,
`NUM_PICTO_PRECONS=0x3F` and `DISTANCE_PRECONS=0x1FFF`. The latter two
values indicate no valid next-turn instruction in those frames. Neither
`0x229` nor `0x0A9` appears in the file, so it does not capture the
pop-up's opening or closing.

In the shipped `libNavigationAppLogicLib.so.1.0.0`,
`CAdviceState::sltInstructionAppeared` sets the detailed pictogram,
visibility, street and distance. `CNavExportDisplayProxy` forwards
visibility through `CNavExportFunctionDetailedInstructionNavZoom` to
`NavZoomMsg::setInstructionStatus` for `0x229` ZOOM. Earlier bench
testing showed that a ZOOM can latch a maneuver on the MATT and that
`FIN_CONSIGNE=0` dismisses it.

Android Auto turns uses the same ZOOM on the existing `CLUSTER=1` path.
It shows each maneuver for four seconds at 1 km, then shows it again from
400 m until the maneuver changes or guidance ends. The distance thresholds
and preview duration implement the driver's observation. The approach
uses the measured distance, before rounding to CAN distance codes. Normal
turns use the fixed pictogram and roundabouts with an exit angle use
segments. When dismissing a ZOOM, the sender sends `FIN_CONSIGNE=0`
before resuming NOMRUE or showing the next maneuver. The basic `0x169`
guidance continues between prompts.

With `LOG=1`, nac-appserver logs each time the pop-up opens and closes, with the reason, in
`/tmp/nac-custom/60-appserver.log`: the preview is over, the phone's step
changed, no turn or no distance from the phone for 5 s, or the phone ended
the guidance. `t` is the clock of the hook's logs, so the lines can be matched
to the messages in `nac-aanav-raw.log`. **Logs > Copy logs to USB** on the NAC
page brings both to a PC. Added to find out why a turn came and went several
times in slow traffic, 350-200 m before it (seen in the car, December 2026).

**`LOG` in `etc/aanav.conf`** (off by default, since the log has the route's
streets in it): the hook logs turns, distances and the raw messages, and
nac-appserver the pop-up's lines. Both read it from the file, the hook every
3 s, so changing it restarts nothing. With it off, only the hook's status and
focus notes are written. It also records the NAC's system log ("Reading the
logs (DLT)").

#### The pop-up needs repeating (car log, 2026-12-16)

In the car the pop-up, also the arrival flag, came and went at Csilla utca,
Martinovics tér (about 250 m) and Gyöngyike óvoda. The log shows it open the
whole time, with the phone's turn and distance coming every 1-2 s. But the
sender sent the ZOOM only on a change, and above 100 m the distance codes are
50 m apart: the bus was silent for 26 s at 106 m (Csilla utca, standing),
5 s at 250 m (Martinovics tér) and 5-10 s per step before the óvoda. Nothing
else repeats 0x229 (a transfer goes out once per call).

So the car's MATT most likely drops a pop-up that isn't refreshed for a few
seconds; the next distance step brought it back. That is an inference: its
timeout wasn't measured, and the bench MATT, another unit, kept a pop-up.
That inference was wrong, or not the whole cause: release 17 repeated the
pop-up every second and it still came and went. See the next section.

#### The NAC's own navigation writes over ours (car logs, 2026-12-16 afternoon)

The system log (`NAVS SSNE`, "NavExportLib_TX") lists what NavigationApp itself
sends. Without a TomTom route it still follows the car, and while Android Auto
guides it keeps sending

- `0x169` with **ETAT_NAV 0**, no distance and a compass heading (pictograms
  8-23) each time the heading changes;
- `0x229` NOMRUE with the **current** street, or an empty one.

They are the same signals as ours and the last write wins. Our pop-up was open
all the time, with the phone's data coming:

| Place | Pop-up open | "No guidance" from the NAC | Our next 0x169 after |
|---|---|---|---|
| Gyöngyike óvoda (flag) | 57 s | 8 times | 0.3-6.9 s |
| Martinovics tér | 24 s | 8 times | 0.2-3.9 s |
| Kelemen u. | 51 s | 9 times | 1.8-9.2 s |
| Kőbányai út, first log, with lanes | 98 s | never | - |

The first three are where the owner saw it flicker. On the bench the car never
moves, so it doesn't happen there.

**Since then NavigationApp is muted while Android Auto guides** (`navmute.c`,
`QUIET_NAV=1`, the default; with `CLUSTER=1` only). Each of its display messages
goes out through a `send()` of its own in `libAfwNavExport.so`, with one call in
it, at +0x28, to the common `EventMessage::send()`:

| Function | Offset | Call | Message |
|---|---|---|---|
| `InfoNavMsg::send` | 0x16898 | `ebffbd24` | 0x169 |
| `NavNomRueMsg::send` | 0xe6f0 | `ebffdd8e` | 0x229, street |
| `NavZoomMsg::send` | 0xdb8c | `ebffe067` | 0x229, pop-up |
| `NavLaneMsg::send` | 0x102b8 | `ebffd69c` | 0x229, lanes |

nac-appserver (root) writes a NOP (`e320f000`) over the four calls through
`/proc/<pid>/mem`, and the calls back when the guidance ends. `send()` then
returns an error, which its caller (`NNavExportDisplayProxyPrivate::send`)
ignores. BL <-> NOP is a change ARM allows while other cores run the code, one
aligned word at a time. NavigationApp isn't restarted and nothing on the disk
changes; its other messages (Nav2, compass rose, hybrid data) go on.

- Every word around the calls is checked first: with another firmware nothing is
  written.
- Looked at again every 2 s, in case NavigationApp was restarted.
- Unmuted when the guidance ends (also when a TomTom route takes over: the phone
  loses the navigation focus), with `CLUSTER=0` or `QUIET_NAV=0`, when the
  service ends, and at its next start if it was killed.
- What NavigationApp meant to send while muted isn't sent later; its next change is.

Bench, 2026-12-16: four calls out and back, also after SIGTERM and after SIGKILL
and a new start; NavigationApp kept its pid and stayed active. The bench
NAC doesn't move, so its own messages going quiet is still to be seen in the car:
in the system log, no `NavExportLib_TX` while nac-appserver logs "kept off the
displays".

Muted, only changes are sent, as TomTom does. Where it can't be muted, everything
shown is sent again: `0x169` and the pop-up (or the lanes) about twice a second,
`0x169` and the street about once a second without a pop-up (`POPUP_REPEAT_MS`,
`GUIDANCE_REPEAT_MS`); the NAC's write then shows for up to half a second.

**Kőbányai út is another cause, ours:** the lanes and the turn arrow took turns
there. Each new distance or bar step sent the zoom and then the lanes, and the
zoom takes the lanes' place until the lane frame. TomTom sends no zoom while its
junction view shows. Since then neither does nac-appserver; the zoom comes back
when the lanes end.

A side note from the tests: the peer address `getSockAddress` hands out
sometimes refuses the next connection ("auth: REJECTED EXTERNAL ...") and the
one after works; nac-appserver keeps its connection and reconnects on a
failure, so it isn't affected.

### Far turns: TomTom vs Android Auto (bench, 2026-12-09)

The owner saw TomTom's turn page show the next turn from far away (48 km),
and Android Auto's only near a turn. Findings:

- **TomTom's frames** (`AEE2010_dest_in_2026_12_04_16_45_*.txt`, the last
  km before turns): `0x169` with the arrow and distance (plus the arrival time
  and destination distance), the ZOOM pop-up from 300-400 m counting down in
  PSA's steps, then FIN_CONSIGNE 0. Between instructions it sends pictogram
  63 with the distance invalid. It also sends `0x0A9` (NAV2), which nothing on
  the bench acknowledges (the VUC repeats its first frame).
- **The MATT shows far turns from our frame:** `nac-clustertest --picto 7
  --meters 48000` (`0x169 87 3F FF 3F FF 02 57 FF`) showed the right arrow and
  48 km. Pictogram 0 shows an open road; 63 an empty page.
- **What the phone sends** (Google Maps, Lockito mock route onto the M3,
  `nac-aanavmon`): a turn and a distance every 1-2 s at any distance, and the
  real next maneuver where there is one: e.g. off-ramp right "Exit 151 E71 E79
  M30" from 138 km (`unit` 2, display rounded to km), which the MATT showed
  with its arrow and 136 km. But where the road changes name or number, Maps
  reports that as the step: event 2 (name change), side 3, "M3", 5.6 km. That
  goes out as pictogram 0 (open road) with the distance to that point. Android
  Auto gives only the current step, so the turn after it can't be shown there.

### The pop-up's countdown bar (bench, 2026-12-09)

TomTom's pop-up (`0x229` ZOOM) lights all 8 `SEG_DEC` segments, then puts
them out from `SEG_DEC_1` over the last 50 m: `FF` at 50 m, `7F`/`3F` at 40,
`1F` at 30, `07` at 20, `03`/`01` at 10, `00` at 0. It also draws the turn
from the segments rather than a fixed pictogram: for Petőfi út (right)
`6B FF 02 01 00 00 00`, i.e. SEG_ANGLE_4 arrow, SEG_ANGLE_8 plain,
SEG_MQ_RP 0, NUM_PICTO_CONS 0.

On the bench MATT (`nac-clustertest --picto 7 --meters 40 --bar B
[--junction 4]`): with our fixed pictogram (NUM_PICTO_CONS 7) **no bar
showed**; drawn as TomTom's, the bar shrank with SEG_DEC. So the sender now:

- sends the bar while the pop-up is open: 8 segments down to 50 m, then
  round(metres × 8 / 50) (`cluster_bar`), and the zoom again when it changes.
  The phone's distance comes only every 1-2 s, which at 50 km/h (3.6 s for
  50 m) gave 2-3 of the 8 steps. So between distances the bar counts down at
  the speed of the last two (`cluster_meters_now`: pairs 0.5-5 s apart, at
  most 70 m/s; at most 3 s of guessing), never back up, and the sender checks
  every 150 ms while it runs. Bench, 2026-12-10 (Lockito route): every step
  went out, `FF 7F 3F 1F 0F 07 03 01 00`, and the owner saw a smooth countdown;
- draws ordinary turns as a junction (`cluster_junction`): the exit an
  arrow (right: turn 4, slight 6, sharp 2, ramp and fork 6, merge 7; left
  mirrored), straight on (8) plain, no roundabout. U-turns, roundabouts and
  an unknown side keep their previous pop-up.

**No other style** (bench, 2026-12-10). A `CLUSTER_JUNCTION` setting for the
old fixed-pictogram pop-up was tried and removed: the MATT draws no fixed
pictogram inside a ZOOM (NUM_PICTO_CONS 6/7, bar empty, also a hand-sent
`nac-clustertest --picto 7 --meters 300 --street FIXED --bar 0`: the street,
no arrow), and with no ZOOM at all it showed no pop-up at a real turn (one
pop-up with the fork pictogram once appeared from `0x169` alone, but not
again). So ordinary turns are always drawn as junctions. Steps that Maps
reports as "straight" (event 14, side 3; also some motorway junctions, e.g.
"Exit 13 M0") get no pop-up: the turn page shows the open road.

Confirmed with a real Android Auto route (Lockito mock, bench): a right turn
went out as `6B FF 02 01` at 150 m, `62 07` at 20 m, `60 00` at 0 m, then
`5B` (closed); the owner saw the drawn junction and the bar shrink. Note:
force-stopping Google Maps (adb) cuts its turn feed to the car although the
map stays projected; only reconnecting Android Auto brought it back.

**Not tested yet:** what a real instrument cluster (`CMB`) shows, and miles/yards
(the distance is always sent as metres; the NAC's own export has imperial
encoders for cars set to miles).

## Media: the active source and Android Auto's track (2026-12-01)

The web app took the radio for the source while Android Auto played, as the
MATT does. Two of the NAC's own services say what really plays; both are on
the system bus, so nac-appserver listens to them without a hook.

**Bench capture** (`dbus-monitor --system`, radio → Android Auto music → radio):

- **The audio manager** (GENIVI, `com.contiautomotive.Multimedia.AudioManager`,
  `/com/contiautomotive/Multimedia/AudioManager`,
  `org.genivi.audiomanager.CommandInterface`). `GetListMainSources`
  (`na(qs(nn)q)`: result, then id, name, availability, class),
  `GetListMainSinks` (`na(qs(nn)nnq)`) and `GetListMainConnections`
  (`na(qqqnn)`: id, source, sink, delay, state). Sources seen: 1 `SRC_RADIO`,
  39 `SRC_AAP_MEDIA`, 48/49 USB, 50 `SRC_BT_STREAMING_STEREO`, 51 iPod,
  53 `SRC_ML_MEDIA`, 54 `SRC_INTERNET_STEREO`; sinks 1 `SINK_MAIN_INTERN`
  (the speakers), 16 `SINK_SOUNDGEN_MIX` (beeps). A switch is
  `NewMainConnection (qqqnn)` for the new source (state 1 connecting), then
  `MainConnectionStateChanged qn` 3 and 4 (disconnecting, disconnected) and
  `RemovedMainConnection q` for the old one, then state 2 (connected) for the
  new one.
- **The Android Auto service** (`com.contiautomotive.AAPService`):
  `Media.newPlaybackMetadata` `ssssssuu` (device, song, album, artist, cover
  art PNG under `/tmp/androidauto/media/`, playlist, duration in seconds,
  rating; once per track), `Media.newPlaybackStatus` `sisubbb` (device, state
  1 playing / 3 paused, the phone's app, position in seconds, shuffle, repeat,
  repeat one; every second while playing),
  `ResourceSynchronization.newAudioStatus` `siii` (device, stream 3 = media,
  2, 1 active / 2 not) and `CEDevice.newConnectionState` `siii`.
  MediaHMI's `sgnCurrentDeviceType` says 13 for Android Auto, 0 for the radio.

**Built in:** `appserver/media.c` starts a thread with two bus connections
(signals; calls). It asks the audio manager for the three lists (retrying
every 5 s until it answers), then follows the two match rules (the AAPService
sender; the audio manager's CommandInterface signals) and reconnects if the
bus goes. Each body is read by its own signature; a bad list reply keeps what
was known. `-M` turns it off (tests).

`GET media.json`:

```json
{"ok":true,"data":{"source":{"id":39,"name":"SRC_AAP_MEDIA","androidAuto":true},
 "androidAuto":{"connectionState":2,"audioActive":true,"playing":true,"state":1,
  "app":"AIMP","positionSec":32,"shuffle":false,"repeat":false,"repeatOne":false,
  "statusAgeMs":652,"song":"Ma Önről Álmodtam","artist":"Kredenc",
  "album":"Lenn A Délibábos Hortobágyon","playlist":null,"durationSec":291,
  "art":"/tmp/androidauto/media/AAP_IMG_1796105348.png","metadataAgeMs":17525}}}
```

`source` is what is connected (state 2) to the main sink; `androidAuto` is
true for the `SRC_AAP*` sources. Unknown values are `null`. The track details
are the service's latest, so after an appserver restart they come with the
next track (the status within a second while playing); `statusAgeMs` and
`metadataAgeMs` say how old they are.

**Bench (2026-12-01):** with the radio, `source` was 1 `SRC_RADIO` and the
Android Auto fields null; after switching to Android Auto music (AIMP), the
reply above: source 39, playing, the position counting up, accents intact.
At the next track ("Wake Me Up (Sax Version)", Avicii vs Syntheticsax) the
reply followed with the new title and `art` path. The service writes each
cover as a new `AAP_IMG_<n>.png` (256×256 RGB PNG, `rw-rw----` root) and
deletes the earlier track's files; on a track change it first sent the app's
placeholder (AIMP's logo, 1.4 kB, three times), then the real cover (63 kB),
so `art` is the latest metadata's and a reader must fetch it before the next
track removes it.
Tests: `test_media` (the capture's signals, list replies, escaping, pause,
junk), `test_media` in test_appserver.py (`-M`). While skipping through
tracks the folder filled with a new file per track (27 in two minutes, kept);
once, the file `art` had just named was gone seconds later, so a reader
can't count on it staying. For a track with a cover the placeholder comes
first and the real cover 10-25 s later, as a new metadata signal.

**The cover: GET mediaart.json** (`media_art_reply`): the file in the latest
metadata's `art`, base64, like `navturn.json`:

```json
{"ok":true,"data":{"art":"/tmp/androidauto/media/AAP_IMG_1796105460.png","type":"image/png",
 "width":256,"height":256,"bytes":63026,"png":"iVBORw0KGgo..."}}
```

The web app fetches it when `media.json`'s `art` changes and checks that the
reply's `art` is the one it asked for (a skip in between gives the next
track's). `"png":null` when there is no cover, the file is already gone, it
isn't a PNG (up to 512 kB), or the path isn't a file straight in
`/tmp/androidauto/media` (the path comes from a bus signal, so nothing else
is read). A 63 kB cover is an 84 kB WebSocket frame (64-bit length).

**Bench (2026-12-01):** after a restart `media.json` knew the source but no
track until the next one; then `mediaart.json` returned the newest file byte
for byte (AIMP's placeholder for tracks without a cover), and `"png":null`
once it had been deleted. With covers: the 63 kB Wake Me Up cover and a
136 kB one (Sting & Shaggy, 44/876: a 182 kB frame) arrived intact, the same
MD5 as the files. Tests: `test_media` (a cover in a temporary
directory; a non-PNG, a missing file, `/etc/passwd`, `..` and a subfolder
refused), `test_media` in test_appserver.py (`mediaart.json` with nothing).

**Still open:** using both in the web app (bridge repo).

### The track on the MATT: 0x328 (2026-12-01)

The MATT showed the radio while Android Auto played. It gets the audio
display from `0x328` (ID_EXPORT_AUDIO-like, ISO-TP, the MATT answering the
flow control on `0x2DC`), built by **ExportController** (`/usr/bin/ExportController`,
DLT app `ECtl`, its CAN part context `CANE`): the media app and the others
hand it objects per source (through `/tmp/data_export_fifo`, libExportClient's
`dataexport::IExport*` classes; `IExportAndroidAuto` has setTrackName,
setArtistName, setAlbumName, setApplicationName, setTrackNumber,
setAlbumCover), it maps the audio manager's source to its own (39
SRC_AAP_MEDIA → 10) and sends the frame through SensorFramework `setSignals`.

**Its tables** (ExportController 42.01.72.32: per source a frame type, per
frame type the fields and their SensorFramework IDs, read from the binary):

| Layout (first nibble) | Export sources | Signals |
|---|---|---|
| 0 radio | 0 | 1055 = 0, 1056-1063 (band, frequency, ...), 1064 station text |
| 1 phone | 13 | 1065 = 1, 1066, 1067, 1068 text |
| 2 media | 1-7 (CD, USB, ...) | 1069 = 2, 1070 media type (3 bits: 0 CD, 1 changer, 2 iPod, 3 USB, 4 Bluetooth, 5/6 AUX), 1071 mute, 1072-1075 (1 byte), 1076 track number, 1077 track count (2 bytes), 1078 text |
| 4 projection | 8-12, 15 (10 = Android Auto) | 1080 = 4, 1081 (7 for Android Auto), 1082 mute, 1083 (0), 1084 text |
| 3 off | 14, 17 | 1079 = 3 |

Texts up to 90 bytes (60 on some display generations: `GenType`, the bench
logs `MATT_GEN3`).

**What the NAC sends for Android Auto:** the projection layout, twice a second,
with the app's name and not the track: `4E 00 00 00 00 00 00 "Android Auto:
AIMP"` (`4E`: layout 4, 1081 = 7, not muted; the text from byte 7). The media
app gives ExportController no track objects for source 10 (`processCANData
ExportSource: 10 no_objects: 0` every second).

**Bench (2026-12-01, with the owner's OK), `sigset` by hand, the bridge
recording `0x328`:**

| Sent | On the bus | The MATT showed |
|---|---|---|
| 1080 = 04, 1081 = 07, 1082 = 00, 1083 = 00, 1084 = "Wake Me Up" | `4E 00 00 00 00 00 00 "Wake Me Up"` (about 3 s after the call; it replaced the NAC's frame) | **the radio still**: the MATT ignores layout 4, which is why it showed the radio during Android Auto all along |
| 1069 = 02, 1070 = 03 (USB), 1071-1075 = 00, 1076 = FF FF, 1077 = FF FF, 1078 = "Wake Me Up" | `26 00 FF FF FF FF "Wake Me Up"` | **"Wake Me Up"** |

A transfer goes out once per call (no repeat by the VUC in the next 30 s, and
the NAC sent no frame of its own over it); the MATT keeps the last one.
`sigset` takes a value's bytes comma-separated (`1084:57,61,...`), a run of
hex digits is read as one byte.

**Built in** (`cluster.c`, under the same `CLUSTER=1` switch as the turns):
while `media.json`'s source is Android Auto, the cluster sender's loop gives
SensorFramework the media layout (1069 = 2, 1070 = 3 USB, 1071-1075 = 0,
1076/1077 = FF FF, 1078 the text) each time the text changes. The text is
"Title - Artist" (just the one known, "Android Auto" before the first track
after a restart), with the street name table applied (ő → ö), UTF-8. The MATT
shows 46 characters of it (see below), so a longer one gets its title
shortened with ".." and keeps the artist, cut to 20 characters:
"A much longer song title that will .. - Avicii". (Until 2026-12-09 the title
alone.) For other sources nothing is sent; the NAC's export
takes the MATT back. Log lines: `cluster: Android Auto's track on the MATT`,
`cluster: track no longer sent (another source)`.

**Bench (2026-12-01, 5 min recorded, about 60 track skips, radio and back):**
each title went out 0.2-0.5 s after the NAC's own projection frame for the
new track (`4E ... "Android Auto: AIMP"`, which the NAC sends again with
every track and the MATT ignores); accents as UTF-8 (`Ma \xc3\x96nr\xc3\xb6l
\xc3\x81lmodtam`, `Utols\xc3\xb3 t\xc3\xa1nc`); the radio frame on the switch
(`00 01 04 06 00`) and the sender stopping; back on Android Auto the same
title again (SensorFramework sends a frame for unchanged values). The owner:
the MATT showed each title, the radio, and the title again. Tests:
`test_cluster` (the text and the bench's body byte for byte).

**Only while Android Auto is the source (bench 42.01, 2026-12-09).** With
the radio playing, `nac-clustertest` frames went out complete (bridge
monitor, Destination / Incoming: `10 10 26 00 FF FF FF FF`, `21 "Wake Me"`,
`22 " Up"`, the MATT's flow control `30 00 0A` on `0x2DC` in between) and the
MATT showed **nothing**; with Android Auto playing the same frame shows. So
the MATT takes the media layout only when the NAC's audio source agrees,
which the sender's Android Auto condition already ensures. Not the source
frame `0x165`: it stayed `C0 00 00 00 00` on radio and on USB, and it is not
in SensorFramework's catalogue (no `setSignals` route; nor `0x1A5` / `0x1E5`),
so it most likely comes from the VUC. Where the MATT learns the source was not
found. The NAC's own USB export differs from ours: byte 1 `01` (ours `00`),
track `00 01` / count `00 02`, and the text as three NUL-separated strings
(`title 00 artist 00 album`, a space for an empty one).

**What the MATT shows of the text (same bench, Android Auto playing):** only
the part before the first NUL. Sent in the NAC's layout, "A Title" `00`
"A Artist" `00` "A Album" showed "A Title", with byte 1 `00` and `01` alike
(signal 1075 changes nothing visible). Of a 70-character text it showed the
first 46 and "..", without scrolling. So the artist has to go into the
first part, within 46 characters: the sender's "Title - Artist".

## Reading the logs (DLT)

The services log to `dlt-daemon` (TCP 3490), which keeps up to 10 MB while
no client is connected. **That is full 42 s after boot, and everything later
is dropped** until a client connects (bench, 2026-12-16: connecting 40 minutes
after boot gave the first 42 s, then only new messages). So a problem has to be
recorded while it happens. The kernel's messages (`SYS`/`KMSG`) and the journal
(`SYS`/`JOUR`) go through it too; `dmesg` and `journalctl` themselves reach back
only 10-20 minutes. The NAC's firewall
rejects port 3490 even on loopback (INPUT `--dport 3490` and OUTPUT
`--sport 3490` REJECT rules come before the `lo` accepts), so open it on
`lo` only for the read and close it again:

```sh
RO="-o lo -p tcp --sport 3490 -j ACCEPT"; RI="-i lo -p tcp --dport 3490 -j ACCEPT"
iptables -w -I OUTPUT 1 $RO; iptables -w -I INPUT 1 $RI
dlt-receive -a 127.0.0.1 > /tmp/dlt.txt & p=$!; sleep 25; kill $p
iptables -w -D OUTPUT $RO; iptables -w -D INPUT $RI
grep -a "\[CONN\]\[AAP\]" /tmp/dlt.txt
```

**Recorded by nac-appserver:** with `LOG=1` in `etc/aanav.conf` it does this by
itself (`nac/apps/appserver/src/dltlog.h`): `/tmp/nac-syslog/syslog-NNNN.dlt.gz`,
16 MB each before compression, the newest 64 MB kept. On the idle bench the log
grows 13-35 KB/s, and recording it takes about 1 % of one core. **Copy logs to
USB** brings the files along, with what `dmesg`, `journalctl`, `ps` and others print at that
moment and the NAC's crash reports. Read them with DLT Viewer (unpack first;
`zcat` of several in order is one valid file). The timestamps are the uptime in
seconds, the clock of `t` in the hook's logs.

To find out why an Android Auto session ended, look for, around that time:

| In the log | Means |
|---|---|
| `SYS`/`KMSG`: `USB disconnect`, resets, errors on the phone's port, before the end | cable, port or the phone's USB |
| `No PingResponse within time received`, no USB message before it | the phone went silent |
| `REMOTE_DISCONNECT`, `OnByeByeRequest` | the phone ended it |
| `DISCONNECT_SESSION`, `onEndSession reason` | the NAC ended it |
| a new pid of `conn_AndroidAutoProjection.out`, a crash report | the service crashed or was restarted |

The strings are from the firmware's libraries; only the wireless sessions'
`No PingResponse` and `onEndSession` have been seen in a log so far.

The Android Auto service logs as app `AAP-` (context `409-`), its HMI logic as
`AAPL`.
