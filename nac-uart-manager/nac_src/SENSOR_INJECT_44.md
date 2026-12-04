# SensorFramework signal injection on firmware 44.07.05.22

Why the cluster / media-on-MATT export (`nac-appserver`, `cluster.c`) does not
work on firmware `NAC_SOC_SYS_44.07.05.22`, and what it takes to restore it.
Companion to ANDROID_AUTO.md ("SensorFramework's API"). The bench NAC used here
is 44.07 at `192.168.100.57:2222` (root, dropbear; no sftp-server, so pull files
with `base64`). Firmware backups (no need to copy off the NAC):

- 44.07: `C:\GIT\NAC_experiment\NAC_firmware\44-07-05-22_NAC-r0`
- 42.01: `C:\GIT\NAC_experiment\NAC_firmware\42-01-72-32_NAC-r0`

`/usr/bin/SensorFramework` sha256 (first 16) 44.07 `562e2173ab5602e2` (314420
bytes), 42.01 `711865a356324dc7` (313140). `/usr/bin/ExportController` 44.07
`7947024887456c62`.

## TL;DR (2026-12-04, corrected)

**Injection is NOT blocked on 44.07.** An earlier note here claimed 44.07 drops
the peer connection on `setSignals` (a hardening gate). That was wrong: it was a
bug in the throwaway test client (`sigtest`), not the firmware. With a correct
client:

- **`setSignals` works on 44.07.** Nav signals (ids 90-99, frame `0x169`) are
  accepted and injected; the connection stays up.
- The **media-track block fails because the catalogue drifted**, not because of
  any gate. On 44.07 signal **id 1078 is a numeric signal capped at 2048**, not
  the text field it was on 42.01. `cluster.c` still sends the 42.01 media block
  (1069-1078, with 1078 = up-to-90-byte track text), so SensorFramework rejects
  it with a D-Bus error reply (`invalid argument`), the connection intact.

So `cluster.c` needs its **0x328 media block remapped for 44.07** (a code
change), *not* a binary patch to SensorFramework. The nav/turn half of the
feature should already work on 44.07.

## What the feature does

`cluster.c` injects signals into SensorFramework over a peer-to-peer D-Bus
connection (`ISensorServer.setSignals`, `a(iiay)`), the same way the NAC's own
navexport / ExportController does. SensorFramework validates each signal id and
value against the coded CAN catalogue, assembles the CAN frame and emits it; the
VUC repeats it. Two users:

- nav turns -> `0x169` / `0x229` (signal ids 90-99, 943-974), under `CLUSTER=1`
- Android Auto track title -> `0x328` MATT media layout, same switch

The connect dance (ANDROID_AUTO.md, confirmed on 44.07): system bus
`ISensorConnection.getSockAddress()` -> `unix:path=/tmp/ovip-SensorServer<N>`
(a fresh socket per call), connect, **SASL EXTERNAL**, then `setSignals` on
`/com/contiautomotive/sensorserver`, interface
`com.contiautomotive.sensor.ISensorServer`.

## How the wrong "gate" diagnosis happened, and the proof it was wrong

The first probe (`sigtest`) built the `a(iiay)` body with a `put_sig` that wrote
the inner byte-array (`ay`) length **twice**: once explicitly, then again inside
`dbus_put_bytes` (which writes the count itself). That shifted every struct after
the first. SensorFramework uses **GLib GDBus** (`g_dbus_*`, 37 symbols; identical
library set in 42.01 and 44.07), whose parser cannot resync after a malformed
body and **closes the connection** - which looked exactly like a "drops the
connection on setSignals" gate.

Proven with GDBus's own parser (`Gio.DBusMessage.new_from_blob`, the call the
server runs on every frame it reads), fed the exact bytes each builder emits:

- `sigtest`'s `a(iiay)`: **REJECTED** - `Wanted to read 92 bytes but only got 0`
  (92 = the second nav id, read as an array length: the doubled-length shift).
- The **corrected** `a(iiay)` (identical to `cluster.c`'s `put_signal`):
  **ACCEPTED**, parses as `([(90,0,[0x01]),(92,0,[0x07])],)`.
- `registerFor` (`ai`) and `getCanVersion` (no body): accepted both ways - which
  is why only the body-bearing `setSignals` appeared to "drop" with the old
  client.

**`cluster.c`'s `put_signal` was always correct** (`id`, `0`, then one
`dbus_put_bytes`). Only `sigtest` had the bug.

## Re-test on the bench NAC (correct client), 44.07

