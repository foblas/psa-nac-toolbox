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
(`nac/tools/dbusmon/`, a static D-Bus signal monitor; the NAC has no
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
`$B.RemoveDevice array:byte:<addr>`.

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
| `RemoveDevice` | in `ay bt_addr` |
| `CancelDiscovery`, `EnterPairableMode`, `ExitPairableMode` | |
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

## Telecoding through an ELM327

The web app currently uses the ESP32 firmware's WebSocket for Telecoding.
Add a WebSocket server on the NAC that bridges the web app to an ELM327
connected over the NAC's Bluetooth SPP link. The ESP32 WebSocket remains
available as a separate transport. The NAC service provides discovery,
pairing, connection status and access to the connected adapter.

### Web app flow for a later task

1. In Telecoding, choose **ESP32** or **ELM327** as the interface. ESP32 uses
   the existing WebSocket. ELM327 uses the NAC service.
2. For ELM327, show previously paired adapters and offer a scan for nearby
   devices. The bench adapter appeared in an unfiltered scan, so the scan
   must also show devices that don't advertise SPP.
3. On first selection, start pairing and show a Bluetooth PIN input when the
   NAC reports a PIN request. Submit the PIN to the NAC, then connect the
   adapter and show whether it is ready for Telecoding.
4. On later visits, let the user select the adapter from the paired list
   and connect using the existing pairing. The NAC rediscovers the SPP
   endpoint when needed after reboot.

The read-only diagnostic contract below keeps ELM327 command handling and
ISO-TP on the NAC. The web app's transport selector and pairing UI are
future work.

### Reference implementation in PyPSADiag

Use the working adapter in `C:\GIT\Python\PyPSADiag\BluetoothAdapter.py` as a
reference for the ELM327 protocol. It shows how to identify and initialize the
adapter, read fragmented replies through the `>` prompt with bounded
timeouts, serialize I/O and keep-alives, and handle differences between
clones with native and raw ISO-TP modes. The desktop code opens an existing
virtual serial port. On the NAC, use the D-Bus discovery, pairing and
connection procedure above to obtain the tty.

### PyPSADiag as the bench telecoding client

Add an **ELM327-NAC** option to PyPSADiag's connection selector. The
adapter connects to the NAC, selects the saved ELM327 and exchanges
diagnostic requests through the NAC WebSocket. PyPSADiag owns ECU
profiles, zone editing and read-back verification. The NAC handles
Bluetooth SPP and the timing of ISO-TP frames. F12 serves adapter setup
and transport checks.

Start with manual KWP HAB reads and writes on the bench EMF-C. Extend
the NAC endpoint to accept the individual zone write and return the ECU
reply, reusing the frame handling proven by the `B1` and `B6` tests.
PyPSADiag should use its normal read and write workflow with this adapter.

**Built (2026-11-25) as the bridge's protocol on the NAC, no new adapter.**
PyPSADiag's existing **Websocket** mode talks to the NAC directly: the NAC
speaks the bridge's diagnostic text protocol (arduino-psa-diag, the ESP32's
`/ws`) over the ELM327. PyPSADiag's only change: its address field accepts
`IP:port` (`PyPSADiagGUI.py`).

1. Pair the ELM327 with the NAC once (F12), or give its address in the
   setting below: the service pairs it itself (PIN `1234` or `pin=` in
   `elm327.conf`) and remembers it. Keep the adapter free: a PC or phone
   holding its link blocks the NAC.
