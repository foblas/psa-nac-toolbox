# SensorFramework signal injection across firmware versions

How the cluster / media-on-MATT export (`nac-appserver`, `cluster.c`) is made to
work on firmware `NAC_SOC_SYS_44.07.05.22`, why it broke, and the procedure to
re-derive it for any future firmware. Companion to ANDROID_AUTO.md
("SensorFramework's API").

Bench NAC used here: 44.07 at `192.168.100.57:2222` (root, dropbear; no
sftp-server, so pull files with `base64`). Firmware backups (no need to copy off
the NAC):

- 44.07: `C:\GIT\NAC_experiment\NAC_firmware\44-07-05-22_NAC-r0`
- 42.01: `C:\GIT\NAC_experiment\NAC_firmware\42-01-72-32_NAC-r0`

`/usr/bin/SensorFramework` sha256 (first 16) 44.07 `562e2173ab5602e2` (314420
bytes), 42.01 `711865a356324dc7` (313140).

## TL;DR

Injection is **not** blocked on 44.07 (an earlier note claimed a hardening gate;
that was a bug in the throwaway test client). The real problem: **44.07's CAN
catalogue inserted 15 signal ids below the street / zoom / media blocks, so every
signal id at or above ~900 moved up by +15** (media text `1078 -> 1093`, zoom
type `946 -> 961`), while the low nav block (`0x169`, ids 90-99) stayed put.
`cluster.c` sent the old 42.01 ids, which 44.07 rejects.

Fixed in `cluster.c` by choosing a per-firmware signal-id **offset** at runtime
from `getCanVersion` and adding it to every signal id `>= CLUSTER_SIG_SHIFT_MIN`
(nav is below that, so it is untouched). 44.07 (`getCanVersion` == 2) -> +15,
confirmed on the bench; default 0 keeps the original ids. If a firmware's track
is still rejected, the sender backs off instead of churning, and nav keeps
working.

## Why the first diagnosis ("44.07 gate") was wrong

The first probe built the `a(iiay)` body writing the inner byte-array length
twice (`dbus_put_u32(n)` **and** `dbus_put_bytes`, which writes it again). That
shifts every struct. SensorFramework parses with **GLib GDBus**, whose parser
cannot resync after a malformed body and **closes the connection** - which looked
exactly like "drops the connection on setSignals". Proven with GDBus's own parser
(`Gio.DBusMessage.new_from_blob`): the malformed body is REJECTED
("Wanted to read 92 bytes..."), the corrected body (identical to `cluster.c`'s
`put_signal`) is ACCEPTED. `cluster.c` was always encoding correctly.

With a correct client on 44.07: nav signals (90-99) are accepted and injected;
the connection stays up. Only the media/zoom ids were rejected - the catalogue
shift, not a gate.

## How the +15 shift was found

1. **Confirm injection works.** A correct `a(iiay)` client: `getSockAddress` ->
   `dbus_open_peer` (SASL EXTERNAL) -> `setSignals`. Nav `{90,92}` -> rc 0.
2. **Read the rejection reason** from DLT (app `Sens`, context `Sens`): sending
   the 42.01 media frame logged
   `error on USDT signal: 1078 has value: 21605, higher than max allowed 2048`
   (`21605 = 0x5465 = "Te"`): on 44.07 id 1078 is an 11-bit numeric, not the text
   field - the block moved.
3. **Compare the catalogues.** SensorFramework embeds a 12-byte-per-signal table;
   each record is `[u16 CANid, u16 ?, u16 (bitpos|width), u16 signalId, u32 ptr]`.
   Scanning both binaries for frames `0x229` (zoom) and `0x328` (media) and
   listing the `signalId` fields:

   | frame | 42.01 ids | 44.07 ids |
   |-------|-----------|-----------|
   | 0x229 | 919, 943, 946 | 934, 958, 961 |
   | 0x328 | 1055, 1065, 1069, 1079, 1080 | 1070, 1080, 1084, 1094, 1095 |

   Every id is `42.01 + 15`, with identical widths/bit positions. The low nav
   block (90-99) is unchanged (verified live). So 44.07 inserted 15 ids somewhere
   between 99 and 919.
4. **Confirm on the NAC.** Sending `cluster.c`'s 0x328 frame at base `1069` -> rc
   -1 (rejected); at base `1069+15 = 1084` -> **rc 0 (accepted)**.

## The fix in cluster.c

