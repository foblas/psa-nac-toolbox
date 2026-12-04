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

Confirmed end to end on the bench (44.07.05.22): an injected title at base 1084
shows on the MATT - and **still shows after a clean reboot with
`TYPE_EXP_MEDIA_CAN` at its disabled default `0` in force from boot**. So the
media telecoding keys (zone 2104 / `Telecoding_Fct_AUDIO`) do **not** gate this
injection path; the signal-id shift is the whole fix and no vehicle coding is
needed. (The keys are read by SensorFramework's ExportComponent and likely gate
the stock media exporter, not our direct `setSignals`.) See "The telecoding media
keys" below.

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

## Firmware coverage (checked)

The 0x169/0x229/0x328 catalogue blocks were parsed in four `SensorFramework`
images. Within each family the record array is **byte-identical** (42.01 ==
42.03, sha `862d32e5...`; 44.07.05.22 == 44.07.33.32, sha `48b2084d...`), so
`getCanVersion` - and therefore the offset - is constant within a family.

| firmware | 0x328 media block | offset | getCanVersion |
|----------|-------------------|--------|---------------|
| 42.01.72.32 | 1055,1065,1069,1079,1080 | 0 | default (!= 2) |
| 42.03.31.32 | identical to 42.01 | 0 | default (!= 2) |
| 44.07.05.22 | 1070,1080,1084,1094,1095 | +15 | 2 (live) |
| 44.07.33.32 | identical to 44.07.05.22 | +15 | 2 (same catalogue) |

So **42.03.31.32 and 44.07.33.32 need no new `offset_for_can_version()` case** -
each maps onto an existing family, and the existing `case 2 -> 15` / default 0
already covers them.

## The telecoding media keys (do NOT gate the injection path)

Static finding (solid): three telecoding functions in group `Telecoding_Fct_AUDIO`
(zone 2104) concern media export, and **SensorFramework's own ExportComponent
reads them by name** (`ERG_OVIP_BTEL_TYPE_EXP_MEDIA_CAN_000` etc., alongside
`ssw_ExpComp*`, `GetAudioExportFrame`, `setAudExportId`), as does the stock
`ExportController`. They are per-vehicle coding, identical across all four firmware
images, set with a diagnostic/coding tool - not a firmware-version difference.

| telecoding function | ERG registry | id | firmware default |
|---------------------|--------------|-----|------------------|
| TYPE_EXP_MEDIA_CAN  | ERG_OVIP_BTEL_TYPE_EXP_MEDIA_CAN_000  | 0x01008495 | 00 |
| TYPE_EXPORT_MEDIA   | ERG_OVIP_BTEL_TYPE_EXPORT_MEDIA_000   | 0x01008494 | 00 |
| OPTION_EXPORT_MEDIA | ERG_OVIP_BTEL_OPTION_EXPORT_MEDIA_000 | -          | 00 |

**Settled by a reboot test (44.07.05.22):** `TYPE_EXP_MEDIA_CAN` was set to its
disabled default `0`, the NAC was rebooted cleanly so that value was in force from
boot (not a runtime toggle), and an injected title at base 1084 **still showed on
the MATT**. So these keys do **not** gate the direct `setSignals` -> CAN path -
the signal-id shift is the whole fix, and nac-appserver needs no vehicle coding
for the track to reach the cluster. (Runtime toggles `2 -> 1 -> 0` had no effect
either, consistent with the telecoding being read only at boot.)

They are still read by SensorFramework's ExportComponent and by the stock
`ExportController`, so they most likely gate the **stock** media exporter (the
app-driven path we bypass) or configure something other than frame emission.
`TYPE_EXPORT_MEDIA` / `OPTION_EXPORT_MEDIA` were not separately reboot-tested;
since the CAN key does not gate our path, they are unlikely to.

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
3. **Confirm on the NAC** with the `nac-clustertest` tool (manager task "Send a
   test track to the cluster"): `nac-clustertest --offset <offset> --text "..."`
   sends the media frame at `1069 + offset` and prints ACCEPTED / rejected (it is
   rejected at the wrong base). Step the offset until it is ACCEPTED and the text
   appears on the MATT; that offset is the one to add below. The tool reuses the
   appserver's own frame (`cluster_test_inject` in cluster.c), so what it shows
   matches the live Android Auto track.
4. **Add one case** to `offset_for_can_version()`:
   `case <catalogVersion>: return <offset>;` and rebuild
   (`tools/build_nac.py`), which reruns the tests.

Steps 1-2 need only the firmware image, not a live NAC: parse the extracted
`usr/bin/SensorFramework` straight off disk (the scratchpad `cat_fw.py` /
`arr.py` do exactly this, comparing the 0x229/0x328 blocks and the record-array
hash against a known-good image). A byte-identical array means the same offset
and the same `getCanVersion`, so no new case is needed - that is how 42.03.31.32
and 44.07.33.32 were cleared. To then see the track on the cluster, the telecoding
gate must be on (see "The telecoding gate").

Verbose SensorFramework logging (for step 2/3 cross-checks) needs the loopback
firewall for port 3490 (ANDROID_AUTO.md "Reading the logs") and
`dlt-control -a Sens -c Sens -l 5 127.0.0.1`; set it back to `255` and close the
rules afterwards. At verbose level `setSignals` logs
`buildUSDTFrame with first ID <id>` / `frmId for first ID : <internalFrameId>`,
which maps a signal id to its (internal) frame.

## Still to verify (ELLENŐRIZENDŐ)

- **Media telecoding keys** do not gate the direct-injection path (reboot test
  with `TYPE_EXP_MEDIA_CAN = 0` from boot still displayed). Their exact role for
  the stock exporter, and `TYPE_EXPORT_MEDIA` / `OPTION_EXPORT_MEDIA`, were not
  pursued further.
- **42.01's `getCanVersion`.** Assumed `!= 2` (so 42.01/42.03 keep offset 0).
  The 42.x catalogue differs from 44.07's and is byte-identical between 42.01 and
  42.03, so both behave the same; the literal version number was not read off a
  live 42.x unit (`SensorFramework` carries only `.dynsym`, and no ARM decompiler
  was available here). If a 42.x unit ever reports version 2, add an explicit
  `case` for it - read `having can catalog version` from its boot log.
- **Zoom (0x229) shift** is taken from the catalogue comparison (+15, same as
  media); only the media frame was probed live for acceptance and display.

Resolved since the first draft: the MATT display **is** verifiable on this bench
- the injected title shows once the telecoding gate is on (see above).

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
