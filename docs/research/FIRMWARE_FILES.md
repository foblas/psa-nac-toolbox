# Firmware files our apps patch or depend on

The apps were made for firmware **42.01.72.32**. This is the list of the files on the
NAC's own system that they patch, hook into or replace, so another firmware can be
supported: get these files from it, find the same places, add the new values.

Checked 2026-12-17 against the eight unpacked firmwares in
`C:\GIT\NAC_experiment\NAC_firmware`: 42.01.72.32, 42.03.31.32, 42.03.33.42, 44.02.13.12,
44.02.16.52, 44.06.44.22, 44.07.05.22 and 44.07.33.32. The check was on the files only;
what ran on a NAC is said where it did.

## A new firmware

Unpack it (the files listed below are enough) and run

```sh
python tools/firmware_tables.py <folder of the unpacked firmware>
```

The places that differ between firmwares are in four tables, one line per version of the
file. The script finds them in the firmware's files, says for each table whether it has
them already, and prints the line to add:

| Table | For | The line is chosen by |
|---|---|---|
| `nac/apps/appserver/src/sigmap.c` | display signal numbers | the version in `/etc/os-release` |
| `nac/apps/appserver/src/navmute.c` (`navmute_libs`) | quieting TomTom, its speed limit | the code at those places |
| `nac/apps/aanav/src/nmelib.c` | lanes | the code at those places |
| `nac/apps/aawifi/src/aawifi.c` (`spp_libs`) | Wireless: the Bluetooth library | the file's SHA-256 |

When one is chosen by the code or the file, a firmware with the same one works without a new
line. With a line added to `navmute_libs`, raise `NAVMUTE_LIBS` in `navmute.h`; `test_nmelib.c`
has the numbers of `nmelib.c` again. Then run the tests and rebuild.

When the script says that something can't be found, the code itself changed there, and the
patch has to be worked out again. Until a line is there, that feature stays off on the
firmware. Full screen isn't in this (see [What is left to fix](#what-is-left-to-fix)).

## The files to collect

From every firmware to be supported, with their full paths:

| File | Needed by | What we do with it |
|---|---|---|
| `/usr/lib/ovip/AAuto/libAAutoHMILib.so.1.0.0` | Full screen | patched in memory |
| `/usr/lib/ovip/Android/libAndroidAutoAppLogic.so` | Full screen | patched in memory |
| `/usr/bin/conn_AndroidAutoProjection.out` | Full screen, Turns, Wireless | patched in memory; our libraries are loaded into it |
| `/media/datastore/ui/HMIApplications/UIFramework/UIFwkApplications/HMIInternalApplication/qml/StatusBar/LWHDScreenUILogicZ5.qml` and `RWHDScreenUILogicZ5.qml` | Full screen (hiding the side columns) | changed copy mounted over it |
| `/usr/lib/cinemo/libNmeAndroidAuto.so` | Turns (lanes), Wireless | patched in memory, calls replaced |
| `/usr/lib/libNmeSDK.so` | Turns | two functions wrapped |
| `/usr/lib/libNmeBaseClasses.so` | Wireless | one function replaced, an object's function table changed |
| `/usr/lib/libbt-spp.so.1.0` | Wireless | changed copy mounted over it |
| `/usr/lib/ovip/AppFwk/Domains/libAfwNavExport.so.1.0.0` | Turns (quieting TomTom), Speed limits | patched in the running `NavigationApp` |
| `/usr/bin/SensorFramework` | Turns, media on the display, Speed limits | not patched, but its signal numbers differ per firmware |
| `/etc/os-release` | | tells which firmware the files are from |

**The two QML files are on another partition.** `/media/datastore` is a link to
`/mnt/mmc_ovip/media/datastore` (eMMC partition 2, 3.7 GB), which an unpacked root file
system doesn't contain, and which the manager's **Back up firmware** leaves out by default.

They are in the original update package, in `Universes/ui-app-data-resource.tar.gz`
(9.5 MB, encrypted like the rest of the package; once decrypted, its paths start with
`./media/datastore/`). The other `Universes/ui-*.tar.gz` are the themes and don't contain
them. For all eight firmwares this archive is unpacked into
`<version>_NAC-r0\mnt\mmc_ovip`, without its two links (`NavigationAppHMILib/Layouts`,
`HMILanguages/default.qm`).

To collect them all from a running NAC, in an SSH session there:

