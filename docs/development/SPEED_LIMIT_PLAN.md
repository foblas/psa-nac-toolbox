# Speed limits from OpenStreetMap (plan)

Android Auto doesn't send the speed limit (also not in newer versions, see
[ANDROID_AUTO.md](../research/ANDROID_AUTO.md)). The NAC's own navigation sends
one in `0x1E9`, but from its TomTom map, which gets old. The plan: look the
limit up in a map file made from OpenStreetMap, which anyone can renew.

**State (2026-12-16):** written and tested on the bench NAC; a drive is missing
(see "Still to do"). For users: [SPEED_LIMITS.md](../guides/SPEED_LIMITS.md).

## Making a map

```
pip install osmium
python tools/make_speed_map.py hungary
python tools/make_speed_map.py --list            # countries; --list germany: its parts
```

It downloads the country from Geofabrik (kept in `build/osm`) and writes
`dist/nac-speedmap-hungary-<date>.dat`. Hungary: 333 MB to download, about a
minute to convert, 431,000 roads in 18.2 MB. `--at LAT,LON,HEADING FILE` looks a
position up. The format and the reference road matcher are in
`tools/speed_map.py`, the tests in `manager/tests/test_speed_map.py`.

The maps are under the Open Database License: anyone passing one on has to name
"© OpenStreetMap contributors". They aren't part of our releases.

## Compared with TomTom on two drives in Budapest (747 s moving)

| | OpenStreetMap | TomTom on the NAC |
|---|---|---|
| Had a limit | 747 s (100%) | 577 s (77%) |

Both had one for 577 s: the same for 528 s, different for 49 s. Most of those
49 s are TomTom being on a wrong street, at the start and around turns. One
stretch of 13 s really differed (30 against 50).

**TomTom's gaps come from the position, not the map.** The position the NAC's
navigation uses (`CEA.Navigation.GPSCurrent`, `MapMatchedPosition`) ran away by
hundreds of metres, even by kilometres while the car was parked. The plain
satellite position stayed right: in the system log as `$GX` lines, once a second,
with speed and heading. Matched with it, the car was on an OpenStreetMap road all
the time, typically 2-3 m from its line. So:

- The app must read the satellite position, not the matched one, and not
  `org.genivi.positioning.EnhancedPosition` either: its service logged the same
  runaway position (81 km/h while parked).
- TomTom's limit is only a fallback, and only while its position agrees.

## Coverage in Hungary

Share of the road length that has a limit in OpenStreetMap:

| | Primary | Secondary | Tertiary | Residential |
|---|---|---|---|---|
| Budapest (centre, Kőbánya) | 100% | 99% | 89% | 84% |
| Győr | 95% | 44% | 30% | 20% |
| Debrecen | 89% | 10% | 26% | 23% |
| Whole country | 82% | 44% | 43% | 22% |

Motorways 98%, trunk roads 91%. So outside Budapest the fallback matters. A
missing limit must not be guessed from the road type: the general limit depends on
whether the road is in a built-up area, which the map file doesn't know.

## On the NAC (bench, 2026-12-16, firmware 42.01.72.32)

**Position.** SensorFramework hands out a message queue with the receiver's own
data, the way the NAC's positioning app gets it:

1. System bus, `com.contiautomotive.sensor`, `/com/contiautomotive/sensor`,
   `ISensorConnection.getGNSSSockAddress()` returns `(ss)`: a peer address and a
   queue name (`/GNSSMq37`).
2. Connect to the address (as for `setSignals`). The queue lives as long as that
   connection: after a disconnect or a crash it is gone. At most 10 exist, the
   NAC uses 4.
3. `ISensorServer.registerFor(ai [0x2001, 0x2002])` on it. Without this nothing
   arrives.
4. `mq_receive` (24 messages of up to 1950 bytes; the sender never waits). Each
   message: u32 id, u32 ms, u16 length, then the data, not aligned:

| ID | Length | Data |
|---|---|---|
| `0x2001` position | 32 | u64 ms, double latitude, double longitude, float altitude, u32 valid (1 latitude, 2 longitude, 4 altitude) |
| `0x2002` course | 24 | u64 ms, float speed (m/s), float climb, float heading (degrees), u32 valid (1 speed, 4 heading) |

Both came once a second. The bench has no reception, so they held zeros with
valid 0. The fields' order is from the matching `$GX` lines of the car's log and the
structures' sizes: the first drive has to confirm it.

**The limit in `0x1E9`.** The car side reads `VITESSE_CONSEIL` (signal 154),
which is also where TomTom's limit goes.

- `setSignals` with 154 alone changes only that byte; the camera, display and
  traffic fields stay. Seen on the CAN bus through the bridge.
- NavigationApp sends all five signals again whenever one changes, with its own
  limit. `InfoNav2Msg::setAdvisedSpeed` in `libAfwNavExport.so` takes the value in
  `mov r7, r1` (offset `0x17040`, `0xe1a07001`). `mov r7, #N` (`0xe3a07000 | N`)
  there makes it send ours instead, and nothing else changes. Written and undone
  in the running NavigationApp, as `navmute.c` does it. Not seen at work yet: without
  a position NavigationApp doesn't send a limit.
- TomTom's own limit stays readable: the signal `SpeedLimitChanged(d)` (m/s) of
  `com.tomtom.mapdataaccess.MapDataAccessControl`, `/com/tomtom/mapdataaccess`.

**Connections to SensorFramework.** Connecting right after another connection
closed sometimes fails. An address that was handed out but never connected to
stays (socket and queue) until something connects to it. So `sensor_connect()`
(`sensor.c`) tries the same address for a second before it gives up.

## The app

Part of nac-appserver (`nac/apps/appserver/src/`), on with `ENABLED=1` in
`etc/speedlimit.conf` (the app `speedlimit` is only that file and its description):

- `speedmap.c`: the map's reader and matcher. Gave the same road, limit and distance
  as `tools/speed_map.py` for 21417 positions on Hungary's map. It reads with
  `pread`, well under 1 ms per position on the NAC.
- `speedlimit.c`: position, map, TomTom's limit and position, and which one counts
  (`speedlimit_step`). Without a receiver for 30 s it gives the limit back to
  NavigationApp.
- `navmute.c`, `navspeed_set()`: the instruction in NavigationApp. Undone when it is
  switched off, when the service ends, and at the next start after a crash.
- Maps are in `custom/speedmap/<region>.dat`. The updater checks them with
  `nac-appserver -m FILE`.

Seen on the bench: a stretch of a recorded drive, written into the app's own position
queue, came out as 30 and 50 in `0x1E9`, and as "unknown" 10 s after the positions
stopped. The service uses under 1% of the CPU for it.

**Don't patch `/proc/<pid>/mem` with `dd ... 1<>mem 2>&1`:** dd's "1+0 records"
text goes to the same place, over the code behind the patch. It happened on the bench;
the check of the surrounding words found it. Send dd's messages to `/dev/null`.

## Still to do

A drive with the log on (`/tmp/nac-speedlimit.log`):

- the position's fields, with real reception;
- NavigationApp sending our limit when its own changes;
- TomTom's limit and position as the fallback.
