# SensorFramework signal injection on firmware 44.07.05.22

Why the cluster / media-on-MATT export (`nac-appserver`, `cluster.c`) does not
work on firmware `NAC_SOC_SYS_44.07.05.22` and what it takes to restore it.
Companion to ANDROID_AUTO.md ("SensorFramework's API"). The bench NAC used here
is 44.07 at `192.168.100.57:2222` (root, dropbear; no sftp-server, so pull files
with `base64`). Firmware backups (no need to copy off the NAC):

- 44.07: `C:\GIT\NAC_experiment\NAC_firmware\44-07-05-22_NAC-r0`
- 42.01: `C:\GIT\NAC_experiment\NAC_firmware\42-01-72-32_NAC-r0`

`/usr/bin/SensorFramework` sha256 (first 16) 44.07 `562e2173ab5602e2` (314420
bytes), 42.01 `711865a356324dc7` (313140). `/usr/bin/ExportController` 44.07
`7947024887456c62`.

## What the feature does

`cluster.c` injects signals into SensorFramework over a peer-to-peer D-Bus
connection (`ISensorServer.setSignals`, `a(iiay)`), the same way the NAC's own
navexport does. SensorFramework validates each signal id against the coded CAN
catalogue and emits the frame; the VUC repeats it. Two users:

- nav turns -> `0x169` / `0x229` (signal ids 90-99, 943-974), under `CLUSTER=1`
- Android Auto track title -> `0x328` MATT (ids 1069-1078), same switch

The connect dance (ANDROID_AUTO.md, confirmed on 42.01): system bus
`ISensorConnection.getSockAddress()` -> `unix:path=/tmp/ovip-SensorServer<N>`
(a fresh socket per call), connect, **SASL EXTERNAL**, then `setSignals` on
`/com/contiautomotive/sensorserver`, interface
`com.contiautomotive.sensor.ISensorServer`.

## Symptom on 44.07

`CLUSTER=1`, `nac-appserver` running, log says `cluster: on` then
`cluster: setSignals failed for the track, retrying every 2 s`. Nothing reaches
CAN. Neither the track nor (when guiding) the nav turns appear.

## Diagnosis (2026-12-04)

Walked it down on the bench NAC:

1. `getSockAddress` returned empty at first. Red herring: the socket pool
   (~34 exist at a fresh boot, system-owned) is handed out one-per-call and
   only reclaimed when the client disconnects; `nac-appserver` retrying every
   2 s had consumed the pool. After a reboot with `nac-appserver` disabled
   (`start.d/60-appserver.sh` renamed `.off`), `getSockAddress` returned real
   addresses again (`SensorServer36`, `37`, ... a new one per call).
2. With a fresh address, a small purpose-built client (`sigtest`, built from
   `dbusmon/wire.c`; sources in the session scratchpad) did:
   `getSockAddress` -> `dbus_open_peer` (EXTERNAL auth) -> `getCanVersion` ->
   `setSignals` -> `getCanVersion`. Result on 44.07:

   ```
   getSockAddress = [unix:path=/tmp/ovip-SensorServer42]
   peer connected + authed; getCanVersion before = 0      <- read works
   setSignals = -1                                         <- fails
   getCanVersion after = -1                                <- CONNECTION DROPPED
   registerFor = -1 (also drops the connection)
   ```

   So **the peer connection authenticates and read-only calls succeed, but the
   moment a client calls `setSignals` or `registerFor`, SensorFramework closes
   the connection.** We run as root. This is not signal-id drift (that would be
   a D-Bus error reply with the connection intact), not SASL auth (auth and
   `getCanVersion` succeed), and not the socket pool (that was a secondary
   symptom of the retry loop). It is a 44.07 hardening: external processes may
   read from SensorFramework but not produce signals. The same `wire.c`
   injection worked on 42.01.

## Goal

Find where 44.07 drops the connection on `setSignals` / `registerFor` and
remove the gate (a binary patch to `/usr/bin/SensorFramework`, bind-mounted like
the libbt-spp patch, is acceptable). Cross-reference 42.01's SensorFramework to
confirm what changed.

## Notes for continuing

- Decompile route: REA has no working provider on this Windows host (Ghidra
  wants JDK 21); use the build VM's `arm-linux-gnueabihf-objdump` as for the
  libbt-spp work. The handler logs `SensorFmk: getSockAddress requested.` etc.,
  so string xrefs locate the dispatch.
- `ISensorServer` methods (from the binary's embedded introspection): getSignals,
  setSignals, getHistory, registerFor, unRegisterFor, getSensorInfo,
  getSensorList, getDrivingState, getCanVersion, getControllerList. getCanVersion
  (no body) is allowed; setSignals/registerFor (which produce/subscribe) drop.
- Likely gate: a peer-credential check (`SO_PEERCRED`) or an "is this connection
  a registered producer" flag, consulted only on the mutating methods.
- Restore the bench afterwards: re-enable `60-appserver.sh`, and remember the
  appserver churns SensorFramework sockets while `setSignals` keeps failing — a
  back-off belongs in `cluster.c` regardless.
