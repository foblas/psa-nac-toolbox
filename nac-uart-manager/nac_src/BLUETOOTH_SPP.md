# Bluetooth SPP on the NAC: connecting an ELM327 (research notes)

Goal: use the NAC's Bluetooth as an SPP (serial port) client to talk to an
ELM327 OBD adapter, e.g. for live OBD data on the head unit.

Status: **works.** An ELM327 clone ("OBDII") was found, paired, connected
over SPP and answered AT commands through `/dev/pts/0`. Bench NAC, firmware
42.01.72.32. The verified procedure is right below; the rest of this file
is the background.

## Verified procedure

Everything is D-Bus on `com.contiautomotive.Bluetooth.MgrService` (system
bus). Results come as **signals**, so watch them with `nac-dbusmon`
(`nac_src/dbusmon/`, a static D-Bus signal monitor; the NAC has no
dbus-monitor):

```sh
export DBUS_SYSTEM_BUS_ADDRESS=unix:path=/run/dbus/system_bus_socket
nac-dbusmon "sender='com.contiautomotive.Bluetooth.MgrService'" &
B="dbus-send --system --print-reply --dest=com.contiautomotive.Bluetooth.MgrService /com/contiautomotive/Bluetooth/BtObject com.contiautomotive.Bluetooth.Manager"
```

**Service numbers are the 16-bit Bluetooth UUIDs:** SPP = `0x1101` (4353).
(`btcm_usr_connect_service` indexes a table by `service - 0x1100`; the
`bt_services` table lists 0x1101 SPP, 0x1103 DUN, 0x1105 OPP, 0x1108 HSP,
0x110a–0x110e A2DP/AVRCP, 0x1112, 0x1115–0x1117 PAN, 0x111e/0x111f HFP,
0x112f PBAP, 0x1200 PnP, 0x1303, 0x1304.)

**Bluetooth addresses are byte arrays, lowest byte first:** the adapter
`00:1D:A5:06:58:A8` is `array:byte:0xa8,0x58,0x06,0xa5,0x1d,0x00`.

1. **Find it.** `$B.Discover uint32:0 array:byte:0 array:byte:0,0,0,0,0,0 uint32:30`
   → about 10 s later the signal
   `DiscoverStatus [("OBDII", [a8 58 06 a5 1d 00], [00 1f 00], []), …]`.
   With service `0x1101` and the name "OBDII" as filters it found nothing
   (an old adapter doesn't advertise its services), so search unfiltered and
   pick by name.
2. **Pair.** `$B.Authenticate uint32:0x1101 array:byte:<addr> uint32:30 array:byte:0x31,0x32,0x33,0x34`
   → signal `AuthenticationNotification (0, <addr>, [17 zero bytes], true)`:
   a PIN request. The PIN passed to `Authenticate` is *not* used; answer it:
   `$B.SendPasskey array:byte:<addr> array:byte:0x31,0x32,0x33,0x34` ("1234")
   → `AuthenticationStatus (0, <addr>)` (0 = paired; it was 8 when nobody
   answered within 30 s). The adapter is now in `GetDeviceList`, and the
   serial manager announces
   `DeviceAdded "/com/contiautomotive/serial/spp/A85806A51D00/SPP_slave"`.
3. **Link a local port to it.**
   `dbus-send … /com/contiautomotive/Serial/Manager/BtSppObject com.contiautomotive.Serial.Manager.SelectPeers string:/com/contiautomotive/serial/spp/local/COM1 string:/com/contiautomotive/serial/spp/A85806A51D00/SPP_slave`
   (full object paths).
4. **Connect.** `$B.Connect array:byte:<addr> uint32:0x1101`
   → `ConnectionStatus (2, <addr>, 4353)` (connecting), then
   `Serial.Device.Connected "A85806A51D00"` on `COM1`, and
   `ConnectionStatus (1, <addr>, 4353)` (connected), within about 1 s.
   `COM1`: `GetStatus` true, `GetPeer` the `SPP_slave` path, `GetName`
   `/dev/pts/0`.
5. **Talk.** `stty -F /dev/pts/0 raw -echo`, then write commands ending in
   `\r` and read the replies (prompt `>`):

   ```
   ATZ   -> ELM327 v1.5
   ATE0  -> OK
   ATI   -> ELM327 v1.5
   ATRV  -> 11.4V
   ATDP  -> ISO 15765-4 (CAN 11/500)
   0100  -> SEARCHING... (the car's ECU didn't answer: ignition off)
   ```

To undo: `$B.Disconnect array:byte:<addr> uint32:0x1101`; unpair with
`RemoveDevice` (arguments not checked yet).

### When the link drops (tested: dongle unplugged and plugged back)

- On the unplug: `Serial.Device.Disconnected` on `COM1` and on the
  `SPP_slave` object, then `ConnectionStatus (5, <addr>, 4353)` (5 = link
  lost). `COM1` keeps its pty (`/dev/pts/0`) but `GetStatus` is false.
- **Nothing reconnects by itself** (still disconnected 50 s after the dongle
  was back), and **the peer link is cleared** (`GetPeer` "" on both sides).
- `Connect` alone then fails: `ConnectionStatus (2)` then `(0)` (0 = not
  connected).
- **`SelectPeers` + `Connect` again** brings it back in about 4 s, on the
  same `/dev/pts/0`; `ATZ` → `ELM327 v1.5`.

### After a NAC reboot (tested)

- **The pairing stays** (`GetDeviceList` still has "OBDII"), `COM1` is still
  on `/dev/pts/0`, not connected.
- **The `SPP_slave` object is gone**, so `SelectPeers` has nothing to point
  at and `Connect` fails (`ConnectionStatus 2` → `0`).
- **A targeted search recreates it, without pairing again:**
  `$B.Discover uint32:0x1101 array:byte:0 array:byte:<addr> uint32:15` →
  `DeviceAdded ".../A85806A51D00/SPP_slave"` within ~2 s.
- Then `SelectPeers` + `Connect` → connected in ~4 s, same `/dev/pts/0`,
  `ATZ` → `ELM327 v1.5`.

### Reconnect recipe (for a dongle manager)

Keep a chosen, paired dongle connected:

1. If its `SPP_slave` object isn't in `Serial.Manager.GetDevices` (after a
   reboot): `Discover(0x1101, "", <addr>, 15)`, wait for `DeviceAdded`.