- `CLUSTER_SIG_SHIFT_MIN` (900): the id below which signals never move (the nav
  `0x169` block, 90-99).
- `offset_for_can_version(getCanVersion)`: `2 -> 15` (44.07), default `0`.
- `detect_offset()` runs once on the first peer connection (reads `getCanVersion`,
  logs `cluster: CAN catalogue version N, signal ID offset +M`).
- `put_signal()` adds the offset to any id `>= CLUSTER_SIG_SHIFT_MIN`, so the
  street (943-945), zoom (946+) and media (1069-1078) blocks follow the catalogue
  while nav (90-99) does not.
- `media_step()` backs off (60 s, logs once) after 5 straight failures instead of
  retrying every 2 s and churning SensorFramework sockets - so an unrecognised
  catalogue fails safe with nav still working.

The unit tests (`test_cluster.c`) run with offset 0, so they still assert the
original 42.01 ids.

## Deriving the offset for a NEW firmware

When the MATT track stops working after a firmware update, the log shows
`cluster: ... backing off` with the catalogue version. To add support:

1. **Read the new catalogue version** on the NAC (what `getCanVersion` returns):
   it is logged at boot as `having can catalog version: N` (DLT, app `Sens`), or
   read it with a small `ISensorServer.getCanVersion` call.
2. **Parse both catalogues** (the new `/usr/bin/SensorFramework` and a known-good
   one) with the 12-byte-record scan above, for frames `0x229` and `0x328`, and
   take the difference of the signal ids. It is a single constant if the fix
   model still holds. (Scanner: scratchpad `cat5.py` in the session that did this;
   the records are `<H ?><H ?><H bitpos|width><H signalId><I ptr>` grouped by
   `CANid`.)
3. **Confirm on the NAC** with a shifted-frame probe: send the media frame at
   `1069 + offset`; expect `setSignals` rc 0 (rejected at the wrong base). The
   `mshift` probe in the session scratchpad does exactly this
   (`/tmp/mshift <base>`), built from `dbusmon/wire.c`.
4. **Add one case** to `offset_for_can_version()`:
   `case <catalogVersion>: return <offset>;` and rebuild
   (`tools/build_nac.py`), which reruns the tests.

Verbose SensorFramework logging (for step 2/3 cross-checks) needs the loopback
firewall for port 3490 (ANDROID_AUTO.md "Reading the logs") and
`dlt-control -a Sens -c Sens -l 5 127.0.0.1`; set it back to `255` and close the
rules afterwards. At verbose level `setSignals` logs
`buildUSDTFrame with first ID <id>` / `frmId for first ID : <internalFrameId>`,
which maps a signal id to its (internal) frame.

## Still to verify (ELLENŐRIZENDŐ)

- **In a car.** This bench has no instrument cluster (`NavA` logs
  `Cluster display is not supported in car`) and no active audio source, so the
  track cannot be seen here. `setSignals` acceptance (rc 0 at base 1084) is
  confirmed; that the MATT actually shows the Android Auto title must be checked
  on a car that has the cluster coded.
- **42.01's `getCanVersion`.** Assumed `!= 2` (so 42.01 keeps offset 0). Not
  re-checked on live 42.01 hardware; if a 42.01 unit ever reports version 2, add
  an explicit `case` for it. Read `having can catalog version` from its boot log
  to confirm.
- **Zoom (0x229) shift** is taken from the catalogue comparison (+15, same as
  media); only the media frame was probed live for acceptance.

## Tools / artifacts (session scratchpad, not in the repo)

Built from `dbusmon/wire.c` on the build VM (`peti@192.168.100.30`,
`arm-linux-gnueabihf-gcc -static`), pushed to the NAC `/tmp` via `base64`:
`sigtest` (connect + a(iiay) sanity), `senum` (getCanVersion / getSensorList),
`sweep` / `wprobe` / `tprobe` (id validity and width/type), `mshift` (shifted
media frame), `gsig` (read-only getSignals - note: TX signals are not readable).
Catalogue parsers `cat4.py` / `cat5.py` and the GDBus validator `gval.py`
(needs `python3-gi`). `/tmp` is wiped by any reboot.

## Bench hygiene

The fixed `nac-appserver` (version `04acc1e`) is deployed and running on the
bench. `start.d/60-appserver.sh` restarts it at boot; it is not a supervised
loop, so a manual kill stays dead until reboot or a re-run. DLT reads here opened
and closed the loopback 3490 rules each time.