2. **The setting (stays on across reboots):** Tasks > Custom > **ELM327
   websocket for PyPSADiag**, on, port `18302` (needs the app service). It
   writes `websocket=18302` to `/Data/mnt-wt/custom/etc/elm327.conf` and
   restarts the app service; `start.d/60-appserver.sh` then opens that port
   in the NAC's firewall (`iptables -I INPUT 1 … --dport`, `-I OUTPUT 1 …
   --sport`; the NAC otherwise drops both directions) and runs the service
   with `-E auto -D 18302`, at every boot until it's switched off with the
   same task (which closes the port again). Without the line the app service
   doesn't touch Bluetooth.
   **Or for one session:** `python tools/elm327_pypsadiag.py [--host …]
   [--port 18302] [--adapter MAC]` runs a temporary copy over SSH; Ctrl+C
   stops it and closes the port.
3. In PyPSADiag choose **Websocket**, enter `<NAC address>:18302` (e.g.
   `192.168.100.29:18302`), connect, and use the normal read and write
   workflow.

The `-D` listener serves only `/ws`, to any origin, on all addresses: an
unauthenticated diagnostic socket like the bridge's own, so run it only for a
session. `/elm327` (F12) and `/ws` share one adapter lock.

**The link keeps itself ready (`appserver/elm327_link.c`).** A keeper thread
connects the adapter as soon as the service starts and keeps it connected
while no client uses it, checking it with `ATI` every 30 s, so a PyPSADiag
session attaches at once (0.1 s on the bench, against 5–7 s for a cold
connect, more than PyPSADiag's 5 s). When the link isn't ready, it works
through every problem seen on the bench by itself, logging each step once:

| Problem | What the link does |
|---|---|
| Bluetooth off (after a NAC boot) | switches it on (the manager's `Enable`) |
| which adapter | `-E` address, else the remembered one, else the only paired SPP device, else the only paired device named like an OBD adapter (after a boot the paired list doesn't mark it SPP yet) |
| not paired | pairs and answers the PIN request itself |
| SPP endpoint missing (first minutes after a boot) | targeted discovery, retried |
| connect unanswered twice (`btsvc` stuck) | switches Bluetooth off and on once, instead of a reboot |
| connect refused | retries; after three, forgets and pairs again |
| link up but the ELM327 silent (a PC replaced the pairing the adapter keeps) | reconnects, then forgets and pairs again |

The adapter that worked is remembered in `/Data/mnt-wt/custom/etc/elm327.conf`
(`address=`; `pin=` sets the PIN, default `1234`). Bench checks
(2026-11-25), each with the service running and no help: the adapter found
without `--adapter` and remembered; Bluetooth switched off → noticed at the
next check, switched on, ready 10 s later; the pairing removed → paired again
with the PIN, endpoint rediscovered, two unanswered and two refused connects,
ready about 105 s after the removal; the link dropped → reconnected, the next
session in 0.13 s. A NAC reboot with the websocket setting on (2026-11-29):
the firewall rules and the listener were back at 40 s, the service switched
Bluetooth on at once, the first connect went unanswered, the second made the
adapter ready at 74 s, and a session from the PC attached in 0.12 s. Not
reproduced yet: `btsvc` stuck and the silent adapter (both need a PC to take
the adapter).

The protocol (`appserver/elm327_psa.c`):

- `>TX:RX` → `OK`; `KK`/`KU` start Tester Present (`3E` / `3E00`) every 2 s
  while the client is quiet, `S` stops it; none between a seed request and
  its key, as on the bridge. `V` → `1.9`; `T`, `W`, `U`, `N`, `X`, `R`
  accepted; `L`, `#` and `+` (LIN, raw frames, splitting) are refused.
- `:PIN:SV:SS` opens session `SS`, asks seed `SV` and answers it with the PSA
  key (`elm327_psa_key`, checked against PyPSADiag's `SeedKeyAlgorithm` and
  its real seed/key pairs). Every ECU reply is streamed, as on the bridge.
- Any other hex is one request. Up to 7 bytes it goes through the adapter's
  own ISO-TP; longer requests (zone writes) are sent as raw ISO-TP frames
  following the ECU's flow control (block size, gap), as the `B6` test did,
  and the adapter's formatting is restored after. Each ECU message comes
  back as `XXXX\r\n`, including a `7Fxx78` before the final reply when both
  arrive within the adapter's timeout. Errors are the bridge's bytes
  `7F 00 00`.

