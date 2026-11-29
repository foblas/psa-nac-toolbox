# Android Auto: turn-by-turn and speed limit (research notes)

Bench NAC, firmware 42.01.72.32, a phone with Android Auto 1.7 over USB,
2026-11-29. Goal: read the speed limit and the turn-by-turn directions
while a phone navigates in Android Auto.

**Result:** neither reaches anything on the NAC as shipped.

- **Speed limit:** not in this protocol version at all. Android Auto 1.5 (what
  the NAC speaks) has no speed-limit message. `SpeedData` / `ReportSpeed` go
  the other way: the car's speed to the phone. In Google Maps the limit exists
  only as pixels in the projected video.
- **Turn-by-turn:** the protocol has it (`NavigationNextTurnEvent`,
  `NavigationNextTurnDistanceEvent`), and the NAC has a D-Bus API for it. But
  the projection service deliberately leaves Cinemo's turn callbacks empty, so
  the head unit never offers the phone a turn feed. A small hook loaded into
  that one service could fill them in (design below; not built yet).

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
                          const void *image, int imageLen, int turnNumber, int turnAngle);
/* table + 0x6c */
void fnNavigationNextTurnDistance(void *ctx, int distanceMeters, int timeToTurnSeconds,
                                  int displayDistance, int displayUnit);
```

`road` and `image` are the data of COW `std::string`s (Cinemo passes the
image's length from the string header). Enum values as in Android Auto's
`NavigationNextTurnEvent` (side: left/right/unspecified; event: turn, merge,
roundabout, ...) and distance unit (metres, km, miles, feet, yards, ...);
`displayDistance` is ×1000. Not checked against a real event yet.

Vtable slots (from the C wrappers in `libNmeSDK.so`): `ICinemoAndroidAuto`
+0 AddRef, +4 Release, +0x14 `Setup`, **+0x18 `SetCallbacks`**, +0x1c `SetURL`;
`ICinemoAndroidAutoNavigation` **+0x14 `Start`**, +0x18 `Stop`. QueryInterface
is probably +8 (check before use).

## A hook that would supply them (design, not built)

An `LD_PRELOAD` library for `conn_AndroidAutoProjection.out` only, like the
CAN tap (`CAN_TAP_TASK.md`):

1. Define `CinemoCreateAndroidAuto`: call the real one (`dlsym(RTLD_NEXT)`),
   then give the returned object a copy of its vtable whose `SetCallbacks`
   slot is ours.
2. Our `SetCallbacks(this, table)`: if `table+0x68` / `+0x6c` are NULL, put our
   two functions there, then call the real one. Cinemo keeps the pointer, so
   the endpoint is registered at the next link start.
3. Our callbacks copy the values out without blocking (a datagram to a Unix
   socket, dropped when nobody listens), for nac-appserver and the web app.
   Feeding the service's own D-Bus path instead (`FUN_00064aa4`) would need its
   struct layout and `CDevice` pointer; the socket is simpler.
4. Probably needed: call `ICinemoAndroidAutoNavigation::Start` (QueryInterface
   with `ICinemoAndroidAutoNavigation::iid`, exported by `libNmeSDK.so`) once
   the session is up, since the service never does.

Constraints: link against the firmware's own `libc.so.6` / `libdl.so.2`
(BUILD.md, the exception for shared libraries); return quickly (the unit has
a 10 s watchdog). For a bench test, a runtime drop-in in
`/run/systemd/system/oip-pi-androidauto.service.d/` (tmpfs: gone at reboot)
sets `LD_PRELOAD` without touching the read-only root filesystem.

## Reading the logs (DLT)

The services log to `dlt-daemon` (TCP 3490), which keeps up to 10 MB while
no client is connected, so the log since boot is there. The NAC's firewall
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

The Android Auto service logs as app `AAP-` (context `409-`), its HMI logic as
`AAPL`.
