# SensorFramework signal injection across firmware versions

> **Corrected 2026-12-17.** The low signal IDs move too: on 44.07 and 44.02.13.12 the
> turn (90-99) and the speed limit's frame (153-159) are one higher, because a new frame
> 0x0DB got ID 21. "Verified live" below only meant that `SensorFramework` accepted the old
> IDs, which are other valid signals there. 44.02.13.12 moves the IDs from 900 up by 14, not
> 15, and 44.02.16.52 and 44.06.44.22 move nothing. `nac-appserver` now has the numbers of
> each firmware in a table (`nac/apps/appserver/src/sigmap.c`), which
> `tools/signal_numbers.py` reads from a firmware's files; `CLUSTER_OFFSET` is only for a
> firmware that isn't in it. See [FIRMWARE_FILES.md](FIRMWARE_FILES.md#display-signal-numbers).
> What follows is the story of how the first offset was found.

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

Fixed in `cluster.c` by a per-firmware signal-id **offset**, the
`CLUSTER_OFFSET` setting in `etc/aanav.conf`, added to every signal id
`>= CLUSTER_SIG_SHIFT_MIN` (nav is below that, so it is untouched). 44.07 needs
`CLUSTER_OFFSET=15` (confirmed on the bench); the default 0 keeps the original
42.x ids. If a firmware's track is still rejected, the sender backs off instead
of churning, and nav keeps working.

The offset is a setting, not detected: an earlier version mapped
`getCanVersion` to it, but that number was only read on one firmware (44.07:
2), 42.x's was assumed, and nothing ties the catalogue version to this shift.
A setting can be fixed on the car without a rebuild.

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
- `cluster_offset()` reads `CLUSTER_OFFSET=N` (0..`CLUSTER_OFFSET_MAX`, missing
  or invalid: 0) from `etc/aanav.conf`. The sender reads it again whenever the
  file changes, logs `cluster: signal ID offset +N (CLUSTER_OFFSET)`, and resends
  the current frames at the new ids - no restart. Set it from the manager
  (Tasks > Android Auto turn-by-turn: settings), the NAC settings page
  (Android Auto turns), or by hand.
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
the offset is constant within a family.

| firmware | 0x328 media block | CLUSTER_OFFSET |
|----------|-------------------|----------------|
| 42.01.72.32 | 1055,1065,1069,1079,1080 | 0 |
| 42.03.31.32 | identical to 42.01 | 0 |
| 44.07.05.22 | 1070,1080,1084,1094,1095 | 15 (bench) |
| 44.07.33.32 | identical to 44.07.05.22 | 15 (same catalogue) |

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
`cluster: ... backing off`. To find the new offset:

1. **Parse both catalogues** (the new `/usr/bin/SensorFramework` and a known-good
   one) with the 12-byte-record scan above, for frames `0x229` and `0x328`, and
   take the difference of the signal ids. It is a single constant if the fix
   model still holds. (Scanner: scratchpad `cat5.py` in the session that did this;
   the records are `<H ?><H ?><H bitpos|width><H signalId><I ptr>` grouped by
   `CANid`.)
2. **Confirm on the NAC** with the `nac-clustertest` tool (manager task "Send a
   test track to the cluster"): `nac-clustertest --offset <offset> --text "..."`
   sends the media frame at `1069 + offset` and prints ACCEPTED, or FAILED with
   the step and the reason (connecting, no reply within 3 s, or SensorFramework's
   error reply). A wrong base can still be ACCEPTED when its IDs are other valid
   signals (on 42.01, offset 15 is), so the MATT is the real test: step the
   offset until the text appears there. **Play something through Android
   Auto first:** the MATT ignores the media frame while the radio is the
   source, even when it is accepted and goes out on the bus (ANDROID_AUTO.md,
   "Only while Android Auto is the source"). The tool reuses the appserver's own frame
   (`cluster_test_inject` in cluster.c), so what it shows matches the live
   Android Auto track.
3. **Set it** as `CLUSTER_OFFSET` (manager task, NAC settings page, or
   `etc/aanav.conf`). No rebuild; nac-appserver picks it up at once. Add the
   firmware to the table above.

Step 1 needs only the firmware image, not a live NAC: parse the extracted
`usr/bin/SensorFramework` straight off disk (the scratchpad `cat_fw.py` /
`arr.py` do exactly this, comparing the 0x229/0x328 blocks and the record-array
hash against a known-good image). A byte-identical array means the same offset -
that is how 42.03.31.32 and 44.07.33.32 were cleared. To then see the track on the cluster, the telecoding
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