**Bench test (2026-11-25), PyPSADiag's sequence with its WebSocket library:**
connect 2–6 s (Bluetooth link and `ATZ`), `V` → `1.9`, `>765:665` → `OK`,
`KK` → `OK`, `10C0` → `50C0`, `2180` → the 24-byte part number reply,
`21B1` → `61B100`, `21B6` → 18 bytes, `21C0` → `61C001`; after 5 s idle
`2180` still answered (Tester Present held the session); `2783` →
`7F2711` (the EMF-C has no seed in this session), `S` → `OK`, `1081` →
`5081`. Writes through this path weren't sent yet.

### NAC adapter management and bench client

Enable Bluetooth on the NAC. Connect over SSH on the NAC UART Manager
Dashboard, then open **ELM327 (F12)** and choose **Open session**. The manager
starts a temporary service on the NAC and forwards it over SSH. Use **Paired** or
**Scan**, select the adapter, and choose **Connect**. **Pair by address**
accepts a known Bluetooth address. Enter the PIN in the masked field if
requested. Send diagnostic commands from the top input with Enter or
**Send**. The transcript shows timestamped commands, replies, and connection
status. Use Up and Down to recall commands. **Disconnect adapter** releases
the Bluetooth link, and **Close** ends the temporary diagnostic session.

To read a KWP HAB profile, connect the adapter, paste the PyPSADiag JSON
path into the profile field and choose **Read profile**. The manager
selects the ECU, opens a diagnostic session, sends Tester Present while
reading each zone in the JSON, and closes the ECU session. The transcript
shows each reply and the number of zones that returned data. **Cancel
read** finishes the current request and closes the ECU session.

**Test EMF-C B1** runs a reversible write on the bench display after
confirmation. F12 records the original one-byte zone value. The NAC
checks the EMF-C part number and the saved value, toggles the temperature
unit bit, reads it back, then restores the original value and verifies it.
Keep the display and adapter powered until the result appears. The
transcript preserves the original value if the connection drops.

The bench implementation reuses the WebSocket server in `nac-appserver`.
Start a temporary copy on the NAC with `-E auto` and a separate port and
PID file, for example `-P 18301 -p /tmp/elm327.pid`. Use `-n -i 0 -s ''` for
a bench instance that skips downloads and leaves the VUC stream to the
normal app service. The endpoint is `/elm327` on loopback. Forward the port
over SSH and run `python tools/elm327_bench.py manage` from the manager
directory on the PC.

F12 uses `-E bench` to enable the EMF-C write tests for part `9800853380`.
`test-emfc-b1 XX` takes the saved zone byte and tests the temperature-unit
bit. The NAC handles the write and restoration together and waits for
them to finish on normal shutdown.

For the multi-frame bench check, read `B6` from the connected EMF-C and
send `test-emfc-b6` followed by a space and its 32 hexadecimal data
digits. The NAC reads the zone again before sending the write and
requires a positive `7BB6` reply and identical read-back. It sends the
request as three raw ISO-TP frames, using the ECU's block size and
separation time. It restores the ELM327's normal read formatting after
the transfer. A missing flow-control grant or write acknowledgment is
reported in the transcript.

In the client, use `list` for saved pairings or `scan` to find nearby
devices, then `connect ADDRESS` to select one. Older dongles may appear
without an advertised SPP service. Select a new device in the same
session that found it. `pair ADDRESS` tries a known address directly when
the scan omits it. The client prompts for a PIN when the NAC requests one
and asks for the adapter identity and voltage once it connects.
`status` and `disconnect` are available during the session. Start with
`-E <Bluetooth MAC>` to use the original `python tools/elm327_bench.py`
probe against a fixed adapter.

