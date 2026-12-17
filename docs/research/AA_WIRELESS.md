# Wireless Android Auto on the NAC (research, branch aa-wireless)

The NAC (firmware 42.01.72.32) does Android Auto over USB only. These notes
collect what it would take to add wireless, piece by piece, and what is known
about each. Nothing here is built yet.

## How wireless Android Auto works

1. The head unit advertises an RFCOMM service over Bluetooth, UUID
   `4de17a00-52cb-11e6-bdf4-0800200c9a66`, to an already paired phone.
2. On that RFCOMM channel the head unit sends `WifiStartRequest` (its IP
   address and TCP port, usually 5288); the phone asks with
   `WifiInfoRequest`, the head unit answers `WifiInfoResponse` (SSID, key,
   BSSID, security mode, access point type).
3. The phone joins the head unit's Wi-Fi access point (5 GHz in most
   regions) and opens TCP to that address and port.
4. The Android Auto session runs over TCP: the same message stream as over
   USB, so the protocol stack itself doesn't change.

## What the NAC has (2026-12-01)

### Android Auto stack: USB only

Cinemo's `libNmeAndroidAuto.so` v1.5 has one transport,
`NmeAndroidAutoUSBTransport` (`ThreadSetupUSBTransport`, `ThreadProcUSB`), no
TCP transport, and no Wi-Fi settings among its ~90 metapool entries (only
`TRANSPORT_USB_READ_SIZE`; the Bluetooth ones are for pairing). Google's
receiver library inside it contains `WifiProjectionEndpoint` and the
`WifiCredentialsRequest`/`Response` messages, but nothing in Cinemo sets them
up. The HMI and service know a `CE_DEV_CONN_TYPE_WLAN` connection type (an
enum shared with CarPlay); the service always uses `CE_DEV_CONN_TYPE_USB(1)`.
It's closed source: no recompiling.

**Plan:** redirect, don't rebuild. Hook the USB transport's open, read and
write (as `libnac-aanav.so` hooks the callbacks) onto a TCP socket. Seen in
the DLT log: `NmeAndroidAutoUSBTransport ... ->read()`,
`->Delete(/dev/bus/usb/001/002)`. To map next: the transport's vtable and the
calls it makes (libusb? its own ioctl?).

### Starting the session without a USB device