```sh
cd / && tar chf /tmp/firmware-files.tar etc/os-release \
  usr/lib/ovip/AAuto/libAAutoHMILib.so.1.0.0 \
  usr/lib/ovip/Android/libAndroidAutoAppLogic.so \
  usr/bin/conn_AndroidAutoProjection.out \
  usr/lib/cinemo/libNmeAndroidAuto.so \
  usr/lib/libNmeSDK.so usr/lib/libNmeBaseClasses.so \
  usr/lib/libbt-spp.so.1.0 \
  usr/lib/ovip/AppFwk/Domains/libAfwNavExport.so.1.0.0 \
  usr/bin/SensorFramework \
  media/datastore/ui/HMIApplications/UIFramework/UIFwkApplications/HMIInternalApplication/qml/StatusBar
```

(Not tried yet. About 10 MB; copy it off before a restart, `/tmp` is emptied.)
**Switch Wireless and Full screen off and restart the NAC first:** while they are on,
`libbt-spp.so.1.0` and the two QML files are our changed copies.

## What works on which firmware

"Same": the words our code checks are at the same place, so it will patch. "In the table":
the same code at another address, which our tables have. "Different": the code
itself differs, so the patch has to be worked out again.

| Patch | 42.01.72.32 | 42.03.31.32, 42.03.33.42 | 44.02.13.12 | 44.02.16.52 | 44.06.44.22 | 44.07.05.22, 44.07.33.32 |
|---|---|---|---|---|---|---|
| Full screen: visible area | made for it | different (A) | different (B) | different (B) | different (B) | different (C) |
| Full screen: 720p/480p fallback sizes | made for it | different (A) | different (B) | different (C) | different (C) | different (D) |
| Full screen: 720p crop and touches | made for it | different | different | different | different | different |
| Full screen: side columns (QML) | made for it | same files | same files | same files | same files | same files |
| Turns: the hook itself | made for it | same names | same names | same names | same names | same names; ran on 44.07.05.22 |
| Turns: lanes, "unexpected message" fix | made for it | in the table | in the table | in the table | in the table | in the table |
| Turns: quieting TomTom | made for it | same | in the table | same | same | same |
| Speed limits: TomTom's value replaced | made for it | same | in the table | same | same | same |
| Wireless: Bluetooth library | made for it | supported | supported | supported | supported | supported |
| Wireless: the hook | made for it | same names | same names | same names | same names | same names; ran on 44.07.05.22 |
| Display signal numbers | made for it | same | in the table | same | same | in the table |

The letters mark the versions of a function: the same letter in a row is the same code
(addresses aside), so it has to be worked out once. "Supported" is the library file we
already have a patch for.

So full screen is the big job; the rest is testing. Every patch checks the original words
first and does nothing when they differ.

## What is left to fix

As of 2026-12-17 only full screen, on all but 42.01.72.32. Until then the whole app stays off
there; nothing is patched wrongly.

| What | Work |
|---|---|
| Visible area | 3 versions of the function (A, B, C above) |
| 720p/480p fallback sizes | 4 versions (A-D) |
| 720p crop and touches | the two functions have to be found first |