The WebSocket takes one text command at a time. `list`, `scan`, `status`,
`connect <MAC>`, `pair <MAC>`, `pin <digits>` and `disconnect` return JSON results, with
optional `type: "event"` messages before the `type: "result"` message.
`connect <MAC>` returns `pin-required` for a device awaiting pairing, or
`ready` and the ELM327 banner once the adapter initializes. Pairing applies
to the selected device and its PIN request. Connection retries wait for a
terminal D-Bus status for that device and service. A `connecting` result
means the manager's attempt is still pending and another `connect <MAC>`
checks it. `ATI`, `ATRV` and the original fixed-adapter `connect` retain
their text replies. One WebSocket owns the adapter at a time.

On the bench, an existing pairing returned `ELM327 v1.5` and `11.7V`
before and after a D-Bus disconnect. One connection took 20 seconds and
needed the service's retry. A native pseudo-terminal test also checks a
fragmented reply and a missing-prompt timeout.

After a clean reboot using the manager's Reboot the NAC task (`/sbin/reboot`
via the Node State Manager), `OBDII` stayed paired and its SPP endpoint was
absent. An early connection attempt recreated the endpoint but timed out
before `COM1` connected. On a fresh boot with the rebuilt service, the check
started about three minutes after boot. Targeted discovery recreated the
SPP endpoint, and WebSocket `connect` returned the adapter banner after
45 seconds. `ATI` and `ATRV` returned the same values after a further
D-Bus disconnect and reconnect.

Adapter management was exercised on the bench with a first-time PIN
exchange. The unfiltered scan saw `OBDII` while paired. After its saved
pairing was removed, several scans omitted it, so `pair ADDRESS` was used
to restore the pairing. The WebSocket delivered the PIN request and then
returned `ELM327 v1.5` and `12.0V`. A fresh WebSocket selected the saved
adapter and returned the same values without asking for the PIN. A
simulated Bluetooth manager also exercised scan-to-pair selection and
verified that a retry waited for the previous attempt to finish.

### Read-only diagnostic transport

After connecting an adapter, select the ECU with `>TX:RX`. Read a UDS data
identifier with `22DID` or a KWP zone with `21XX`. Each command returns
one text reply. In the bench client's `manage` mode these are
`ecu TX RX`, `read DID` and `zone XX`. Use the transmit and receive IDs
from the ECU's profile. This path supports physical 11-bit addressing on
500 kbit/s CAN and uses the adapter's native ISO-TP flow control.

- ECU selection returns `OK` after the adapter accepts the CAN setup.
- A successful read returns uppercase hex with the `62` prefix and echoed
  DID for UDS, or `61` and echoed zone for KWP. The parser checks the
  declared size and numbered blocks of multi-frame replies.
- ECU negative responses such as `7F2231` and `7F2131` are returned as hex.
  A lone response-pending message is also returned as hex. An adapter-level
  timeout requires reconnecting and selecting the ECU again.
- A KWP HAB read can use `10C0` to open the session and `1081` to close it,
  with expected replies `50C0` and `5081`. The EMF-C acknowledges KWP
  Tester Present `3E` with `7E`. It rejects `3E01`, `3E02` and `3E80`
  with `7F3E12`.

For the EMF-C display with profile `EMF_C_SC_T8_9800853380_00`, use
`>765:665`, `10C0`, `2180`, `1081` in F12. The zone `80` reply should
begin with `61809800853380` and span several CAN frames. A standard ELM327
on this bench needs PSA CAN DIAG pins 3 (CAN H) and 8 (CAN L) routed to
ELM pins 6 and 14, respectively. Keep a separate routing for the VCI.

The WebSocket test with a simulated ELM327 matched the PyPSADiag CSV for
zone `80` (24 response bytes across four CAN frames) and zone `C0` (three
response bytes in one frame).

**Read on the bench NAC (2026-11-25), through the WebSocket:** `connect`
→ `ELM327 v1.5`, `ATRV` → `12.1V`, `>765:665` → `OK`, `10C0` → `50C0`,
`2180` → `61809800853380007B9800853380015200000C4044628499` (the same 24
bytes as the CSV), `21C0` → `61C001`, `1081` → `5081`. `2180` without
`10C0` first is answered `7F2122` (conditions not correct).

