# CAN on the NAC: where the messages arrive and who parses them

Findings from 2026-11-15, firmware `NAC_SOC_SYS_42.01.72.32_NAC` (build
`NAC_SOC_SYS_42.01.72.32_NAC#1-200318`). Read-only investigation over SSH
(open file descriptors, loaded libraries, `/proc`, `/dev`); nothing was decoded
or changed on the unit.

## Summary

- Linux itself is **not on the CAN bus**: there is no `can0`/SocketCAN
  interface, no CAN protocol in the kernel (`/proc/net/can` doesn't exist,
  `/proc/net/protocols` has no CAN), and no CAN interrupt.
- The vehicle buses are handled by a separate **vehicle microcontroller**,
  called **VUC** in the firmware. It talks to the i.MX6 over a serial line.
- The CAN data arrives on **`/dev/vuc_can`**, read by **`SensorFramework`**
  (`/usr/bin/SensorFramework`) through its plugin **`/usr/lib/libCanPlugIn.so`**.

## Update 2026-11-16: `/dev/vuc_spy` gives a complete copy (verified)

The `vuc` driver (`ntw.ko`) copies **every frame to and from the VUC** into
`/dev/vuc_spy` (channel 0x26) while someone has it open, and nobody does in
normal operation. It's a copy: reading it takes nothing away from
SensorFramework. Tested on the bench with `nac-vucspy`
(`nac-uart-manager/nac_src/vucspy/`, a small read-only reader), 5 s:

- 216 frames, all parsed: 108 from the VUC, 108 to it (almost all acks).
- **Channel 02 = `vuc_can`:** `0x0E6` 54 frames **98–104 ms apart** (the
  full rate; a second reader on `vuc_can` got one every 0.5–3 s), `0x0F6`
  22, `0x120` 5 (1 s apart), plus status (type 7) and clock sync (type
  0x0a). Same IDs as before on the bench; a car will have many more.
- **Channel 07 = `vuc_tra`:** the VUC's text log, e.g.
  `<3>00h46m08s480~M12~ERR~[TMP] Vehicle Noise Context is set to HIGH`,
  `<5>…~M10~NOT~[DIA] DTC: amAntenna OPEN 2`.
- Messages **to** the VUC show up too (dir 0), e.g. `81 0c 32`.
- SensorFramework kept its PID (826); nothing was written anywhere.

One `read()` = one copy:

```
byte 0     1 = from the VUC, 0 = to the VUC
byte 1     1 = main link (rtp)       (only 1 seen)
byte 2..3  0
byte 4..7  time, ms, little-endian   (NAC uptime)
byte 8..   the link frame:
             aa aa            sync
             seq              from the VUC 0x03, 0x04, …; the NAC's acks echo it | 0x20
             len              payload length (0 for an ack)
             payload          channel byte + the channel's message
                              (channel 02 = the vuc_can message, same layout as in
                               CAN_TAP_TASK.md: 02 03 <VUC ms, 4 BE> <ID, 2 BE> <len> <data>)
             checksum         1 byte
           cut at 150 bytes
```

Example, a CAN frame `0x0E6`:

```
01 01 00 00 48 3b 2a 00  aa aa 05 11  02 03 00 2a 3f 55 00 e6 08 00 ff ff ff ff 00 00 00  19
```

### Correction (same day): most IDs are forwarded only when they change

With the VUC tab (nac-uart-manager, F11) running while the owner changed
values on the simulated BSI, **26 IDs** showed up, and each new value arrived
at once. The VUC forwards:

- **periodically:** only `0x0E6` (100 ms), `0x0F6` (~216 ms), `0x120` (1 s,
  multiplexed: 3 payloads in turn);