2. `SelectPeers(<local port>, <SPP_slave path>)` (the peer link is cleared on
   every disconnect).
3. `Connect(<addr>, 0x1101)`; done on `ConnectionStatus (1, <addr>, 4353)`
   and `Serial.Device.Connected` on the local port.
4. On `Disconnected` / `ConnectionStatus 5` (link lost) or `0` (failed):
   back to 1–3 with a back-off (the dongle may be unplugged for hours).
5. The pty is the local port's `GetName`; it stayed `/dev/pts/0` across a
   drop and a reboot, but ask each time.

Seen in passing: after a reboot the stack also reconnects the phone by
itself (`ServicesDiscovered` for it), but not the SPP dongle.

### The HMI during pairing

Pairing through `Authenticate`/`SendPasskey` shows the HMI's own pairing
page on the screen, and afterwards it asks whether to connect the device for
phone, audio streaming and the address book (it treats it like a phone).
For an adapter, answer no; the SPP link doesn't depend on it.

Notes:

- `BtSvcStatus` signals show the manager's state while working (4/5 →
  discovery, 11–13 → pairing, 18/19 → connecting).
- `DeviceIdentification` arrives after pairing (Device ID record).
- OBD requests need the car awake; give `0100` the first time several
  seconds (the adapter searches for the protocol), and don't send the next
  command before the `>` prompt, or the search is `STOPPED`.

## The Bluetooth stack

- **CSR Synergy, all in user space:** `/usr/sbin/btsvc_main_9300` (two
  processes). The kernel has no Bluetooth (`/sys/class/bluetooth` is missing,
  no RFCOMM/L2CAP sockets), so `hciconfig`, `rfcomm` and BlueZ don't apply.
  Everything goes through this service.
- The binary's help mentions the "Casira" (CSR dev kit) serial port, `-C <dev>`
  and `-B <baud>`.
- Profiles are plugins in `/usr/lib/libbt-*.so.1.0`: spp, pan, pim, tel, msg,
  mms, … **`libbt-spp.so` is loaded** in the running service.
- Settings it reads, by name: `BTSVC_SPP_SUPPORT`, `BTSVC_SPP_PORT`,
  `BTSVC_SPP_PROFILE_UUID` (also DUN, HFG, OPP, PAN, PBAP UUIDs). Where these
  come from isn't known yet.
- The service's log strings show outgoing SPP is supported: "application
  requests SPP queue ID %d to connect to UUID %s on the remote device",
  "If manual connection request is made to SPP. Pause ongoing reconnection".
- Adapter: `GetHostName` = "BT_PEUGEOT", `GetBluetoothStatus` = true,
  `GetVersion` = "CONN_11.43.wk2004.02.01, Chip build id: 65535 (0xffff)".

## SPP ports, bridged to ptys

`com.contiautomotive.Serial.Manager.GetDevices` lists four local SPP ports,
each already bridged to a pseudo-terminal (the plugin's `PortWatch` moves the
data between the RFCOMM channel and the pty):