**Full EMF-C profile read on the bench (2026-11-25).** The F12 workflow
opened the session, received `7E` for Tester Present, processed all 11
zones in the profile, and received `5081` on close. Eight zone payloads
matched the PyPSADiag CSV byte for byte. The other three zones (`C4`,
`B5`, and `B8`) returned `7F2112`, matching the CSV's unsupported
sub-function results.

**Reversible EMF-C write on the bench (2026-11-25).** The existing
temperature-unit zone `B1` read as `00`. The bench command verified
`00 → 02 → 00` through read-back. A fresh diagnostic session independently
returned `61B100`. The ECU acknowledged session close, and the Bluetooth
adapter disconnected cleanly.

**Multi-frame EMF-C write on the bench (2026-11-25).** The NAC wrote
`B6` back with its original 16 bytes across one first frame and two
consecutive frames. The display returned `7BB6`. The original bytes
matched both the immediate read-back and a read in a fresh session.
This ELM327 v1.5 clone accepted eight-byte raw frames and rejected the
response-count suffix with `?`. The bridge used a short adapter response
window between frames and a longer window for the final acknowledgment.

### When the adapter connects but doesn't answer

The first live attempt stopped with COM1 connected and zero bytes from
`ATI` and `ATZ`. Three separate causes turned up on the bench, none in the
ELM327 code:

1. **A pairing replaced by another host.** These adapters keep one pairing.
   After `OBDII` was paired with Windows again (its COM port moved from COM9
   to COM22), the NAC's old pairing still brought COM1 up, but nothing
   reached the adapter: zero bytes back, and its LEDs didn't react to
   `ATZ`. Removing the device on the NAC (`RemoveDevice`), pairing again
   with the PIN and connecting fixed it. Pairing the adapter with a PC
   breaks the NAC's pairing the same way, and the other way round.
2. **Bluetooth off.** On the bench the NAC came up with Bluetooth off after
   each reboot. Every manager call is then rejected with
   `BTCM_… rejected, chip is in sleep mode!`, and `GetBluetoothStatus` is
   false. The manager's `Enable` (no arguments) turns it on, like the NAC's
   Bluetooth setting. The service checks this first and answers "Bluetooth
   is off on the NAC" to `connect`, `pair` and `scan`.
3. **A connect stuck in the Bluetooth service.** After a `Connect` failed
   because the adapter was busy (connected to Windows), `btsvc` ignored
   every later `Connect` without a `ConnectionStatus` signal, while scans
   still worked. `Disconnect` and `CancelDiscovery` didn't clear it; a
   reboot did. So release the adapter on the PC before connecting from the
   NAC. After a reboot the first `Connect` timed out again and the second
   connected in 1 s.

The Bluetooth manager's signals go only to the process that asked:
`nac-dbusmon` saw none of them, even during a scan.

Reply formatting follows the [Elm Electronics data sheet](https://www.elmelectronics.com/wp-content/uploads/2016/07/ELM327L_Data_Sheet.pdf).

On the powered `OBDII` bench adapter, selecting `7E0:7E8` returned `OK`.
With no ECU attached, `22F190` returned `ERR ELM327 CAN ERROR`; `ATI` still
answered on the same Bluetooth link. ECU responses still need a test on a
car (the EMF-C read above was on the bench).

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
D-Bus wire code of `nac-dbusmon` (`nac/tools/dbusmon/`), extended to make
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
2. How different ELM327 clones behave when rediscovering an unpaired dongle.
3. Whether the stack's own reconnection (`WriteReconnectionSequencer`,
   `AutoReconnect`, `ReadReconnectionSequencer`) can be told to include the
   SPP dongle, which would make the manager's loop simpler.
4. Who else may open the ptys (the `IAP` one is used for CarPlay/iPod;
   leave it alone).

Not related: `/Data/mnt-wt/btsvc_test_client` is a data directory
(persistence `.itz` files), not a test program.