Nothing to change, only to try on a NAC: the turns and the speed limit with the new
[signal numbers](#display-signal-numbers) (44.02.13.12, both 44.07), and Wireless, the turns with lanes,
quieting TomTom and the speed limit on every firmware they haven't run on. The Cinemo
function tables that the turns hook uses have no names to compare; they were right on
42.01.72.32 and 44.07.05.22. `bluetooth.service` differs between the firmwares, which matters
for Wireless because it restarts it. Swipe volume, the App service and the USB updater patch
nothing, but have only run on 42.01.72.32.

## Each patch

### Android Auto full screen

Source: `nac/apps/aafs/src/aafs.c`, `nac/apps/aafs/start.d/64-aafs.sh`.
Notes: [AA_FULLSCREEN.md](AA_FULLSCREEN.md).

| File | Function | Where (42.01.72.32) |
|---|---|---|
| `libAAutoHMILib.so.1.0.0` | `AAutoHMIUIFwkAdaptor::getVisibleArea()` | symbol + 0xa0, 7 words |
| `libAndroidAutoAppLogic.so` | `CAAPVideoScreenSize::getListOfAllPossibleVideoConfigurations()` | symbol + 0xec, 0xfc, 0x118 |
| `conn_AndroidAutoProjection.out` | `CGraphic::onSetVideoParams` (no symbol) | 0x762c4 + 0xc0, 8 words |
| `conn_AndroidAutoProjection.out` | `CInputHandler::sendTouchEvent` (no symbol) | 0x78638 + 0x98, 13 words |
| the two QML files | | a copy with a few lines added |

- The script also checks the SHA-256 of `libAAutoHMILib` (`HMI_SHA`) and of the QML files
  (`QL_SHA`, `QR_SHA`). The QML files are the same in all eight firmwares, so only
  `HMI_SHA` needs new values.
- The first two functions exist under the same names in all eight firmwares.
- `/home/root/cfg` is an added file, not a patch: a copy of `/home/root` with it is
  mounted over the folder.

### Android Auto turns

Source: `nac/apps/aanav/src/aanav.c`, `nac/apps/aanav/start.d/65-aanav.sh`.
Notes: [ANDROID_AUTO.md](ANDROID_AUTO.md).

The hook wraps `CinemoCreateAndroidAuto` and `CinemoCreateMetapool` (`libNmeSDK.so`) by
name. These don't have a name to find them by, and are **not checked** when it runs:

- function table slots: `SetCallbacks` +0x18, `ICinemoAndroidAutoNavigation::Start` +0x14,
  the pool's `SetValue` +0x3c;
- the service's callback table: focus 0x14, discovery 0x18, next turn 0x64, distance 0x68.

The service's code range, `SERVICE_TEXT_START`/`END` (0x8000-0x987dc), is right for all
eight: its code (`.text`) ends between 0x7acf8 and 0x7b678.

For the lanes, addresses in `libNmeAndroidAuto.so`, in the table in `nmelib.c`:

| | 42.01.72.32 | both 42.03 | all five 44.x |
|---|---|---|---|
| `version1` | 0x61754 | 0x617c8 | 0x61b74 |
| `version2` | 0x6180c | 0x61880 | 0x61c2c |
| `dispatch` | 0x6c48c | 0x6c500 | 0x6c8ac |
| `slot` | 0x17919c | 0x17921c | 0x171a54 |
| `unexpected` | 0x6b87c | 0x6b8f0 | 0x6bc9c |
| `route` | 0x6b908 | 0x6b97c | 0x6bd28 |

The whole functions are the same in all eight, apart from the addresses inside them. Run on a
NAC only with 42.01.72.32.

### Quieting TomTom, and the speed limit

Source: `nac/apps/appserver/src/navmute.c`, `navmute.h`.
Notes: [SPEED_LIMIT_PLAN.md](../development/SPEED_LIMIT_PLAN.md).

In `libAfwNavExport.so.1.0.0`, offsets from where the library is loaded:

| Function | Offset | The word changed |
|---|---|---|
| `InfoNavMsg::send` (0x169) | 0x16898 | + 0x28 |
| `NavNomRueMsg::send` (street, 0x229) | 0x0e6f0 | + 0x28 |
| `NavZoomMsg::send` (pop-up) | 0x0db8c | + 0x28 |
| `NavLaneMsg::send` (lanes) | 0x102b8 | + 0x28 |
| `InfoNav2Msg::setAdvisedSpeed` (0x1E9) | 0x17028 | 0x17040 |

All five, and every word checked around them, are the same in seven of the eight firmwares,
although the files differ. Run on a NAC only with 42.01.72.32.

**44.02.13.12** has the same functions a little lower, and the call's word differs because
its distance changed. It has its own line in `navmute_libs`:

| Function | Offset | The word at + 0x28 |
|---|---|---|
| `InfoNavMsg::send` | 0x1688c | 0xebffbd27 |
| `NavNomRueMsg::send` | 0x0e6e8 | 0xebffdd90 |
| `NavZoomMsg::send` | 0x0db88 | 0xebffe068 |
| `NavLaneMsg::send` | 0x102b0 | 0xebffd69e |
| `InfoNav2Msg::setAdvisedSpeed` | 0x1701c | the word changed is at 0x17034, same value |

### Wireless Android Auto

Source: `nac/apps/aawifi/src/hook.c`, `run_patch_spp()` in `aawifi.c`,
`nac/apps/aawifi/start.d/66-aawifi.sh`. Notes: [AA_WIRELESS.md](AA_WIRELESS.md).

- `NmeUSBLibAOAP::LaunchAOA` is replaced by name. The USB library object's function table,
  slots 0x3c-0xa0 (bulk transfer 0x70, read 0x74, close 0x3c), has no name and isn't
  checked when it runs. The whole table is the same in all eight firmwares.
- `libbt-spp.so.1.0`, offsets in the file:

| | 42.01.72.32 | 44.06.44.22 | the other six |
|---|---|---|---|
| Size | 127044 | 127044 | 127140 |
| Service UUID (16 bytes) | 0x19efe | 0x19f1e | 0x19f1e |
| Port name `PSA` | 0x1d3a8 | 0x1d3c8 | 0x1d3c8 |
| Connect gate | none | 0xe440 | 0xe440 |

`nac-aawifi patch-spp` has these in its table `spp_libs`, with the file's SHA-256 before and
after the patch. It only writes the copy when both are right, and the script goes by its
answer. 44.06.44.22's file has not been run on a NAC.

The connect gate is the one place the script can't judge in a new file: 42.01.72.32 has none.
When it finds none, look at the file's `CSR_BT_SPP_CONNECT_IND` handler (the notes in
`aawifi.c`) before adding a line with 0.