| Port (object path) | pty | Probably |
|---|---|---|
| `/com/contiautomotive/serial/spp/local/COM1` | `/dev/pts/0` | generic Serial Port Profile (UUID 0x1101), what an ELM327 offers |
| `/com/contiautomotive/serial/spp/local/CEA` | `/dev/pts/1` | a car-app profile (`ERG_OIP_BT_SPP_CEA_UID`) |
| `/com/contiautomotive/serial/spp/local/IAP` | `/dev/pts/2` | iPod / CarPlay (iAP) |
| `/com/contiautomotive/serial/spp/local/PSA` | `/dev/pts/3` | a PSA app |

All four: `GetLocal` true, `GetDte` true, `GetStatus` false (not connected),
`GetPeer` "", `GetAddress` "". The pty numbers were seen once and may differ
after a reboot: ask `GetName` or `GetPortPty`.

## D-Bus API

Service `com.contiautomotive.Bluetooth.MgrService` (system bus; policy in
`/etc/dbus-1/system.d.closed/btsvc.conf`).

### `/com/contiautomotive/Serial/Manager/BtSppObject`

`com.contiautomotive.Serial.Manager`:

| Method / signal | Arguments |
|---|---|
| `SelectPeers` | in `s localDevice`, `s remoteDevice` |
| `GetPortPty` | in `s port` → `s pty` (`"CEA"` → `/dev/pts/1`) |
| `GetDevices` | → `as devices` (the four object paths) |
| signals `DeviceAdded`, `DeviceRemoved` | `s` |

### Each port, e.g. `/com/contiautomotive/serial/spp/local/COM1`

`com.contiautomotive.Serial.Device`:

| Method / signal | Arguments |
|---|---|
| `Reconfigure` | in `b dte`, `s name` |
| `GetPeer`, `GetAddress`, `GetName` | → `s` |
| `GetStatus` (connected), `GetLocal`, `GetDte` | → `b` |
| signals `Connected` (`s`), `Disconnected` | |

### `/com/contiautomotive/Bluetooth/BtObject`

`com.contiautomotive.Bluetooth.Manager`, the parts that matter here:

| Method | Arguments |
|---|---|
| `Discover` | in `u service`, `ay bt_device_name`, `ay bt_addr`, `u duration` |
| `Authenticate` | in `u service`, `ay bt_addr`, `u duration`, `ay passkey` |
| `SendPasskey` | in `ay bt_addr`, `ay passkey` |
| `Connect` | in `ay bt_addr`, `u service` |
| `Disconnect` | in `ay bt_addr`, `u service` |
| `ActivateService` / `DeactivateService` | in `u service` |
| `GetDeviceList` | → `a(sayayauuuuuuuu)` |
| `RemoveDevice`, `CancelDiscovery`, `EnterPairableMode`, `ExitPairableMode` | |
| `GetBluetoothStatus` → `b`; `GetConnectionStatus` → `u` (was 19) | |

Signals: `DiscoverStatus`, `ServicesDiscovered`, `AuthenticationStatus`,
`AcceptPasskeyNotification`, `ConnectionStatus`, `DeviceListChange`,
`ServiceActivationStatus`, …

Also: `/com/contiautomotive/Debug/SPPObject` (and Bt*Object):
`com.contiautomotive.Debug.GetLevel` / `SetLevel`, the log level of each
part, probably useful while trying this out.

Read-only example:

```sh
D=com.contiautomotive.Bluetooth.MgrService
dbus-send --system --print-reply --dest=$D /com/contiautomotive/Serial/Manager/BtSppObject \
  com.contiautomotive.Serial.Manager.GetDevices
dbus-send --system --print-reply --dest=$D /com/contiautomotive/serial/spp/local/COM1 \
  com.contiautomotive.Serial.Device.GetStatus
```

## The plan (as first written; see "Verified procedure" for what worked)

1. Plug in the ELM327 (powered from the OBD port), within Bluetooth range.
2. Find it: `Discover`, then watch `DiscoverStatus` / `DeviceListChange`.
3. Pair: `Authenticate`, PIN usually `1234` or `0000` (`SendPasskey` if
   asked). Cheap clones use old-style PIN pairing.
4. Connect it to `COM1`: `SelectPeers(COM1, <address>)` and/or
   `Connect(<address>, <SPP service>)`. Wait for `Connected` on `COM1`.
5. Open the pty (`GetName` of `COM1`, e.g. `/dev/pts/0`), set it raw
   (`stty raw -echo`), send `ATZ\r` and expect the `ELM327 v1.x` banner. Then
   `ATE0`, `ATSP0`, `010C` (RPM), `010D` (speed), …
6. Later: a native program that keeps the link and serves the data, e.g.
   through the "server on the NAC" (IDEAS.md, idea 6) to a Connected Apps
   page (idea 3).