A USB attach (`USBM`) starts everything today; the HMI then calls the
service's connect with `usb:///dev/bus/usb/001/<n>`
(`CAAPCEDeviceConnectionManager::sltConnect`, `CDevice::onConnect`,
`SetURL`, then `CE_DEV_CONN_CONNECTING` ... `CONNECTED`). Something must
make that happen when the phone arrives over Wi-Fi: unknown how yet (fake
the device-detected path, or call the service's D-Bus connect directly).

### Wi-Fi access point: probably fine

- The chip is a CSR UniFi (`unifi_sdio.ko`), 802.11a/b/g/n, two
  interfaces: `unifi0` (client; on the bench, 2.4 GHz to the home network,
  which SSH uses) and `unifi1`.
- `unifi1` lists 5 GHz channels 36, 40, 44, 48.
- `wifimgr` already runs a hotspot ("tethering") with the standard
  `hostapd` v2.0 on `unifi1`; `dnsmasq` is there too. Its config is
  `/Data/mnt-wt/public/efs/wifi/shim-hostapd.conf` (`hw_mode=g`, `channel=0`,
  WPA2 CCMP, SSID `System_Name...`).
- **Risk:** one radio. A 5 GHz access point while `unifi0` is a 2.4 GHz
  client may not work at the same time; on the bench that would cut SSH
  (the UART on COM21 stays). In the car the client connection isn't needed.

### Bluetooth: the open question

- No BlueZ. The stack is CSR Synergy (`btsvc_main_9300`), on the chip over
  a UART, with a D-Bus API: `com.contiautomotive.Bluetooth.MgrService`,
  `/com/contiautomotive/Bluetooth/BtObject` (`com.contiautomotive.Bluetooth.Manager`:
  `ActivateService(u)`, `Connect(ay, u)` ... services by number only, no
  "register this UUID").
- **Serial ports (SPP):** `/com/contiautomotive/Serial/Manager/BtSppObject`
  (`com.contiautomotive.Serial.Manager`: `GetDevices`, `SelectPeers(local,
  remote)`, **`GetPortPty(port) -> pty`**; `com.contiautomotive.Serial.Device`:
  `Reconfigure(dte, name)`, `GetStatus`, `GetDte`, signals `Connected`,
  `Disconnected`). Objects: `/com/contiautomotive/serial/spp/local/{CEA,COM1,IAP,PSA}`
  and, for the paired phone, `/com/contiautomotive/serial/spp/<address>/SPP_slave`.
  So the stack does serial ports with their data on a pseudo-terminal.
- Config `/Data/mnt-rd/bluetooth/node/btsvc.conf`: `BTSVC_SPP_SUPPORT TRUE`,
  `BTSVC_SPP_PORT 1` ("number of ports supported by BTSVC locally"),
  `BTSVC_SPP_PROFILE_UUID TRUE`. No UUIDs in it.
- 128-bit UUIDs compiled into `btsvc_main_9300` (file offset ~0x25791c):
  `2dbc0db6-023e-43b8-add3-df8e82aa5795`, `00000000-deca-fade-deca-deafdecacafe`
  (Apple iAP2), `f7cc5d80-61eb-11e1-b86c-0800200c9a66`. In the stack's own
  HCI capture (`/Data/mnt-rd/bluetooth/node/sched_003.pcap`) iAP2 and
  `f7cc5d80` appear 330 times together with `9c551414-03eb-11e7-93ae-92361f002671`:
  that looks like the NAC **searching the phone** for those services (the NAC
  as client).
- Wireless Android Auto needs the NAC as the **server** of
  `4de17a00-...`. Whether this stack can host a custom-UUID RFCOMM server
  (the `local` ports, `Reconfigure(dte, ...)` suggest DTE/DCE roles), or
  whether one of the compiled-in UUIDs could be patched to Android Auto's
  and served, is the question that decides the project.

### Bluetooth: what the serial ports are (2026-12-01)

`BLUETOOTH_SPP.md` already maps this API (from the ELM327 work). New:

- The four `local` ports are the **application ends**: each is a pty that
  `libbt-spp.so`'s `PortWatch` bridges to an RFCOMM link. All four are DTE
  (`GetDte` true). A remote link appears as its own object
  (`/com/contiautomotive/serial/spp/<address>/SPP_slave`) and `SelectPeers`
  joins it to a local port. On the bench `COM1` is in use: `nac-appserver`'s
  ELM327 link (`A85806A51D00` = the "OBDII" dongle).
- `libbt-spp.so` can also **serve** a port: `spell_spp_activate`
  ("activating SPP queue ID %d ... for port/service '%s'"), CSR's
  `CsrBtSppActivateReq` with an SDP record built by `spell_fillSRVREC`, and
  a "MIP Service" branch that passes its own record. Which ports are
  activated as servers, and from what table, isn't known yet (the boot log
  that says so had dropped out of DLT's buffer).
- **`CEA`'s UUID is coding:** `btsvc_read_config_data` reads
  `pclKeyReadData(0, "ERG_OIP_BT_SPP_CEA_UID", 16 bytes)` (logged as "BRAND
  INFO: Brand UID is ..."). On the bench it's
  `9c551414-03eb-11e7-93ae-92361f002671`. The stack's message log
  (`/Data/mnt-rd/bluetooth/node/sched_003.pcap`: CSR scheduler messages, not
  HCI) has the Connection Manager searching a remote device 330 times for
  that UUID, Apple's iAP2 (`00000000-deca-fade-deca-deafdecacafe`) and
  `f7cc5d80-61eb-11e1-b86c-0800200c9a66` (`csr_bt_cm_lib.c`, a
  UUID128 search list): the NAC as **client** of services on the phone
  ("smartapp" UUIDs, `game_smartapp_uuids`).
- So the cheapest experiment: **if in wireless Android Auto the phone offers
  `4de17a00-...` and the car connects to it**, setting
  `ERG_OIP_BT_SPP_CEA_UID` to Android Auto's UUID would make the NAC connect
  to it on its own, with the data on `CEA`'s pty, without touching any
  binary. The direction is the open point: public write-ups disagree on
  which side serves the RFCOMM channel (to check against a known working
  implementation before writing the key). Writing the key is a coding
  change: back up `9c551414-...` first, and only with the owner's OK.

### Bluetooth: the direction, and a server to borrow (2026-12-01)

**The car is the RFCOMM server.** The open-source WirelessAndroidAutoDongle
(`aa_wireless_dongle/package/aawg/src/bluetoothHandler.cpp`) registers
`4de17a00-...` as a BlueZ profile with `Role` "server" on RFCOMM channel 8;
the phone connects to it. The dongle only keeps an ordinary connection to the
phone (HSP towards the phone's audio gateway, retried every 20 s). On the
channel (`bluetoothProfiles.cpp`): the car sends `WifiStartRequest` (1: IP,
port) at once, reads `WifiInfoRequest` (2), answers `WifiInfoResponse` (3:
SSID, key, BSSID, security mode, access point type), then reads two more
messages (probably `WifiStartResponse` 7 and `WifiConnectStatus` 6). Each
message: 2 bytes length (payload only) and 2 bytes ID, big-endian, then the
protobuf payload. So the `CEA` coding key (a client search) points the wrong
way.

**The NAC's ports are servers.** `libbt-spp.so`'s `spell_activate_all_ports`
activates all four ports at start-up (`BTSPP_activate_port`, then a pty
each); `BTSPP_InitInstances` gives `COM1` the SPP class `0x1101` and the
others `0x1501`-`0x1503`. One special case (`FUN_0001a82c`): a port named
**`MIP`** gets a fixed 55-byte SDP record from the library's constants
(file offset `0x19ef8`):

```
09 0001 35 11 1c 3d92d640-ad7f-11e0-b780-0002a5d5c51b   service class (UUID128)
09 0004 35 0c 35 03 19 0100  35 05 19 0003 08 00          L2CAP, RFCOMM channel (filled in)
09 0100 25 03 "MIP"                                       service name
09 0005 35 03 19 1002                                     public browse group
```

No port is called `MIP` (the names are `COM1` 0x1d384, `CEA` 0x1d3a0,
`IAP` 0x1d3a4, `PSA` 0x1d3a8), so it's unused. **Patch idea:** in a copy of
`libbt-spp.so.1.0`, rename `PSA` to `MIP` and put Android Auto's UUID
(`4de17a0052cb11e6bdf40800200c9a66`) in the record: 18 bytes (15 of the
UUID, 3 of the name). The stack
should then serve Android Auto's service, with the phone's connection on
that port's pty. To try it: bind-mount the copy over
`/usr/lib/libbt-spp.so.1.0` and restart `btsvc` (a reboot without the mount
undoes it).

**Firmware 44.07.05.22** has a different `libbt-spp.so.1.0` (127140 bytes,
sha256 `8003855095e3a8af...`) with the same SDP record and port-name table,
0x20 later: UUID at 0x19f1e, `PSA` at 0x1d3c8. `patch-spp` knows both, and 44.06.44.22's
(see [FIRMWARE_FILES.md](FIRMWARE_FILES.md#wireless-android-auto)).

44.07 also needs a second change the 42.01 library doesn't. Its
`CSR_BT_SPP_CONNECT_IND` handler rejects any port that isn't in
`spell_selected_ports` (`SPP .. is not associated with PCB or SCB,
rejecting`), and `MIP` never is, so the phone opens the channel and the
stack drops it — the hotspot never starts. At file offset `0xe440` the
handler branches to the accept path only when that flag is set (`bne`,
`e3 04 00 1a`); `patch-spp` forces the branch (`b`, `e3 04 00 ea`) so `MIP`
is accepted too. The stock ports (COM1/CEA/IAP) are in the list, so they
take the branch either way and are unaffected. Patched 44.07 copy is sha256
`f6a3e739b539f749...`.

### Bluetooth: tried on the bench, the phone connects (2026-12-01)

1. The patched copy (sha256 `405630aee9d47b8c...`; the original is
   `0a18694f26a4e3e4...`, the same on the NAC as in the extract) went to
   `/Data/mnt-wt/custom/aa-wireless/libbt-spp.so.1.0`, bind-mounted over
   `/usr/lib/libbt-spp.so.1.0`, then `systemctl restart bluetooth.service`
   (the unit's `ExecStopPost` would power the chip off, but it reads
   `BT_RESET_PIN` and the NAC's `/var/tmp/csr_chip_reset.conf` only sets
   `CSR_9300_RESET_PIN`, so nothing is switched; the service came back in a
   few seconds, the phone reconnected by itself). A reboot without the mount
   undoes it.
2. The stack's log (DLT, captured over a second restart): `BTSPP_InitInstances:
   port 3:MIP is enabled`, `spell_spp_activate: MIP Service is being activated
   (index 3), pass the mipService record (size 55)`, `CSR_BT_SPP_ACTIVATE_CFM:
   service 'MIP' on SPP queue ID 27 is active (index 3)`, pty `/dev/pts/3`.
   `COM1`, `CEA`, `IAP` came up as before. The D-Bus port is
   `/com/contiautomotive/serial/spp/local/MIP`.
3. The phone (OnePlus Nord2 5G) didn't use it at first: it reconnected its
   usual profiles (HFP `0x111F`, A2DP `0x110A`, PAN) and never opened `MIP`.
   Its Android Auto has no "Wireless Android Auto" switch (removed in
   Android Auto 8.7; wireless is on by default).
4. **After removing the NAC on the phone and pairing again**, the phone
   showed "Connecting to Android Auto" and opened `MIP` twice (16:49:56 and
   16:50:25, about 11 s each), sending nothing: it waits for the car's
   `WifiStartRequest`, which nothing on the NAC sends yet. So Android caches
   a device's services from the pairing, and the phone does look for
   Android Auto's UUID and connect to it. **The Bluetooth side works.**

### Wi-Fi access point: tried on the bench (2026-12-01)

Scripts in `/tmp/aa-ap/` on the NAC, each putting everything back itself
(the bench's SSH runs over `unifi0`, the 2.4 GHz client).

1. **`hostapd` alone doesn't do it.** `hostapd -n` (the CSR shim) with a
   private config on `unifi1` ran 150 s, `unifi1` stayed "Managed", no
   network; `hostapd_cli` answers only `ping` ("SHIM AP UNKNOWN COMMAND"
   otherwise). The chip's access point mode is switched by `wifimgr`.
2. **The NAC's own hotspot works next to the client.**
   `com.contiautomotive.WIFI.MgrService`, `/com/contiautomotive/WIFI/WIFIObject`,
   `com.contiautomotive.WIFIManager`: `ApEnable` / `ApDisable`,
   `GetApStatus` (31 off, 30 on), `ApReadConfig` / `ApWriteConfig`
   (`(uusuus)`: on the bench `0, 2, <password>, 0, 0, "System_NameHb425"`),
   `ApListSta`, `ApSetTetherMode`. With `ApEnable`, `unifi1` went to
   "Master" on 2.462 GHz (channel 11, `channel=0` = automatic), address
   172.31.254.1/24, `wifimgr` started `hostapd -n -B
   /Data/mnt-wt/wifi/node/shim-hostapd.conf` (a symlink to
   `/Data/mnt-wt/public/efs/wifi/shim-hostapd.conf`) and `dnsmasq` with DHCP
   172.31.254.2-30. **`unifi0` stayed on channel 7 and kept working:**
   client and access point run at once on different channels. After
   `ApDisable` `wifimgr` leaves `hostapd` and the address (cleared on the
   next enable).
3. **5 GHz is refused.** The same `ApEnable` with a copy of the config
   bind-mounted over the efs file (`hw_mode=a`, `channel=36`; once with
   `[HT40+]`, once 20 MHz with `country_code=HU`, `ieee80211d=1`): `unifi1`
   tuned to 5.18 GHz but stayed "Managed", the phone didn't list the
   network, and `wifimgr` logged `CsrWifiNme .APMGR |NME startApCfm s=4`
   (logged only on failure: the 2.4 GHz start has no such line). Not known
   yet whether the reason is the 2.4 GHz client running at the same time
   (different bands at once) or 5 GHz access points being disabled in the
   chip's configuration.

### The handshake on 2.4 GHz: the phone joins and connects (2026-12-01)

`nac-aawifi` (`aawifi/aawifi.c`, a research tool, not installed): `rfcomm
TTY IP PORT SSID KEYFILE BSSID [SECONDS]` plays the car's side on the `MIP`
port's pty (sends `WifiStartRequest`, answers `WifiInfoRequest` with
`WifiInfoResponse`: WPA2 personal (8), dynamic access point (1); logs every
message, never the key); `listen PORT [SECONDS]` accepts TCP and logs the
first bytes. Protobuf (from WirelessAndroidAutoDongle's `proto/`):
`WifiStartRequest { string ip_address = 1; int32 port = 2; }`,
`WifiInfoResponse { string ssid = 1; string key = 2; string bssid = 3;
SecurityMode security_mode = 4; AccessPointType access_point_type = 5; }`
(SecurityMode: 0 unknown, 1 open, 2/3 WEP, 4 WPA, 8 WPA2 personal, 12
WPA/WPA2, 20/24/28 enterprise; AccessPointType: 0 static, 1 dynamic).
Checked first against a fake phone on a pty.

The bench run (`/tmp/aa-ap/handshake.sh 600`: the NAC's own hotspot with a
bind-mounted test config, SSID `NAC-AA-test`, a generated key, 2.4 GHz
channel 11; temporary firewall rules for TCP 5288 and DHCP on `unifi1`;
everything undone at the end):

```
17:14:05 MIP connected
17:14:05.942 -> WifiStartRequest (1): [1]="172.31.254.1" [2]=5288
17:14:06.694 <- WifiInfoRequest (2), 0 bytes
17:14:06.694 -> WifiInfoResponse (3): "NAC-AA-test" <key> "ae:c3:58:49:c8:ac" 8 1
17:14:06.714 <- WifiStartResponse (7): [3]=0
17:14:15.053 listen: connection from 172.31.254.6:46822   (0 bytes in 10 s)
17:14:30 DHCP lease: f6:5a:d6:be:92:54 172.31.254.6 OnePlus-Nord2-5G
17:14:31 MIP connected, the same exchange, then
17:14:33.296 <- WifiConnectStatus (6): [1]=0
17:14:33.503 listen: connection from 172.31.254.6:46846
```

So **the phone takes a 2.4 GHz network**, joins it, gets an address from
`wifimgr`'s `dnsmasq`, and opens TCP to the address and port from
`WifiStartRequest`. It then sends nothing: in Android Auto the head unit
speaks first (its version request), which is Cinemo's part once its
transport is on this socket. **The Wi-Fi and Bluetooth sides are done as
far as the phone is concerned;** what's left is getting the Android Auto
stream between this socket and Cinemo, and starting the session.

### Cinemo over TCP: Android Auto on the screen without a cable (2026-12-01)

**Where Cinemo touches USB.** `libNmeAndroidAuto.so`'s transport
(`NmeAndroidAutoUSBTransport`, set-up in `FUN_001290f4`) uses two functions
it imports from `libNmeBaseClasses.so`: `NmeClassFactory::CreateUSBLib`
(the USB library object, kept at transport `+0x4c`) and
`NmeUSBLibAOAP::LaunchAOA(lib, path, accessory info, callbacks, int, int,
NmeString &path out, IfaceInfo &, NmeUSBAutoDeviceHandle &)`. `IfaceInfo`
is 10 bytes: byte 1 the interface, byte 2 the IN endpoint (transport
`+0x5c`), byte 6 the OUT endpoint (`+0x5d`). `NmeUSBAutoDeviceHandle` is
`{lib, handle}`; its destructor calls the library's slot `0x3c`. The USB
library's vtable, from the call sites: `0x38` open(path), `0x3c` close,
`0x44` (called on stop: probably cancel), `0x5c`/`0x60` get/set
configuration, `0x64` claim interface, `0x68` release interface, `0x70`
bulk transfer `(lib, handle, endpoint, buffer, length, int *done, timeout
ms)` (the transport's write, `FUN_00128ea0`), `0x74` the same with timeout
-1 (its reader thread), `0x84` detach kernel driver. Results: 0 done, -7
timeout, other negatives errors.

**The hook, `libnac-aawifi.so`** (`aawifi/hook.c`, preloaded next to
`libnac-aanav.so` by a `/run` drop-in with `AAWIFI_PORT=5288`): a TCP
listener inside the service keeps the newest connection; its
`LaunchAOA`, for a device path containing `/dev/bus/usb/999/`, takes that
connection (waiting up to 20 s), returns endpoints `0x81`/`0x01`, interface
0 and a marker handle, after wrapping the USB library's vtable slots
`0x3c`-`0xa0` (marker handle: `0x70`/`0x74` on the socket, the rest
"done"; real handles go to the original functions; any other path goes to
the real `LaunchAOA`, so wired Android Auto is untouched).

**Starting the session:** `com.contiautomotive.AAPService`,
`/com/contiautomotive/AAPService`, `...CEDevice.connect(s deviceURL, i
connType)` with `usb:///dev/bus/usb/999/001`, 1: returns 0 and
`AAP_DEVICE_usb:///dev/bus/usb/999/001`, and the service runs its usual
session start into the hook. `aawifi/wireless.sh` does the whole chain on
the NAC (hook drop-in and service restart, test hotspot, firewall, the
Bluetooth handshake on `MIP`, `connect` as soon as the phone opens `MIP`)
and puts everything back; `aawifi/aa-restore.sh` does only the putting
back.

**Bench, 17:37:** the phone did the handshake, joined, connected TCP, and
Cinemo ran the protocol over it:

```
-> phone 10 bytes: 00 03 00 06 00 01 00 01 00 05            version request 1.5
phone -> 12 bytes: 00 03 00 08 00 02 00 01 00 07 00 00      version response 1.7, OK
-> phone 194 bytes: 00 03 00 be 00 03 16 03 01 ...          TLS client hello
phone -> 1448 + 590 bytes: 00 03 07 f2 00 03 16 03 03 ...   TLS server hello, certificate
-> phone 1413 bytes: ...                                    TLS client certificate etc.
phone -> 57 bytes                                           TLS finished
-> phone 8 bytes: 00 03 00 04 00 04 08 00                   authentication complete
session closed: 1444340 bytes from the phone, 11293 to it   (about 34 s)
```

**The NAC's screen showed Android Auto** (seen by the owner). Five
sessions in 4 minutes, each closed by the service after 9-34 s (1.4 MB,
119 KB, 49 KB, 483 KB, 38 KB from the phone), not by a socket error: why
is the next question. Earlier runs: the first `connect` came after the
handshake had finished and the phone had dropped its idle socket; one hook
build reached the NAC with the compiler's output in front of it (ld.so:
"cannot be preloaded"); one answered slot `0x74` with "done" and no data
(141,503 calls in 7 s). After an aborted session the phone opened `MIP`
twice without answering `WifiStartRequest`, then worked again. Children of
the service inherit `LD_PRELOAD` and load the hook too (their listen fails
with EADDRINUSE).

### Why the sessions ended, and the fix (2026-12-01)

- **The service's log (DLT):** every session ended with `NmeAndroidAuto
  ->ThreadProcEvents() No PingResponse within time received`, then
  `CCinemoListener::onEndSession reason: 102` (or 104) and `ThreadProc()
  returned CinemoErrorTimeout`. Before that the HMI did what it does over
  USB: `CGraphic::onVideoReady`, video focus `CE_RES_VIDEO_FOCUS_PROJECTED`,
  `confirmScreenReplication` (`CE_HMIVISIBILITY_VIDEOFOCUS_PROJECTED`), a
  1280x720 window.
- **The trace of every transfer** (frame headers: channel, flags `0x0b` =
  first + last + encrypted, length): Cinemo pings once a second on channel
  0 and the phone answers; the phone pings and Cinemo answers; video comes
  on channel 3 in 8231-byte frames with small acknowledgements back; reads
  often start mid-frame (a byte stream is fine for Cinemo). Then the phone
  goes quiet for seconds and the ping times out.
- **A watchdog in the hook** (once a second: read pending? bytes unread in
  the socket, `FIONREAD`): at every end "read pending, 0 bytes unread": the
  phone stopped sending; Cinemo's reader was never stuck.
- **The radio:** one radio serves the NAC's Wi-Fi client (`unifi0`, the
  bench's home network on channel 7) and the hotspot (`unifi1`, channel
  11). The client scanned nearly all the time: `bgscan simple`, scans
  timing out after 19 s (`SIOCSIWSCAN: Connection timed out`, one "done in
  84 seconds"), retried a second later; `unifi0: SIWSCAN: Scan returned
  error -110` every 20-30 s.
- **With the client disconnected** (`aawifi/nowifi.sh`: ConnMan
  `net.connman.Service.Disconnect` on the home network's service, the
  capture and `wireless.sh` for 240 s, then `Connect` again, retried): one
  session from uptime 147535 (17:59:03) to 147774.6 (18:03:03), the whole
  4 minutes; it ended only when the script switched the hotspot off. The
  watchdog saw one 1.5 s gap. The client reconnected in 20 s afterwards.
  The owner watched the NAC's screen: Android Auto stayed up and usable
  for the whole 4 minutes.

So wireless Android Auto works on this NAC as long as the Wi-Fi client
isn't using the radio. In a car the client is normally idle; if the NAC is
connected to a hotspot (the phone's, for its connected services), that
connection would have to be dropped for the session, or its scanning
stopped. The hook also loads only in the service itself now
(`/proc/self/comm` = `conn_AndroidAut`; its children inherited
`LD_PRELOAD` before).

## Next experiments, in order

1. **Bluetooth server:** which of the `local` ports is a server (`GetDte`,
   `GetStatus`, `GetName`; SDP browse from a phone or PC shows what the NAC
   advertises now). If one is, try serving Android Auto's UUID on it and
   watch the phone (it should try to start wireless Android Auto).
2. **Access point:** start `hostapd` on `unifi1` on channel 36 with our own
   config (with the UART as the fallback console) and see whether `unifi0`
   survives.
3. **Transport:** map `NmeAndroidAutoUSBTransport` (Ghidra) and hook it onto
   a TCP socket; test first with a USB-connected phone forwarded over TCP.
4. **Session start** without a USB attach.

### Automatic (2026-12-01, bench-tested; NAC manager tasks still to do)

- `etc/aawifi.conf` (`WIRELESS`, `SSID`, `CLIENT_OFF`, `IDLE`, `PORT`), key in
  `etc/aawifi.key` (made once, 0600).
- `start.d/65-aanav.sh` adds `libnac-aawifi.so` and `AAWIFI_PORT` to the
  Android Auto service's one drop-in when `WIRELESS=1` (same stay-up check).
- `start.d/66-aawifi.sh`: `nac-aawifi patch-spp` makes the patched
  `libbt-spp.so.1.0` in `/run` from the NAC's own (SHA-256 checked before and
  after; busybox `dd` here has no `conv=notrunc`), bind-mounts it, restarts
  Bluetooth (stop it before unmounting: the mapped library is "busy"), checks
  the MIP port, undoes it on failure; firewall for `unifi1` (each rule once;
  `wifimgr` adds 4 FORWARD rules of its own); runs `nac-aawifi daemon` under
  a restart loop. `WIRELESS=0` undoes all of it.
- `nac-aawifi daemon`: on the phone opening MIP: `aawifi-helper.sh ap-on`
  (hotspot with SSID/key via a config bind-mounted in `/run`), `client-off`
  (ConnMan) if `CLIENT_OFF=1`, `CEDevice.connect`, the handshake; after
  `IDLE` s without phone or session: `ap-off`, `client-on`. Session state from
  the hook in `/tmp/nac-aawifi.session`.
- Bench: on/off both clean; after a real reboot (`/sbin/reboot` needs
  `DBUS_SYSTEM_BUS_ADDRESS`, as the manager's reboot task sets) everything
  came back and the phone joined 11 s after the scripts ran; Android Auto on
  the screen with no script. Wired Android Auto with both hooks loaded works
  (hook log: "LaunchAOA(/dev/bus/usb/001/010): a real device, passed on");
  while a wireless session runs, a cable is ignored. With `CLIENT_OFF=1` the
  phone keeps the client off as long as it keeps retrying (its Bluetooth
  turns itself back on): the bench NAC is set to `CLIENT_OFF=0` for SSH.
- **NAC manager:** Tasks > Custom > "Wireless Android Auto: install /
  settings / remove" (`nac_manager/aawifi.py`, `actions/aawifi.py`). Install
  copies the hook, daemon, helper, `66-aawifi.sh` and `65-aanav.sh` (shared
  with turn-by-turn) and writes the defaults (`WIRELESS=0`) if there are
  none; settings writes `aawifi.conf` and runs 65 then 66, then checks the
  NAC (patch mounted, daemon, hook) matches; remove runs 66 with
  `WIRELESS=0`, deletes the files (settings and key kept unless asked) and
  runs 65 again. Turn-by-turn's remove keeps `65-aanav.sh` while
  `libnac-aawifi.so` is installed (it re-runs it instead). USB sticks: app
  `aawifi` (`65-aanav.sh` belongs to `aanav`, so a stick install needs that
  package too; `bin/*.sh` count as scripts for the packager). Tests:
  `tests/test_aawifi.py` (settings, commands, 65 with the wireless hook run
  in a local sh, the patch constants, the tasks). Bench (2026-12-01): install,
  settings off/on, remove and install again through the manager actions, each
  verified against the NAC's state.
- In `65-aanav.sh` the library list is space-separated (`LD_PRELOAD` gets it
  with ':'), and "hooked" matches each library's file name in the maps.
- To do: a long run with `CLIENT_OFF=1`; the daemon keeps the client off while
  the phone keeps retrying over Bluetooth (right in a car, odd on a bench).

### Starting from the Apps menu: tried, dropped (2026-12-01/02)

Wired, the NAC switches to Android Auto by itself only for a phone it knows;
the first time, the icon in the Apps menu lights up and the session starts on
a tap. A wireless dongle on another NAC behaves the same. Wireless as built
here switches by itself every time. Making it wait for the tap was tried on
the bench and dropped; the code is not kept, the findings are.

**What decides it** (`/usr/lib/ovip/Android/libAndroidAutoAppLogic.so`,
loaded by the HMI's Android Auto app `/usr/bin/ovip/Android/AndroidAutoApp`,
unit `ovip-sys-connsrv-androidauto.service`; decompiled with Ghidra 12
headless and JDK 25):

- **The icon** is enabled while a USB device is attached:
  `CAAPCEDeviceConnectionManager::sltDeviceAdded` (from the USB manager)
  emits `sgnUSBAttached(true)`, `CAAPCEDeviceFrontend::sltUSBAttached` sets
  its "attached" flag, and `checkDeviceAvailability` reports
  `CE_DEV_AVAILABILITY_AVAILABLE`. A wireless session never attaches a USB
  device, so the icon stays grey. Queuing `sltDeviceAdded` /
  `sltDeviceRemoved` onto the app's main thread
  (`QMetaObject::invokeMethod`, queued) from an `LD_PRELOAD` in
  `AndroidAutoApp` did light and clear it.
- **A tap** calls the frontend's virtual `connect`, which emits `sgnConnect`
  to `CAAPCEDeviceConnectionManager::sltConnect` (also virtual): it builds
  `usb://` + the USB controller's device URL and calls the service's
  `CEDevice.connect`. Wrapping the frontend's vtable slot 14 caught the tap.
- **The screen switches by itself** in several ways:
  1. The phone's Bluetooth pairing request (`Phone.newBluetoothPairingRequest`
     from the service, at every session start) goes to
     `CAAPPhoneController::sltNewBluetoothPairingRequest` →
     `initiateBTPairingAndSetVideoFocusProjected`, which pairs and sets
     "connect requested" (`CDeviceServiceCache::setConnectRequested`: 1 no
     call, 2 native, 3 in a call). Its signal makes
     `CAAPVideoManager::sltConnectRequested` call
     `sendVideoFocusProjectedToHMI` → `sgnHMIVisibility(projected, request)`.
  2. When the phone's video is ready, `CAAPVideoManager::sltNewVideoProperties`
     emits `sgnHMIVisibility(projected, …)` once, and the HMI
     (`AAutoHMIBLAdaptor::confirmScreenReplication`) confirms it with
     `setHMIVisibility(projected, confirmation)`: on screen, with no
     "connect requested" at all.
  3. The phone's own video focus request (`sltNewVideoFocusReq`) is granted
     or ignored depending on "connect requested" (0 ignores it).
  4. Once the session is connected the HMI shows its dark "Android Auto
     connecting…" page by itself (`sgnSmartphoneDeviceConnected`).

**Tried:**

- Holding back the pairing request (in the service, at
  `QMetaObject::activate` for `CPhoneAdaptor`'s signal): the screen stayed,
  but the phone got no pairing answer, dropped the session after ~30 s and
  didn't open `MIP` again.
- Letting the pairing through but holding back "connect requested" (1/3) and
  `sgnHMIVisibility(projected)`, answering the phone "native"
  (`CAAPVideoManager::sltSetHMIVisibility(native, confirmation)`, as when the
  driver is on another screen), lighting the icon, and releasing on a tap:
  the phone then showed "Android Auto is available. Continue on your vehicle
  screen" and the icon lit, but the HMI went to "Android Auto connecting…"
  by itself and stayed there (way 4 above).
- Dongle style, no session until the tap: the phone doesn't wait. With the
  handshake done (on the NAC's Wi-Fi, TCP open, nothing sent) it gives up
  after ~12 s and starts over (Bluetooth `MIP` closed and reopened); with
  `MIP` open and no handshake it closes `MIP` after ~15 s; after a session
  that is cut off it does the same. Once (after a session ended by a service
  restart) it waited 10 minutes with `MIP` open, showing "Android Auto is
  available", and a new `WifiStartRequest` on the open `MIP` started a
  session at once; not reproduced. A dongle probably keeps its own Android
  Auto session with the phone and hands it over when the car asks, which
  would mean being the head unit towards the phone.

**Also found:**

- **Restarting `AndroidAutoApp` leaves Bluetooth stuck** until
  `bluetooth.service` is restarted: the connection manager loops (ACL up, SDP
  search, ACL down with reason 16, `BTCM_CONNDB_STATE_RECONNECTING`, every
  ~6 s), the phone shows "Connecting" and never opens `MIP`. Seen three times,
  each after such a restart. Anything that restarts that app has to restart
  Bluetooth after it.
- A phone that dropped a wireless session badly may also leave the
  connection manager in that loop; restarting Bluetooth cleared it.
- On the bench (`CLIENT_OFF=0`) sessions also end with "No PingResponse"
  while the NAC's Wi-Fi client scans; tests of the session itself need
  `CLIENT_OFF=1` (and the UART, since SSH goes with the client).
- Reading the NAC's logs while SSH is down: `dlt-receive` on the NAC itself
  (loopback port 3490 has to be allowed in `iptables` first) and the UART.

### Idea, not started: a manual start (2026-12-02)

Today a wireless session starts whenever the phone is near; the only way to
skip it is turning off the phone's Bluetooth or Wi-Fi, which also drops calls
and music. The NAC's own Android Auto icon can't be the trigger (see above),
but the daemon decides when the phone gets the Wi-Fi handshake: without it the
phone stays a plain Bluetooth phone, and it reopens `MIP` about once a minute
while it's near. So a manual start can be "do the handshake at the next `MIP`
open" (up to about a minute after the trigger, at once if `MIP` is open).

- **Modes** (a setting in `aawifi.conf` and the manager task): `auto` (as
  now), `manual` (only after a trigger), `last` (automatic only if Android
  Auto was in use when the car was last switched off, like Android Auto's
  own "if used on last drive"; probably the best default).
- **Triggers:** a swipe gesture (`nac-topswipe` already exists): start, or
  stop a running session; a "Start / Stop Android Auto" button on
  `nac-appserver`'s web page; the mode itself through the manager.
- **Stop:** end the session (e.g. `CEDevice.disconnect`, or close the hook's
  socket) and don't hand the phone the handshake again until the next manual
  start or the next drive, so it doesn't reconnect at once.
- **On the phone:** Android Auto has its own settings for starting
  automatically / wirelessly (names vary by version; to check on the phone).
- The work would be in the daemon (mode, trigger file, "last" remembered
  across power cycles) and a small addition to `nac-topswipe`; the hooks
  stay as they are.

### 5 GHz AP startup also fails with the Wi-Fi client disconnected (2026-12-02)

Sessions on 2.4 GHz are a bit jerky, so 5 GHz was tried again with the
Wi-Fi client **off** (`aawifi-helper.sh client-off`, `ApEnable` with
variants of the config bind-mounted over the efs file;
`/tmp/aa-ap/ap5*.sh`):

| Config | Result |
|---|---|
| `hw_mode=g`, channel 11 (control) | access point up (`Mode:Master`, 2.462 GHz) |
| `hw_mode=a`, channel 36, `ht_capab=[SHORT-GI-20]` | `NME startApCfm s=4`, `unifi1` tuned to 5.18 GHz, stays "Managed" |
| the same, channel 44 | `s=4` (5.22 GHz) |
| channel 36 with `country_code=HU` / `EU` | `s=4` |

The 5 GHz starts also failed with the 2.4 GHz client disconnected. Notes:

- The CSR `hostapd -n` passes AP configuration to the CSR shim, including
  channel, channel width, offset and PHY mode. See the follow-up below for
  the verified `hw_mode` mapping.
- The refusal comes from the SME/NME in `unifi_helper` (its log appears
  under `wifimgr` in the journal). If CSR's result codes are as in the CSR
  Wi-Fi driver once in Linux staging, 4 is "invalid parameter". The SME
  has a regulatory module (`CsrWifiSmeRegDom...`, channels "legal" /
  "active", country from the MIB or from 802.11d beacons); a likely reason is
  that 5 GHz channels aren't allowed for an access point in the chip's
  configuration (`/lib/firmware/*/subsys*_config*.hcf`). Not checked further:
  changing the chip's configuration is risky and touches radio rules.
- `wifimgr` starts `unifi_helper` with fixed options, so its detailed log
  (`--log-level-text CsrWifiSme..A`) can't be turned on through
  `/lib/firmware/sme_args.txt`.
- **A failed 5 GHz start leaves `wifimgr` stuck** ("WiFi AP already enabled"
  / "not in service" on the next `ApEnable`), and after a few failures the
  driver hung (`iwconfig` blocked); only a reboot brought it back. Any
  future 5 GHz test must stop after the first failure.

#### Follow-up: PHY mode reaches the helper, legacy 802.11a also fails

- The shipped CSR `hostapd -n` does forward `hw_mode`. Its shim encoder
  (`hostapd` function at `0x257e4`) maps `a` to PHY bit `1`. The matching
  bench `unifi_helper` checks that field in
  `CsrWifiShimApValidateChannelListWithHwMode` (`0x184cc8`) and uses it
  when building the AP PHY bitmap in `CsrWifiShimApStartConfig`
  (`0x1857c0`). `CsrWifiShimProcessAndUpdateBeaconingChannelInfo`
  (`0x184f14`) explicitly handles 20 MHz channel 36 and encodes operating
  class 115. The earlier attempts reached a path with explicit 5 GHz AP
  handling.
- The SME's AP-start validator (`unifi_helper`, `0xad63c`) can produce
  status `4` after several checks, including PHY mode, supported rates,
  security, and active channel usability. The confirmation by itself
  cannot identify which check failed. The live module reports `use_5g=0`.
  The only reference found in the shipped module's ELF relocations was the
  module parameter registration, so changing it has no demonstrated AP
  effect on this build.
- Bench test on 2026-12-02: with the Wi-Fi client disconnected, temporarily
  bind-mounted `hw_mode=a`, `channel=36`, and `ieee80211n=0` with `ht_capab`
  removed. The stock WPA2/CCMP and regulatory settings were retained.
  `GetApStatus` reported `30`, but `iwconfig unifi1` timed out and the
  helper logged `NME startApCfm s=4` again. The manager's status alone
  therefore cannot confirm a working AP. The test stopped after that one
  attempt and unmounted the temporary config. `ApDisable` returned the
  manager to `31`, but `iwconfig` timed out on both interfaces and the
  Wi-Fi client failed to reconnect. A clean UART reboot restored the
  original hotspot config, Wi-Fi client address, and SSH in about 49 seconds.
- The next diagnostic is to capture SME AP-manager and regulatory logs
  during one start. `--log-level-text CsrWifiSme..A` is a helper option.
  On this firmware, the helper is launched with a fixed command line by
  `wifimgr`, so collect those logs with a temporary launcher on the bench.

#### External 5 GHz access point as a client (2026-12-02)

`unifi0` lists channel 40 (5200 MHz) in its WEXT frequency list. The bench's
separate 5 GHz SSID was absent from ConnMan while the router used primary
channel 40 at 80 MHz, and again after the router was pinned to channel 40
at 20 MHz. The completed wildcard scan contained only 2.4 GHz BSSes.
A temporary ConnMan profile with the correct SSID and saved passphrase
also produced no service. The driver's WEXT scan accepted an explicit
5200 MHz request, but reading its results timed out. The NAC remained
associated with the original 2.4 GHz network. The Android Auto handshake
over the external AP remains untested.

#### Wi-Fi hardware and the configured band (2026-12-02)

The bench unit's device tree identifies it as `Continental Wave3 NAC Board`.
It uses the CSR CSRC9300 family (`CSR_9300=TRUE` in the boot-generated
`/var/tmp/csr_chip_reset.conf`), identified on SDIO as `032a:0019`. The Hydra
service directory reports WLAN on subsystem 2, hardware `0x2244`, with the
`amberd03_a09_core_softmac_shadow_sdio_gcc` firmware and ROM/patch version
1885. The host driver is `unifi_sdio` 7.1.12 with the CSR userspace SME.
CSR describes the chipset family's 5 GHz capability, while the finished
NAC EUR Wave3's WLAN filing lists only 2412–2462 MHz.
[CSR product announcement](https://digitalpr.jp/r/4431) ·
[NAC EUR Wave3 equipment filing](https://fccid.io/ZFW-NACEUR3).

The top-level `/lib/firmware/subsys2_config2.hcf` and its `CSR_4422XXXX_`
counterpart resolve into `/var/tmp` on the NAC. Both active 116-byte files
match the extract's `wave2` profile byte for byte (SHA-256
`f201e6f011d982c36afeaf885a981bb2280c5ba38c62c1a3dd450d3a0d259df2`).
That profile contains the WLAN management setting `0x80e4` with value `1`.
The shipped `unifi_helper` exports `CsrWifiSmePsidBandSupportedBitmap` for
`0x80e4`. Its station wireless test handler at `0x1a690c` writes that same
setting from the requested band, and `CsrWifiTeWfaBandToString` at
`0x1c4184` identifies `1` as 2.4 GHz, `2` as 5 GHz and `3` as both.
The bundled `gwm` and `sgm` WLAN profiles also set `1`. `csr_default` omits
the entry. The 5 GHz channels listed by WEXT coexist with a 2.4 GHz-only
board profile. This accounts for the scan results and is a candidate for
the AP-start rejection, whose exact error branch remains unconfirmed.

The identity and profile checks were read-only. Silicon support and the
band setting leave the fitted antenna path and 5 GHz calibration on this
board unverified. For an external AP experiment, the extract also ships
ASIX USB Ethernet drivers (`asix.ko`, `ax88179_178a.ko`), and the existing
Android Auto handshake can advertise the NAC's wired IP independently of
the AP's wireless BSSID. That routing has not been tested on the bench.

**For the jerkiness on 2.4 GHz, still to try:**

- On the bench the hotspot (channel 11) and the home network client
  (channel 7) share one radio on different channels, so it switches between
  them all the time, and `CLIENT_OFF=0` keeps that up during a session. In a
  car the client is off (`CLIENT_OFF=1`) or not connected.
- The hotspot runs `HT40-` (40 MHz) on 2.4 GHz: 20 MHz
  (`ht_capab=[SHORT-GI-20]`) may be steadier where the band is crowded.
- A fixed, quiet channel (1, 6 or 11, away from the neighbours) instead of
  `channel=0`.

**2.4 GHz also caps the picture at 720p** (2026-12-09, phone logcat over
adb, OnePlus Nord 2 with Android Auto 18.1). The phone refuses 1080p on a
2.4 GHz link itself, whatever the head unit offers:

```
GH.ConnLoggerV2: ... detail OptionalInt[2412], WIRELESS_WIFI_CHANNEL_FREQUENCY_USED
GH.CAR.VIDEO: VideoCodecResolutionType 3 (3) is not allowed due wireless frequency.
CAR.WM.LOADING.MAN: ... codecWidth=1280, codecHeight=720, ... dispWidth=1280, dispHeight=480, dispTop=120
```

The same phone took 1080p through a "smartBox" wireless dongle on the OTG
port, which was described as 2.4 GHz but ran 5 GHz: the log shows
`mostRecentlyUsedFrequenciesMhz=[5180, 5200]` and a handoff at 135 Mbps.
The NAC's offer and Cinemo's set-up were the same on both paths (DLT,
compared line by line); only the phone's answer differed (`config_id 0` vs
`1`). So 1080p over our hotspot needs 5 GHz (above: not working yet); until
then the full-screen option shows a 720p phone scaled up
(`AA_FULLSCREEN.md`). To read the phone's log: USB debugging on, a current
`adb` (the 1.0.31 in `C:\Temp\x96\phoenix` can't authorize; the SDK's
1.0.41 can), `adb logcat -v threadtime > file` during the session, then
grep `GH.CAR.VIDEO`, `FREQUENCY_USED` and `DisplayParams`.

### Recovering by itself (2026-12-02)

Three stuck states seen on the bench, and what the daemon (`nac-aawifi
daemon`) and `66-aawifi.sh` now do about them:

1. **A daemon restart cut the session.** Re-running `66-aawifi.sh` (the
   manager does after a settings change) stopped the daemon, which switched
   the hotspot off and put the client back, so the running session died; the
   phone then stayed connected over Bluetooth without opening `MIP` again.
   **Now** a stopping daemon leaves the hotspot (and the client off) and writes
   `/run/nac-aawifi/handover` ("AP CLIENT_OFF"); the next daemon takes it over
   ("took over from the last daemon: hotspot on"). Only `WIRELESS=0` (and the
   remove task, which runs it) puts them back, in `66-aawifi.sh`. Bench: a
   session that started at 1597 s ran on through a restart at 1608 s; with
   `WIRELESS=0` the hotspot, its config mount, the handover file, the
   Bluetooth patch and the daemon were all gone, and back with `WIRELESS=1`.
2. **Bluetooth stuck** (`RESCUE=1`, default; `STUCK=90` s). Two forms: the
   phone connected (TelephonyService `GetDeviceConnection` = 2) but never
   opening `MIP`; or the Bluetooth service logging the phone connecting
   (journal `CONN::BTPhoneConnected`) without it ever becoming connected (the
   phone shows "Connecting"). After `STUCK` s of either, the daemon restarts
   `bluetooth.service` once (not again until `MIP` opens or no phone is
   around for 5 minutes). Never during a call or while it rings
   (TelephonyService `BasicCall.GetCalls` / `GetRingState` with the phone id
   `com.contiautomotive.PhonePlugin_BT`), nor while any Android Auto session
   runs (`CEDevice.getConnectionState` with any id: connType, state 1
   connecting / 2 connected / 4 none). The first form only for phones that
   used wireless Android Auto here (`etc/aawifi.phones`, the address from
   `GetMacAddress`, added when a phone opens `MIP`); the second only if any
   phone did. A third form wasn't caught: after a restart of `AndroidAutoApp`
   the NAC neither accepted the phone nor tried to reach it (no log at all
   from the phone; only a manual Bluetooth restart helped). The daemon never
   restarts that app, so it shouldn't happen any more.
3. **The Android Auto service refusing sessions.** After a session that ended
   with the phone leaving the Wi-Fi (`read: connection closed (-1, errno
   113)`), `CEDevice.connect` and `disconnect` answered 6 while
   `getConnectionState` said no session (4), until the service was
   restarted. **Now** on a 6 with no session the daemon restarts
   `oip-pi-androidauto.service` (the hook comes back with it: its drop-in is
   in `/run`) and connects again. Bench: "refuses a session but has none:
   restarting it", then `connect` 0 and sessions again.
4. **The chip not starting the hotspot** (2026-12-09). For 10 minutes every
   `ApEnable` failed: `wifimgr` logged `'BSS-START' command timed out` or
   `BSS-START FAIL`, `unifi1` stayed "Managed" (`ap-on: unifi1 got no
   address`), the daemon switched it off again and the phone asked again a
   minute or two later. The seventh try, with nothing changed, started the
   hotspot in 2 s and the phone joined. At the time the NAC's Wi-Fi client
   (`unifi0`) wasn't joined to any network and connman had it scanning
   (D-Bus `Interface.Scan` every 10-30 s); one failure came with a scan
   starting, but the start that worked ran during a scan too, so the scans
   aren't shown to be the cause. **Now** `aawifi-helper.sh ap-on` tries
   twice (first 4 times; 2 since the chip reset in item 6): `ApDisable`, 3 s,
   `ApEnable` again, and a try ends as soon as
   `wifimgr` has logged the failure (journal), not after the full 25 s. Each
   try is in the daemon log (`ap-on: try N: ...`, `ap-on: inet ... (try N)`).

5. **A stale phone connection, every try one behind** (2026-12-09). The
   hotspot went away in the middle of a try (a bench test restarted
   `wifi.service`), so the phone's TCP connection of that try arrived with no
   `LaunchAOA` to take it. The next try's `LaunchAOA` took it about 20 s later,
   after the phone had closed it (hook log: `read: connection closed (0,
   errno 0)`, "0 bytes from the phone, 10 to it"), and that try's own
   connection arrived 2 s later and waited for the try after: the phone
   joined the hotspot every time and no session ever started. **Now** the
   hook peeks at a waiting connection before using it (`MSG_PEEK |
   MSG_DONTWAIT`: a live phone sends nothing first, so no data; a closed one
   reads 0), drops a closed one and waits for the next, within the same 20 s.

6. **The daemon trusting its own idea of the hotspot** (2026-12-09). A
   restart of `wifi.service` took the hotspot away; the daemon still had
   `ap_on` set, skipped `ap-on` and gave the phone the details of a network
   that wasn't there. The NAC's own hotspot switch would do the same. **Now**
   the daemon checks `unifi1` itself (`SIOCGIWMODE` = Master, and an
   address; the address alone stays after `ApDisable`) when the phone opens
   `MIP` and every 5 s while it thinks the hotspot is on (twice in a row
   missing counts). Then: "the hotspot is gone", `aawifi-helper.sh ap-lost`
   (our config unmounted, no `ApDisable`: a hotspot there now is the NAC's
   own), the client back if the daemon took it off, and a fresh `ap-on` on
   the phone's next try.

   **Restarting `wifi.service`** (bench, same day) resets the chip without a
   reboot: the client was back on its network after 8 s and a hotspot start
   right after worked in 4 s. **Now** (`RESCUE=1`) the helper's `ap-on`
   tries twice, and when both fail the daemon restarts `wifi.service`
   ("resetting the Wi-Fi chip"), waits 10 s and runs `ap-on` once more. At
   most every 10 minutes (a reset that doesn't help mustn't keep the NAC's
   Wi-Fi down), and never while a wireless or any Android Auto session runs
   or during a call or ringing, like the Bluetooth restart. The reset also
   drops the NAC's own client for about 8 s.

   Bench test (same day; the helper's `ap-on` made to fail on purpose until
   the reset had run, then put back): the phone opened `MIP` at 12:07:01,
   `ap-on` failed, `ap-off`, "resetting the Wi-Fi chip" at 12:07:04, "Wi-Fi
   chip reset (0)" 10 s later, `ap-on` again (failed, as forced). The phone's
   next try 4 s later got no second reset (the 10 minutes). With the real
   helper back, the try after: hotspot up in 5 s, the phone joined, a session
   ran. The NAC's client was on its network again afterwards. Before the test
   the Bluetooth rescue fired once ("trying to connect for 90 s without
   getting connected"), and the phone connected 3 s after it.

7. **The NAC's own client off its network** (2026-12-09: about an hour on
   the bench, scanning with its network in range, unnoticed; SSH was gone).
   A connman `Disconnect` (`client-off`) also keeps connman from connecting
   that service by itself until something calls `Connect`. **Now**
   (`RESCUE=1`) the daemon runs `aawifi-helper.sh client-check` every 5
   minutes while it has nothing to do (no hotspot, no session, the client not
   taken off by it; not in its first 3 minutes): on a network, nothing; else
   `Connect` on the first saved network connman lists (only those in range,
   the best first) and an event with the result; no saved network in range
   (the usual case in a car), nothing and no event. After 2 failed connects
   in a row, the Wi-Fi chip reset (same guards and 10 minutes as above).

   Bench test (same day): the client taken off its network with a connman
   `Disconnect` at 12:17:43, as `client-off` does. 20 s later it was still
   `idle` (connman doesn't reconnect it by itself). The daemon's check at
   12:19:55 connected it ("client-check: not on a network; connected ...:
   ready"), 136 s after the disconnect, and SSH came back with it.

8. **The client back on its network during sessions** (2026-12-09
   afternoon, `CLIENT_OFF=1`). Every session ended about 7 s after the
   picture came up: the phone went quiet, then Cinemo's "No PingResponse
   within time" and `onEndSession reason: 102`. SSH answered all along,
   although `client-off` had run at 15:15 and `client.services` listed the
   network. connman had it `online` again (`CTRL-EVENT-CONNECTED` at
   15:31:41, for one), so the radio served the hotspot on channel 1 and the
   client on channel 7 at once. So the `Disconnect` of item 7 doesn't always
   hold: here connman reconnected within minutes. **Now** `client-off` also
   sets the network's `AutoConnect` to false, and `client-on` sets it back.
   The networks are also listed in `/Data/mnt-wt/custom/var/aawifi-client.off`,
   because connman keeps `AutoConnect` across a reboot and `/run` is lost.
   `66-aawifi.sh` runs `client-restore` when `/run/nac-aawifi/client.services`
   is missing (so after a reboot): `AutoConnect` back, file removed. Bench:
   with that, a wireless session stayed up (owner, 15:5x), and SSH is gone
   while the hotspot is on, as intended.

**The event log** (2026-12-09): `/Data/mnt-wt/custom/var/aawifi-events.log`
(at 64 KB it moves to `.1`), because the journal here keeps about 2 minutes
and `/tmp` goes with every reboot, so the morning's failures above could only
be pieced together live. One line per event, with date and uptime: each
`66-aawifi.sh` result, the daemon's own decisions (`daemon: ...` lines, copied
by the supervisor loop in 66) and the handshake's outcome (`rfcomm: done`),
every hotspot try, and after a failed try `wifimgr`'s journal lines of that
try (`  | ...`, its constant noise left out). `aawifi-helper.sh event TEXT`
adds a line. Removing the app deletes it. To read it without SSH: the
manager's Task "Wireless Android Auto: event log" (the last lines, 100 by
default, the rotated `.1` included, and the state now: session, daemon,
hotspot mode, the client's network).

**The client watch with wireless off** (2026-12-11). Twice on the bench the
NAC dropped off its network right after the bridge restarted (a firmware
install): the screen showed "activating Wi-Fi", the kernel log had Hydra WLAN
faults (`CCP_EVENT_LEVEL_FAULT`), then every join timed out
(`unifi_siwessid: Join failed, status -110`). The NAC didn't reboot. A
`systemctl restart wifi.service` over the UART brought it back (the first
`client-check` right after it found no saved network yet, a second one a
minute later connected). The daemon's client check would have done that, but
it ran only with `WIRELESS=1`. **Now** `66-aawifi.sh` with `WIRELESS=0` and
`RESCUE=1` (the defaults) runs `nac-aawifi client-watch`: the same check
(`client_watch_step`, shared with the daemon: every 5 minutes after the first
3, connect the saved network if it's in range, after 2 failed connects in a
row the chip reset, at most every 10 minutes, never during a session, a call
or ringing) and nothing else: no hotspot, no Bluetooth rescue. The manager's
status shows it as `AW_WATCH` apart from the daemon's `AW_DAEMON`. `RESCUE=0`
switches it off, and removing the app writes `RESCUE=0` before it runs 66.

### Session froze when the phone left the hotspot (2026-12-04)

On 44.07 a phone leaving the hotspot left Android Auto frozen on its last
frame (maps and media still shown, no way out), and the hotspot stuck on.
Cause: a phone that drops off the Wi-Fi usually sends no TCP FIN, so the
hook's socket to it stays half-open. The reader thread (`bulk` with the USB
library's read slot, `poll` with no timeout) never returns, the device is
never released, `CLOSE_SLOT` never fires, so the HMI never tears the session
down and the daemon still sees `SESSION_FILE` = `1` and keeps the hotspot up.
The teardown that worked before (`read: connection closed (-1, errno 113)`,
EHOSTUNREACH) relied on an ICMP/route signal that doesn't always arrive.

Fix (in the hook, `keepalive()`): TCP keepalive on the phone socket
(`SO_KEEPALIVE`, `TCP_KEEPIDLE` 2 s, `TCP_KEEPINTVL` 1 s, `TCP_KEEPCNT` 3,
`TCP_USER_TIMEOUT` 6 s). The kernel probes an idle peer and drops a dead one
in about 5 s, so `recv` errors, `bulk` returns -4, and the stack tears the
session down by itself; the daemon then idles the hotspot off. A live but
quiet phone answers the probes below the app, so an ordinary pause in the
stream is safe.

Still open: the jerky 2.4 GHz sessions (20 MHz on the client's channel
didn't help on the bench; not kept), and short sessions on the bench while
the client stays connected (`CLIENT_OFF=0`).

Measured on 2026-12-09 (hook log, same phone, same place): with the client
connected (`CLIENT_OFF=0`) sessions of 41, 21, 11 and 44 s, each ending with
the phone going quiet; with `CLIENT_OFF=1` one session of 3 min 45 s (5.1 MB
from the phone) that ended only when Android Auto was switched off on the
phone. Afterwards the hotspot went off after `IDLE` and the client was back
online 25 s later. So `CLIENT_OFF=1` stays the default; the bench runs `0` for
SSH and has short sessions.