### Display signal numbers

`SensorFramework` isn't changed, but our programs send signals to it by number, and the
numbers follow its signal table. There are three tables in the eight firmwares. They don't
follow the version number: 44.02.16.52 and 44.06.44.22 have the 42.x one.

| What we send | Frame | 42.x, 44.02.16.52, 44.06.44.22 | 44.02.13.12 | 44.07.05.22, 44.07.33.32 |
|---|---|---|---|---|
| Turn: arrow, distance and the rest | 0x169 | 90-99 | **91-100** | **91-100** |
| Speed limit (`VITESSE_CONSEIL`) | 0x1E9 | 154 | **155** | **155** |
| Lanes, street, pop-up | 0x229 | 919, 943, 946 | 933, 957, 960 (+14) | 934, 958, 961 (+15) |
| Media text's frame | 0x328 | 1055-1084 | 1069-1098 (+14) | 1070-1099 (+15) |

The newer tables have a frame 0x0DB that the others don't; its signal got number 21, and
every later signal moved up by one. More were added further on, which makes 14 and 15.

The App service has these in one table, `nac/apps/appserver/src/sigmap.c`, and picks the
line by the version in `/etc/os-release`. `cluster.c` and `speedlimit.h` name the signals by
their 42.01.72.32 numbers. `tools/firmware_tables.py` gets the numbers from
`tools/signal_numbers.py`, which stops with an error when the frames look different from
the ones our apps know. A firmware without a line uses `CLUSTER_OFFSET` from
`etc/aanav.conf` (0 unless set) for the signals from 900 up, and one more for the lower ones
when that is above 0.

Until 2026-12-17 the turn and the speed limit went out one too low on 44.02.13.12 and both
44.07. The corrected numbers are read from the files; not tried on a NAC yet.

