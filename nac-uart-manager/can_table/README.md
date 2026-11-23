# The CAN table (AEE2010)

One table that describes the AEE2010 comfort frames the NAC sees in both
directions: **parse** (CAN frame → the bridge's car state) and **generate**
(car state → CAN frame, which is what the bridge sends the NAC). It is data, so
fixing a decoding mistake means changing the table, not rebuilding the NAC's
nac-appserver.

| File | |
|---|---|
| `aee2010.json` | The table: the 25 AEE2010 frames the bridge parses (all its handlers but 0x260, the settings menu). |
| `decoder.js` | The table-driven decoder for the bridge's web app (parse direction). |
| `test_decoder.mjs` | Its unit tests: `node can_table/test_decoder.mjs`. |
| `crosscheck.py`, `crosscheck.cpp`, `crosscheck.mjs` | The cross-check against the bridge's C++ `Parse()` (below). |

## Where it is used

- **The bridge is reachable:** the web app uses the bridge's `carstate.json`
  as before. The bridge decodes AEE2001, AEE2004 and AEE2010 itself, so the
  table isn't involved.
- **No bridge, app running from the NAC:** the car is AEE2010 (that's what the
  NAC talks). nac-appserver answers `GET canframes.json` with the NAC's CAN
  frames as they are (`nac_src/appserver/frames.h`), and the web app decodes
  them with `decoder.js` into the same fields the bridge's `carstate.json` has
  (`createCanDecoder(table).feedHex(id, hex, ms)`, then `.values(now)`), so the
  pages don't change. In the web app this is `app/src/car/nacCarState.js`: it
  wraps the platform bridge, and when `GET carstate.json` comes back
  `bridge-offline` it asks for `canframes.json` (the frames since its last
  read) and answers with the decoded fields instead.

`canframes.json`: request data `{"since": seq, "run": run}` from the previous
reply (none at first). The reply has `run`, `seq`, `snapshot` and `frames`
(`["0F6", "4E631D96D75F5F00", age_ms]`, oldest first). With `snapshot: true`
it is the latest frame of every ID instead of the frames since `seq`: start
over from those. The service keeps the last 512 frames, so polling every 1–2 s
loses nothing at the bench's rate (about 15 frames/s).

**The web app's copies:** `python can_table/copy_to_webapp.py` copies
`decoder.js` and the table (as an ES module, `aee2010.js`) into the bridge
repo's `webapp/app/src/car/`; `--check` only compares. This folder is the
master; change them here.

nac-appserver decodes nothing itself (its C++ decoder, `carstate.cpp`, was
removed on 2026-11-23): `carstate.json` is the bridge's or `bridge-offline`,
and the web app decodes `canframes.json`. A decoding fix is a change here,
copied into the web app, never a new nac-appserver.

**The bridge's code** in `bridge/src/` is a copy of the files the cross-check
compiles (the AEE2010 handlers of the table's IDs, `CarState.hpp`,
`CarStateFields.hpp` and what they include); `bridge/SOURCE.txt` names the
bridge commit. `python tools/update_bridge_src.py [--bridge-repo PATH]`
refreshes it (the build machine's `g++ -MM` says which files are used).

Bench test (2026-11-23): nac-appserver on the NAC in its default mode, no
bridge named; the web app's own request code (`socketBridge.js` +
`nacCarState.js`, run in node over an SSH tunnel) got `bridge-offline` for a
plain `carstate.json` and 27 decoded fields through the wrapper.

## The format

```text
message   "0x0F6": { length, minLength?, periodMs?, offsetMs?, staleMs?, checked, fields: [...], mux?, conditions? }
field     { state?, <location>, width?, parse?, generate?, transform?, when?, json?, note? }
location  byte: n, bits: "a-b"     bits of one byte; bit 0 = least significant; no bits = whole byte
          bytes: "a-b"             several bytes, big-endian unless order: "little"
state     a carstate.json field: "Rpm"; or "Struct.member" for a member of one
          ("CarSignalLights.left_turn_indicator"), placed by "members"
```

**Directions.** A field with `state` and a location maps both ways: parse
writes the frame bits into the state field, generate writes the state field
into the frame bits. Where a field is one-way or asymmetric it says so:

- `"parse": false` / `"generate": false`: that direction doesn't use the field.
- `"parse": {...}` / `"generate": {...}`: that direction differs from the plain
  mapping (a different source, a constant, a map...).

**Operations (data, no code):**

| | |
|---|---|
| `"const": v` | generate: always v |
| `"state": "X"` | generate: take this state field instead of the field's own |
| `"map": {"0": 0, "default": 1}` | value → value; `"default"` for the rest; `"skip"` as a result = don't write. Also for comparisons: `{"2": 1, "default": 0}` is "== 2" |
| `"add": n` | parse: add n (0x276's year: 2000 + 7 bits) |
| `"const": v` in parse | parse: always v, with no location (0x3E7's MaintenanceSignTimeBlinking) |
| `"width": n` | only the n least significant bits of a `bytes` value (0x276's 14-bit urea in bytes 5–6) |
| `"select": "FLAG", "true": {...}, "false": {...}` | generate: pick by a bridge configuration flag (`USE_IGNITION_SIGNAL_FROM_SOURCE_BUS`) |
| `"when": "name"` | parse: only for frames that match the message's named `conditions` (all of them) |
| `"mask": "..."` | generate: only these bits of the value are sent |

**Named transforms**, for logic that doesn't fit the operations:
`"transform": "fanSpeed"` names a pair of functions written by hand (in
`decoder.js`, and in C++ once handlers are generated), each with a parse and a
generate side. A transform at message level (`"generate": {"transform":
"doorsPopup"}`) gets the whole frame and the state, and may keep state between
calls. Of the five frames, only these two needed one.

**Multiplexed frames.** `mux` names the selector bits and gives `fields`
common to all cases plus `cases`; generate cycles through the values
(`"cycle"`), as 0x120 does.

**`members`** says where each struct member sits in its carstate.json field
(`DoorStatus` is one byte, `AirConditionerStatus` its first 8 bytes, little
endian). It comes from the bridge's `CarState`: `crosscheck.py
--update-members` writes it, and the cross-check fails when it's out of date.

**`staleMs`**: a field from this message is left out of `values(now)` when its
last frame is older. Set for 0x0F6 and 0x120, which the VUC passes on
periodically; most IDs come only when they change, so their silence means
nothing.

**JSON.** As carstate.json: a number up to 2^53, a decimal string above
(`"json": "uint64"` marks where that happens). `decoder.js` keeps every value
as 8 bytes, so it needs no BigInt. `"json": false` marks state that isn't a
carstate.json field (the VIN, the bridge settings 0x161 and 0x276 overwrite):
in the table for the generate side, skipped by the decoder.

**`checked`** says which direction has been checked against the bridge:
`"both"` for the first five frames (parse by the cross-check, generate by
running the bridge's `Generate()` with single fields set), `"parse"` for the
other 20. Their entries are plain two-way mappings taken from `Parse()`; the
constants and special cases their `Generate()` adds aren't in the table yet.

**How the 20 were written:** a probe ran each bridge `Parse()` with one frame
bit set (on an all-0 and an all-1 frame) and recorded which carstate.json bits
changed. Plain copies became entries directly; what didn't fit (the `==`
comparisons of 0x036, 0x236 and 0x2E1, 0x276's year and urea, fields outside
carstate.json) was written by hand from the code. The cross-check then
confirms all of it.

## The cross-check

```powershell
python can_table/crosscheck.py
```

It builds `crosscheck.cpp` on the build VM with the bridge's code in
`can_table/bridge/src` (the handler and member lists come from the table,
`crosscheck_gen.h`), feeds 20000 random frames of the table's IDs to the
bridge's `Parse()` (short frames, all-0 and all-1 bytes, the doors pop-up
included), and feeds the same frames to `decoder.js`. Every carstate.json
field must be the same after every frame. After the bridge's handlers change,
copy them again first (`python tools/update_bridge_src.py --bridge-repo ...`).

Result (2026-11-23): passes for all 25 frames with nothing differing, with
the bridge's 0x0F6 fix (finding 1; before it, exactly KeyPosition, Ignition
and FactoryMode differed, and patching in the fix made them match). Two deliberately
wrong entries (a byte order, a comparison value) make it fail on exactly
those fields. On the bench, the NAC's own frames (0x0E6, 0x0F6, 0x120 from
the bridge) decoded by `decoder.js` from `canframes.json` gave the same 20
values as nac-appserver's C++ decoder (since removed).

## Findings in the bridge's code

1 and 6 are fixed in the bridge repo (2026-11-23, not committed there); the
others are unchanged.

1. **Fixed: 0x0F6 byte 0: `key_position` was 1 bit wide in the bridge, 2 in the spec.**
   PSA's MESSAGERIE_HABITACLE_AEE2010 3.44, p. 517 (CONF_DONNEES_BSI_LENTES;
   PSA numbers bytes from 1, bit 7 = MSB) gives byte 1 as: bits 7–6 MDE_CFG
   (0 plant, 2 client), bit 5 PARC_USINE, bits 4–3 ETAT_PRINCIP_SEV (0 stop,
   1 contact, 2 DEM = starting), bit 2 ETAT_GEN (generator operational), bits
   1–0 ETAT_GMP (0 not running, 1 starting, 2 running, 3 stopped by
   stop-start). The bridge's `CanDash1_2010_Byte1Struct` (`CAN_0F6_2010.h`)
   declared `key_position : 1`, so key position was bit 3 only and
   factory_mode and config_mode sat one bit too low: STARTER (0b10) went out
   as 0, and "client" config mode (2) reached the NAC as 1 ("free"). Seen on
   the bench: the bridge's 0x0F6 started with 0x4E. Fixed with
   `key_position : 2` in `CAN_0F6_2010.h` (and the bridge's round-trip test
   now checks bit 5, mask 0x3F). (`EngineRunning` is really ETAT_GEN.)
2. **0x0F6 bytes 5 and 6 are fine:** by the spec data[5] is the outside
   temperature and data[6] the filtered one, so `Parse()` reading data[5] is
   right; only the struct's names (`Field6`, `ExternalTemperature`) are one
   byte off.
3. **0x120 bit 55** (data byte 6, bit 7) of blocks 2 and 3 isn't sent by
   `Generate()`: neither block's byte-7 struct assigns its bit 7. Both blocks
   also contain a duplicated assignment (block 2 sets byte 6's
   `e_parking_assistance_system_faulty` twice, block 3 sets
   `e_power_steering_faulty` twice), which looks like a copy slip where another
   bit was meant. Hence the generate masks. `Parse()` also stores the status
   byte (byte 0) in AlertHistoryN, as the AEE2004 handler does.
4. **0x1A1:** the doors pop-up's rear-screen bit (byte 4, bit 7) is neither
   sent nor read. (Since bridge commit 9c9d2da, 0x236 carries
   `DoorStatus.rear_window_open` both ways, byte 7 bit 0; it is in the table.)
5. **0x350 Direction:** CarState's `Direction` is 8 bits, the frame has 4 per
   side; generate sends only the low 4 bits.
6. **Fixed: 0x276 month was 0-based:** `TimeProvider::Process()` set
   `Month = tm_mon` (0–11), while `SetDateTime()` takes 1–12 (`month - 1`)
   and `FuelRefillTracker` accepts only 1–12. So the bridge's 0x276 tells the
   NAC October on 23 November (seen on the bench), and January would be 0.
   Fixed with `tm_mon + 1` (the web app's time page, 0x39B and
   `SetDateTime()` already use 1–12).

## Open points

- Where the table lives in the end: next to the handlers in the bridge repo,
  with the web app bundling it.
- Whether `bits` should allow fields that cross a byte boundary (none of the
  five need it).
- The generate side of the 20 `"checked": "parse"` frames: read each
  `Generate()` for its constants and special cases, then check a JS or
  generated C++ `Generate()` against the bridge's the same way.
- `periodMs`/`offsetMs` are only on the first five frames.
- Settings frames such as 0x260 map into the bridge's configuration rather
  than CarState: left out for now.