## Design: two native parts

The browser (Connected Apps) is QtWebKit 5.5: no Web Serial, no Web
Bluetooth, and none of its JS plugins (Connectivity, System, Vehicle,
Testing, HMI) mention serial or SPP. But `ws:` is allowed and WebSockets
work. And the link doesn't reconnect by itself (see above). So two small
native services on the NAC, with clear jobs (agreed with the owner):

1. **`nac-serialws`: the raw passthrough.** Serial device ↔ WebSocket,
   bytes only, no Bluetooth and no OBD logic. Rarely changes.
2. **`nac-btspp`: the dongle manager.** Everything Bluetooth: list, find,
   pair, connect, keep connected, unpair; tells which pty to use.

Web apps get a dongle picker from 2 and the raw data from 1. The manager's
Tasks use 2's API too, so the Bluetooth logic exists once. Both reuse the
D-Bus wire code of `nac-dbusmon` (`nac_src/dbusmon/`), extended to make
method calls, and are built like the other NAC programs (static, started
from `start.d`, a settings file, Tasks to install/configure).

### 1. `nac-serialws` (passthrough)

Decision (owner): **plain passthrough, no OBD logic in the service.** Once
it's written well it rarely changes; web apps do whatever they like (AT
commands, OBD decoding, logging) and can change freely.

Sketch:

- **Device:** a path from the config, e.g. the `COM1` pty (ask
  `Serial.Device.GetName`, it may change after a reboot), or any tty. Set it
  raw (`cfmakeraw`); the baud rate doesn't matter on a pty.
- **WebSocket:** `ws://127.0.0.1:<port>/`; listen on localhost only by
  default (the browser runs on the NAC), other interfaces only if
  configured. Bytes in = bytes to the device, device bytes = messages out;
  binary frames, text frames accepted too (AT traffic is ASCII).
- **Clients:** one owner at a time is simplest (a second connection is
  refused, or takes over); or all clients get the device output and may
  write. Decide when writing it.
- **Device gone** (SPP disconnected): keep the WebSocket, report it (e.g. a
  close code or a small status message on a separate path such as
  `/status`), and reopen when the device is back.
- **No Bluetooth logic inside it:** pairing, connecting and reconnecting
  are `nac-btspp`'s job, so the bridge stays dumb. It only reopens the
  device when it comes back (and may ask `nac-btspp`, or D-Bus `GetName`,
  for the current pty).

### 2. `nac-btspp` (dongle manager)

Sketch (to be refined when writing it):

- **API:** localhost JSON, e.g. HTTP `http://127.0.0.1:<port>/…` or a second
  WebSocket path (QtWebKit 5.5 has both XHR and WebSocket):
  - `GET /devices`: paired devices (name, address, connected, pty);
  - `POST /discover`: search (unfiltered; ~10 s) → found devices;
  - `POST /pair {address, pin}`: `Authenticate`, answer the PIN request
    with `SendPasskey`;
  - `POST /connect {address, port: "COM1"}` / `POST /disconnect`;
  - `POST /forget {address}`: `RemoveDevice`;
  - events (WebSocket): connected / disconnected / pairing state.
- **Keep connected:** remembers the chosen dongle (settings file) and runs
  the reconnect recipe above: targeted `Discover` if the `SPP_slave`
  object is missing, `SelectPeers`, `Connect`; on a drop again, with a
  back-off.
- **Local port:** `COM1` (generic SPP). Leave `IAP` alone (CarPlay/iPod);
  `CEA` and `PSA` are probably used by PSA's own apps.
- **The HMI:** pairing shows the HMI's pairing page and then the "connect
  phone / streaming / address book?" question; the API should say so (or
  find a way to pair quietly).
- Listens on localhost only by default; it can pair and connect devices, so
  no other interface without some protection.

## Still unknown

Answered by the tests above: the SPP service number (`0x1101`), how
`SelectPeers` and `Connect` work together (full object paths, then
`Connect`), old-style PIN pairing (`SendPasskey` after the request), what
the HMI shows while pairing, and reconnection (none by itself; the recipe
works after a drop and after a reboot).

1. **The HMI:** a limit on paired devices, and whether the phone's
   auto-reconnect ever gets in the way of the dongle ("Pause ongoing
   reconnection").
2. **`RemoveDevice`'s arguments.**
3. Whether the stack's own reconnection (`WriteReconnectionSequencer`,
   `AutoReconnect`, `ReadReconnectionSequencer`) can be told to include the
   SPP dongle, which would make the manager's loop simpler.
4. Who else may open the ptys (the `IAP` one is used for CarPlay/iPod;
   leave it alone).

Not related: `/Data/mnt-wt/btsvc_test_client` is a data directory
(persistence `.itz` files), not a test program.