How to read the table from a file: frames below 0x2A2 are 12-byte records
`<u16 frame, u16 flags, u32 0, u32 address>` (0x46da0 in 42.01.72.32's file, 0x47260 in
44.07.05.22's). Each address, less 0x8000, is the place of that frame's list of 6-byte
records `<u8 width, u8 bit, u16 signal, u16 4>`. The blocks from 900 up are described in
SENSOR_INJECT_44.md.

## Used, not patched

These can also differ in another firmware. Nothing is changed in them:

| What | Used by |
|---|---|
| `/dev/input/event0` (`lvds_ts.ko`), `/dev/vuc_sim` (`ntw.ko`) | Swipe volume |
| `/dev/vuc_spy` | App service (car data) |
| `/usr/lib/libpersistence_client_library.so.7` | `nac-urlpsa` (start page) |
| `com.contiautomotive.sensor` (`SensorFramework`) | Turns, Speed limits (GPS and sending) |
| `com.contiautomotive.AAPService`, `Bluetooth.MgrService`, `Serial.Manager`, `TelephonyService` | Wireless, App service |
| `org.genivi.navigationcore`, `com.tomtom.mapdataaccess` | Speed limits (TomTom's limit and position) |
| `/usr/bin/WebBrowser` (`conn.brw.Browser1000000`) and `com.ovip.hmi.PortalBrowserService` | Opening pages, the update screen |
| `oip-pi-androidauto`, `ovip-sys-connsrv-androidauto`, `ovip-sys-hmi-uifwkappprocess`, `bluetooth`, `wifi` (systemd services) | Full screen, Turns, Wireless |

## Changed on the NAC's storage

The patches above are in memory or mounted over the files, and a restart without our
scripts removes them. Only these change stored files outside our own folder
`/Data/mnt-wt/custom`:

- `/etc/systemd/system/nac-custom.service` and its link in `lazy.target.wants`: added, starts
  our scripts.
- `/Data/mnt-wt/ssh`: the SSH server, added.
- `/Data/mnt-wt/ovip-sys-brw-webbrowser/userdata/brw/uid0bcid0/settings.ini`: the browser's
  settings, edited by the manager when asked. The App service sets `errorPageEnabled`
  back to `false`.

## Checksums

First 16 digits of the SHA-256, to recognise a file:

| File | 42.01.72.32 | 42.03.31.32 | 42.03.33.42 | 44.02.13.12 | 44.02.16.52 | 44.06.44.22 | 44.07.05.22 | 44.07.33.32 |
|---|---|---|---|---|---|---|---|---|
| `libAAutoHMILib.so.1.0.0` | `b7d3a29c64d4fb2a` | `ab2ac924ea397347` | `3dee14d35b2acc8d` | `0b02b6605764d9ca` | `0c3287ad6ff23006` | `9202daf5854c19a1` | `4b7533e83e2c3028` | `729c8f66ad835ce6` |
| `libAndroidAutoAppLogic.so` | `e2f51a08dc617cf0` | `ed59e3bb597708e0` | `9f7145504a4095ad` | `32721f93e23ab580` | `dafe414ce6826e46` | `b19f49e2b51245ab` | `d4acb1dca169adf5` | `7d4cbfb944f2da83` |
| `conn_AndroidAutoProjection.out` | `50a5b763f7b96cf9` | `e8659517c02b9bb5` | `c3857ac22a7d40bb` | `c2b2fcd6acad4f06` | `d19e575d9bee00c7` | `925f8b7031868ecd` | `cc32651e803a1b8a` | `a9d276efb4e23d63` |
| `libNmeAndroidAuto.so` | `3efadc7777bcc40f` | `f41178e1a4024ef2` | `f41178e1a4024ef2` | `d4d0aaf2519b4f7d` | `0a529f94e3dabc69` | `0a529f94e3dabc69` | `d4d0aaf2519b4f7d` | `d4d0aaf2519b4f7d` |
| `libNmeSDK.so` | `d5fd3bd386c4a428` | `dc3472d192cfcf8f` | `423e8234b185af44` | `f5850ae87adea992` | `da7fd18bd8da7a1e` | `d58c5fed1e8c2ada` | `6d2594e7830c48ba` | `e512a1dad3f59d6a` |
| `libNmeBaseClasses.so` | `c2217f3765210bce` | `7b913f1aebaa389f` | `2f439189b6f15145` | `240667c3091274f0` | `25d9f3d68515a08c` | `535230c7cabf8758` | `60c42666846d186f` | `2a725bdcca60b5c6` |
| `libbt-spp.so.1.0` | `0a18694f26a4e3e4` | `8003855095e3a8af` | `8003855095e3a8af` | `8003855095e3a8af` | `8003855095e3a8af` | `0b92d3d2dd55d50c` | `8003855095e3a8af` | `8003855095e3a8af` |
| `libAfwNavExport.so.1.0.0` | `cbc0403eed0415de` | `4b8dc00214c4f432` | `f3d87138ca49d782` | `1074fd70c811267e` | `7c19692b19c6ecfb` | `80447e1faf6d121a` | `8926f0bc16982789` | `c0e8d90b69179f82` |
| `SensorFramework` | `711865a356324dc7` | `8d44a26ccd2cc164` | `bf3297888276f400` | `ce4b9ff31b4aad21` | `8966f07e0137016f` | `82568c1381adf0b8` | `562e2173ab5602e2` | `52ff73ca71e27b9c` |
| `LWHDScreenUILogicZ5.qml` | `669a764529f436b5` | `669a764529f436b5` | `669a764529f436b5` | `669a764529f436b5` | `669a764529f436b5` | `669a764529f436b5` | `669a764529f436b5` | `669a764529f436b5` |
| `RWHDScreenUILogicZ5.qml` | `f9a928324eb9e3fc` | `f9a928324eb9e3fc` | `f9a928324eb9e3fc` | `f9a928324eb9e3fc` | `f9a928324eb9e3fc` | `f9a928324eb9e3fc` | `f9a928324eb9e3fc` | `f9a928324eb9e3fc` |