With `nac-appserver` stopped (so its 2 s retry loop wasn't competing) and a
corrected client:

```
nav   {90:01, 92:07}      setSignals = 0   conn alive   <- WORKS
media {1069:02, 1078:AB}  setSignals = -1  conn alive   <- error reply, not a drop
```

- `getCanVersion` returns **2** on 44.07.
- Validity sweep (one `setSignals` of a single 1-byte value per id): ids 88-100
  **and** 1060-1140 are all individually *accepted* (the ack only means "queued",
  not "produces a valid frame"). So the media ids are not "unknown"; the whole
  media failure is about the **combination and the values**, surfaced only when
  SensorFramework assembles the frame.
- `getSensorList(criteria)` / `getSensorInfo(id)` use a **different id space**
  (sensors 0-11), not the fine signal ids - `getSensorInfo(90)` is "unknown id"
  even though `setSignals({90})` works. They can't enumerate the signal catalogue.

### The decisive log

DLT (app `Sens`, context `Sens`) while sending `cluster.c`'s exact 0x328 media
frame with text "TestTrack":

```
SensorFmk: error on USDT signal: 1078 has value: 21605, higher than max allowed 2048
SensorFmk: Error invoking setSignals(): invalid argument!
```

`21605 = 0x5465 = "Te"` (first two bytes of the text). So **on 44.07 id 1078 is a
numeric field (max 2048 ~ 11 bits), not the 90-byte text signal it was on
42.01.** The 42.01 media block (`SIG_AUDIO_MEDIA_TYPE_SOURCE=1069 ...
SIG_AUDIO_MEDIA_TEXT=1078` in `cluster.c`) is stale on 44.07.

Side note from the same capture: `NAVS/NavA: "Cluster display is not supported in
car"`. The bench may be coded without cluster-display support; whether the MATT
shows anything at all is also a **car-coding** question - ELLENŐRIZENDŐ, separate
from the catalogue drift.

## Where the catalogue lives

The signalId -> (frameId, bit-width/max, offset) table is compiled into
`/usr/bin/SensorFramework` (`CCanProvider` / `CSensorDataProvider`:
`isValidTxSignalId`, `getExtendedId`, `g_CanAppMsg_MaxId`, `buildUSDTFrame`).
`libCanPlugIn.so` (37 KB) only holds the catalogue **type** selector
(`SET_AE_2010` / `SET_AE_2004`) it sends to the VuC, not the table. There is no
plain-text catalogue file in the firmware; the "max 2048" for 1078 comes from
this compiled table.

## To restore the media track on 44.07 (remaining work)

Find the **0x328 media layout for 44.07** (the ids, their widths, which one is
the text) and update `cluster.c`'s media block + `cluster.h` doc. Two routes:

1. **Live capture of ExportController building 0x328.** ExportController is the
   authority (cluster.c's current ids came from its 42.01 tables). With a media
   source active it builds the MATT media frame and the ids are its signal list.
   On the bench, the periodic MATT build is `ECtl`/`CANE` (`buildSensorFwkList
   ... with frame type = N`); the per-signal ids need a more verbose context or
   reading ExportController's static tables. frame type 2 = media.
2. **Static: dump SensorFramework's catalogue table.** From `getExtendedId` /
   the `g_CanAppMsg` table, recover signalId -> frameId and per-signal width, then
   list every signal on frame `0x328` (808) in order. Cross-check against 42.01
   (where that list is 1069-1078) to confirm the method. REA/objdump on the build
   VM; both binaries are at `~/validate` / `~/ec` there.

A cheap discriminator while probing: send a deliberately oversized value and read
`SensorFmk: error on USDT signal: <id> has value: <v>, higher than max allowed
<max>` to learn each id's width; the text field is the byte-string one that
accepts a long payload. The media block keeps its 42.01 *shape* (type-source,
small fields, two 16-bit track fields, then the text), which helps recognise it.

## Bench hygiene

- `nac-appserver` was stopped for the clean test. `start.d/60-appserver.sh`
  restarts it at the next boot; to restore now, re-run it (it backgrounds the
  binary). It is **not** a supervised loop, so a kill stays dead until reboot.
- `/tmp` probes (`sigtest`, `senum`, `sweep`, `mprobe`) are wiped by any reboot.
- DLT reads need the loopback firewall rules for 3490 (ANDROID_AUTO.md "Reading
  the logs"); each run here opened and closed them.
- `cluster.c` still churns SensorFramework peer sockets while `setSignals` keeps
  failing (reconnect-on-error every 2 s). A back-off belongs there regardless of
  the remap; the socket pool itself (~34-42 `/tmp/ovip-SensorServer*`) was never
  the real problem.