- **on change (plus once at the start):** the rest, e.g. `0x036`, `0x0B6`,
  `0x0E1`, `0x10B`, `0x126`, `0x128`, `0x161`, `0x168`, `0x1A1`, `0x221`,
  `0x227`, `0x228`, `0x236`, `0x260`, `0x261`, `0x276`, `0x2A1`, `0x2B6`,
  `0x2E1`, `0x336`, `0x350`, `0x3B6`, `0x3E7`. With nothing changing they
  stay silent, which is why a 30 s capture of an idle bench had only the 3
  periodic IDs. Their "period" in the monitor is the time between changes.
- `0x336` / `0x3B6` / `0x2B6` carry the VIN in ASCII (3 + 6 + 8 characters).

**`0x21F` (steering-wheel radio controls) is consumed by the VUC:** it never
appears on `vuc_can`, but a volume+ press (`0x21F` = `08 7D 00`, from the
bridge's `multimediaControl volumeUp`) came out as key messages on
`vuc_key` (channel 5): `01 0c 00/10/05/09`, the same as a knob notch. So
some CAN IDs reach Linux only as converted events on other channels; the
VUC tab's Channels view shows them.

So the "catalogue" explanation below was wrong as the reason for the 3 IDs;
the catalogue may still decide which IDs are forwarded at all (all 26 seen
are in SensorFramework's table).

### Only 3 IDs arrive: the VUC filters by a coded catalogue (first guess, see the correction above)

A 30 s capture had the same 3 IDs (304 × `0x0E6`, 122 × `0x0F6`, 31 ×
`0x120`) and nothing else from the VUC except its log (channel 07), although
a simulated BSI is on the bench sending many more. So the **VUC forwards
only a subset**; Linux never sees the rest.

- `libCanPlugIn.so`'s `g_CanFrameInfo_Table` (0x3c0 bytes, 120 entries of
  `u16 id, u16 kind, u16 group, u16 0`) lists **100 IDs** SensorFramework
  can handle. Group 0 (27 IDs): `0x01C 0x069 0x129 0x131 0x15B 0x165 0x169
  0x19B 0x1A5 0x1A9 0x1DB 0x1E5 0x1E9 0x21B 0x224 0x25B 0x264 0x29B 0x2DB
  0x2E9 0x329 0x35A 0x364 0x385 0x39B 0x3A1 0x3A4`. Group 1 (~70 IDs) is the
  classic PSA comfort set: `0x036 0x0A1 0x0B6 0x0E0 0x0E1 0x0E2 0x0E6 0x0E7
  0x0E8 0x0F6 0x10B 0x120 0x126 0x128 0x160 0x161 0x162 0x166 0x168 0x1A0
  0x1A1 0x1A2 0x1A3 0x1D0 0x1DC 0x1E1 0x1E2 0x1E7 0x1E8 0x217 0x220 0x221
  0x227 0x228 0x236 0x25C 0x260 0x261 0x267 0x268 0x276 0x2A1 0x2A7 0x2A8
  0x2AD 0x2B6 0x2D7 0x2E0 0x2E1 0x2E7 0x31A 0x31F 0x320 0x336 0x345 0x350
  0x361 0x369 0x39A 0x3A3 0x3A9 0x3B6 0x3C5 0x3D0 0x3E0 0x3E1 0x3E7 0x3F0
  0x19C`. Groups 2/3: `0x229 0x00A9 0x328` / `0x2A2 0x1B6 0x305` (several
  entries each: multi-frame/USDT). Kind is 4, 5 or 7. What group 0/1 mean
  isn't known yet (one catalogue each?).
- **Catalogue:** `CCanPlugIn::setCanCatalogType(t)` accepts 0 or 1 (else an
  error) and calls `sendCanCatalogueTypeToVuC(t)`, which writes 3 bytes
  **`42 0f <t>`** to `/dev/vuc_can` (opened `O_WRONLY`). The VUC reports
  its catalogue back as a type `0x0e` message. SensorFramework's strings:
  `getSignalDefaultValue(AEE_2004)` / `(AEE_2010)`, "unknown frameId for
  **codded catalog**", "setCanCatalogType received:". So the catalogue
  (AEE2004 or AEE2010) is part of the NAC's **coding**, and the VUC forwards
  only that catalogue's frames.
- Likely explanation for the 3 IDs: the simulated BSI sends one platform's
  IDs, and the NAC is coded for the other (or the VUC's own list is much
  shorter than SensorFramework's table); `0x0E6`, `0x0F6`, `0x120` would be
  the overlap. Not verified: needs the simulator's ID list and the NAC's
  coded catalogue. The catalogue command and the VUC's `0x0e` answer happen
  when SensorFramework starts; a spy started before that would show both.

So **the "extra layer" doesn't need the LD_PRELOAD tap**: a reader on
`vuc_spy` that unwraps channel 02 is enough, with no root fs change and no
SensorFramework restart. `CAN_TAP_TASK.md` stays as the fallback (e.g. if
some frames turn out to bypass the link copy). Open: whether `vuc_spy`
copies are ever dropped under load (the driver drops the oldest copy when
its queue is full), and the checksum algorithm (not needed for reading).

## Path from the VUC to the applications

```
CAN bus(es) ── VUC microcontroller
                 │  UART, 2 Mbit/s, 8E1  (/dev/ttymxc1)
                 │  ldattach -8e1s 2000000 19 /dev/ttymxc1   (line discipline 19)
                 ▼
          kernel driver "vuc"  (char major 246, /sys/class/vuc, also vuc_sim)
                 │  one character device per function
                 ▼
          /dev/vuc_can ──► SensorFramework ──(libCanPlugIn.so)──► other apps
```

The serial line at 2 Mbit/s is the only path between the two chips seen
here. The `vuc` kernel driver splits the multiplexed stream into per-function
devices. `ldattach` is PID 2326 at the time of writing.

## /dev/vuc_* devices and their users

All are char major 246 (`vuc`). Users were found by matching `/proc/*/fd/*`
links (PIDs from one boot; they change).

| Device | Process (PID) | Likely role |
|---|---|---|
| `/dev/vuc_can` | **SensorFramework** (802) | vehicle CAN data |
| `/dev/vuc_canspy` | **sem_dm_server** (2988) | CAN monitoring ("spy"), probably for diagnostics |
| `/dev/vuc_tra` | sem_dm_server (2988) | unknown ("tra": trace? transport?) |
| `/dev/vuc_dia` | diagMgrProcess (1140) | diagnostics |
| `/dev/vuc_sys` | NodeStateManager (812) | power / lifecycle / system state |
| `/dev/vuc_key` | UIFwkMasterProc (2004) | keys / steering-wheel buttons |
| `/dev/vuc_key2` | AudioSystemAdapter (800) | keys (audio-related) |
| `/dev/vuc_aud` | AudioSystemAdapter (800) | audio control |
| `/dev/vuc_rad` | RadioApp (1191) | radio tuner |
| `/dev/vuc_dab` | rtprouter (4302) | DAB |
| `/dev/vuc_swl` | MotherboardLoad (3003) | software loading / update of the VUC |

`ls -la /dev` listed `vuc_can` and `vuc_canspy` (`crw-rw---- root root`,
major 246, minors 4 and 5). The other `vuc_*` nodes were found through the
processes that hold them open.

## SensorFramework

- Binary: `/usr/bin/SensorFramework`. It is a busy process: about 2–3 % CPU
  and 18 threads in the Monitor tab, with about 11 MB resident.
- It is the **only process with `/dev/vuc_can` open**.
- It is the **only process that loads `/usr/lib/libCanPlugIn.so`**
  (37 008 bytes, dated Mar 18 2020). That library is one of only two files in
  `/usr/lib` and `/usr/bin` that contain the string `vuc_can`; the other is
  `/usr/bin/sem_dm_server`.
- Other plugins and libraries it loads (selection): `libgnssdPlugIn.so`
  (GNSS), `libgyro3dPlugIn.so` (gyro), `libUsbPlugIn.so`, **`libVSC.so`**
  (possibly a vehicle-signal library), `libposgen.so`,
  `libposDiagDtcAccess.so`, `libposDiagDtcClient.so`, `libsem_dm_client.so`,
  `libSystemConfiguration.so`, `liboslib.so`, `liblogmanager.so`,
  `libpersistence_client_library.so`.
- So it collects the car's signals (CAN), GNSS and gyro, which looks like a
  positioning / vehicle-data service. Other apps (`CarInfo`, the navigation
  apps) do not open `vuc_can` themselves; they presumably get the values from
  SensorFramework (most likely over D-Bus or shared memory: not verified).
- It also has `/dev/ttymxc2` open (probably the GNSS receiver).

## Other candidates checked

- **sem_dm_server** (`/usr/bin/sem_dm_server`): holds `vuc_canspy` and
  `vuc_tra`, and contains the string `vuc_can`. It may be a diagnostic or
  logging CAN tap rather than the main consumer. SensorFramework links
  `libsem_dm_client.so`, so the two talk to each other.
- **CarInfo** (`/usr/bin/CarInfo`, thread `CarInfoThread`): no vuc device
  open; its libraries are system configuration, persistence and hwinfo. It is
  probably a consumer of vehicle data, not a CAN reader.
- **brsCore**: the busiest process (~7 % CPU). It has `/dev/spidev2.1` open
  and links I2C libraries; it is not CAN-related as far as seen.
- **avDiranaBoot.exe**: holds `/dev/spidev2.0` (the Dirana audio DSP).
- **DispMgrDaemon**: holds `/dev/ttymxc4`. `/dev/ttymxc0` is the debug
  console.

## Open questions / next steps

1. **Is `vuc_can` raw CAN?** The VUC may already filter, aggregate or
   repackage frames, so what Linux sees could be signals or a proprietary
   message format rather than CAN frames.
2. **Decoding**: the CAN IDs, signal layout and the device protocol are
   probably in `libCanPlugIn.so`, with possibly more in `libVSC.so`. Next step:
   copy both to the PC (`scp -O`) and disassemble them (ARMv7, glibc 2.18).
3. **Device protocol**: the `ioctl`s and read format on `/dev/vuc_can`. Look
   at the kernel `vuc` driver (`/sys/class/vuc`, `/sys/module/*`), and at what
   `libCanPlugIn.so` does with `open`/`read`/`ioctl`.
4. **Watching the traffic**: `/dev/vuc_canspy` looks made for monitoring.
   Reading it (or `strace` on SensorFramework, if a static strace is copied to
   `/tmp`) could show live data without disturbing the app. Opening devices
   other processes use may have side effects; try with care, and preferably
   with the car parked.
5. **Data path to apps**: how SensorFramework publishes the values (D-Bus
   names, shared memory) to CarInfo and the navigation apps.

## Commands used

Run on the NAC over SSH (root, Dropbear on port 2222). The `/proc` scans take a
while over the serial console.

```sh
ls /sys/class/net; ls /proc/net/can; cat /proc/net/protocols   # no CAN in Linux
ls -la /dev | grep -iE "vuc|ttymxc|spi"
grep -E "^ *(246|207|153) " /proc/devices                        # 246 = vuc
tr '\0' ' ' < /proc/$(pidof ldattach)/cmdline                     # ldattach -8e1s 2000000 19 /dev/ttymxc1

# who has which vuc device open
for p in /proc/[0-9]*; do for fd in $p/fd/*; do t=$(readlink $fd 2>/dev/null)
  case "$t" in /dev/vuc*) echo "${p#/proc/} $(cat $p/comm) -> $t";; esac; done; done | sort -u

# which binaries mention vuc_can, and who loads the CAN plugin
grep -l vuc_can /usr/lib/*.so* /usr/bin/*
grep -l libCanPlugIn /proc/[0-9]*/maps
awk '{print $6}' /proc/$(pidof SensorFramework)/maps | grep '\.so' | sort -u
```
