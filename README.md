# PSA NAC Toolbox

Apps and tools for the **NAC** head unit in Peugeot, Citroën, DS and Opel cars (PSA /
Stellantis): wireless and full-screen Android Auto, volume by swipe, remote view of the
screen, SSH, firmware backup and more.

You can connect to a jailbroken NAC over its UART console, or over a WebSocket relay or SSH once it's set up.

You have several methods to jailbreak the NAC:

* [open-my-nac](https://github.com/ludwig-v/open-my-nac) by ludwig-v
* [NAC shell bridge](https://github.com/morcibacsi/nac-shell-bridge) which creates a WebSocket relay to the shell on the NAC
* [RP2040 based uart gadget](https://github.com/morcibacsi/nac-uart-gadget-rp2040) which creates a passwordless root on the UART on the NAC

![Android Auto with Google Maps across the full width of a NAC's screen, on a test bench](docs/images/android-auto-fullscreen.jpg)

It has two parts:

- **Apps that run on the NAC.** They start at boot, each has its own on/off switch, and
  they can be updated from a USB stick.
- **The NAC manager**, a terminal program for a Windows PC. It sets the NAC up over its UART
  (serial) console, then works over SSH.

> NAC here is the car's infotainment unit (made by Continental), not network access control.

## Apps for the NAC

| App | What it does |
|---|---|
| **Wireless Android Auto** | Android Auto without the cable, over the NAC's own Wi-Fi hotspot ([notes](docs/research/AA_WIRELESS.md)) |
| **Android Auto full screen** | Uses the whole 1920x720 screen instead of a window in the middle ([notes](docs/research/AA_FULLSCREEN.md)) |
| **Android Auto turns** | Receives the next turn from Android Auto and can show it on the display in the instrument cluster, if that supports it ([notes](docs/research/ANDROID_AUTO.md)) |
| **Swipe volume** | Drag along the top bar of the screen to change the volume |
| **Speed limits** | Sends the speed limit from OpenStreetMap instead of the old TomTom map; you make and renew the map yourself ([guide](docs/guides/SPEED_LIMITS.md)) |
| **App service** | Serves the web app of a separate VAN/CAN bridge project, and the NAC settings page, from the NAC itself ([notes](docs/development/WEBAPP_ROADMAP.md)); the settings page can also open on a phone ([guide](docs/guides/NAC_PAGE_ON_PHONE.md)) |
| **USB updater** | Installs, updates and removes the apps from a FAT32 USB stick ([guide](docs/guides/USB_UPDATES.md)) |

![The next turn from Google Maps on the instrument cluster: the lane to take, the distance to the turn, the distance left and the arrival time, next to Android Auto on the NAC's screen](docs/images/android-auto-turns.jpg)

*Android Auto turns in the car.*

The turns show on the **MATT**, the display in the instrument cluster, and the car's MATT has to
support them. What it draws depends on the type: one MATT we tried shows the turns but no lanes.

### Which firmware they work on

| App | 42.01.<br>72.32 | 42.03.<br>31.32 | 42.03.<br>33.42 | 44.02.<br>13.12 | 44.02.<br>16.52 | 44.06.<br>44.22 | 44.07.<br>05.22 | 44.07.<br>33.32 |
|---|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|
| Wireless Android Auto | ✅ | 🟡 | 🟡 | 🟡 | 🟡 | 🟡 | ✅ | 🟡 |
| Android Auto full screen | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| Android Auto turns | ✅ | 🟡 | 🟡 | 🟡 | 🟡 | 🟡 | 🟡¹ | 🟡 |
| Swipe volume | ✅ | 🟡 | 🟡 | 🟡 | 🟡 | 🟡 | 🟡 | 🟡 |
| Speed limits | 🟡² | 🟡 | 🟡 | 🟡 | 🟡 | 🟡 | 🟡 | 🟡 |
| App service | ✅ | 🟡 | 🟡 | 🟡 | 🟡 | 🟡 | 🟡 | 🟡 |
| USB updater | ✅ | 🟡 | 🟡 | 🟡 | 🟡 | 🟡 | 🟡 | 🟡 |

✅ tried on a NAC · 🟡 should work, not tried · ❌ doesn't work yet, stays off

¹ Receiving the turns was tried; showing them on the car's displays, and the lanes, were not.<br>
² Not tried with real GPS yet.

🟡 means that nothing in that firmware's files speaks against it, but nobody has run the app
there. This is least certain for Swipe volume: the touch and button drivers it uses differ
between firmwares, and only their presence was checked. 🟡 needs release 21 or newer: older ones lack the changes for the
other firmwares. An app that changes the NAC's own programs in memory checks them first, and
leaves them alone when they differ. Your NAC's version is on the manager's Dashboard. If you
try an app on a 🟡 firmware, please open an issue and say how it went.

Details, and what a firmware that isn't listed needs: [FIRMWARE_FILES.md](docs/research/FIRMWARE_FILES.md).

You can switch the apps on and change their settings on the car's screen, on the **NAC Toolbox**
page. The App service provides it, and it opens from the bridge's web app.
Although this requires you to replace the URL_PSA via telecoding in zone 0110 to: ```file:///Data/mnt-wt/custom/share/appserver/nac-page.html```

![The NAC Toolbox page on the NAC's screen, with tiles for Android Auto, Navigation, Swipe volume, USB updates, Logs and App service](docs/images/nac-toolbox-settings.png)

## Tools on the PC

![The manager's Dashboard, connected to a NAC over SSH, with its firmware version and device details](docs/images/dashboard.png)

- **SSH** on the NAC, once or at every boot
- **Live view:** the NAC's screen in your browser, with remote touch
- **Screenshots** of the NAC's displays
- **Firmware backup** to the PC or a USB drive, with SHA-256 checks
- **Monitor:** CPU, memory, network, Wi-Fi and processes
- **CAN and ELM327:** watch the CAN messages the NAC receives, and use a Bluetooth ELM327
  adapter paired with the NAC
- **Files, firewall, services and browser** on the NAC

The [manager's README](manager/README.md) describes them all.

The **live view**, with the NAC's screen in a browser. Clicks and drags on it are touches on the NAC:

![The live view page in a browser, showing the NAC's Connectivity screen](docs/images/browser-live-view.png)

The **Monitor** tab, with the NAC's load, Wi-Fi signal, free space and processes:

![The Monitor tab, showing CPU, memory, network, filesystems and the process list](docs/images/monitor.png)

## Before you start

- **You need access to the NAC's UART console** for the first setup. Once SSH is set to
  start at every boot, the cable is no longer needed.
- **You can damage your head unit.** You do this at your own risk. Make a firmware backup
  before you install anything.
- **SSH has no password.** The bundled server lets `root` in with a blank password, and with
  *Keep after reboot* the port is open to any address by default. Use it only on a network
  you trust.
- **The USB updater trusts the stick.** Anyone who can plug one into the car can install
  programs on the NAC.

## Getting started

You need Windows and Python 3.11 or newer.

```powershell
cd manager
pip install -e .
python -m nac_manager
```

1. Connect to the NAC's serial port on the **Dashboard**.
2. In **Tasks → Connect**, run **Set up SSH access**. Tick **Keep after reboot** if you want
   to install apps: they need it to start at boot.
3. Run **Back up firmware**.
4. Install the apps you want from **Tasks → Apps & updates**. Each one's switch is in its
   settings there.

![The Tasks tab, with the apps and their versions under Apps & updates](docs/images/tasks.png)

If the manager can't be used, SSH can also be [set up by hand](docs/manual-ssh/README.md).

## What's in the repo

| Folder | |
|---|---|
| [`manager/`](manager/README.md) | Windows application, device communication and tests |
| [`nac/apps/`](nac/apps) | Each app's code, scripts, settings and USB file list |
| [`nac/webapp/`](nac/webapp/README.md) | Settings page served by the NAC |
| [`nac/`](nac/BUILD.md) | System files, standalone tools, common C code and prebuilt ARM programs |
| [`tools/`](tools) | PC build, packaging and bench utilities |
| [`can_table/`](can_table/README.md) | Table of the AEE2010 CAN frames the NAC sees |
| [`docs/research/`](docs/research) | Firmware notes and experiments |
| [`docs/development/`](docs/development) | Development plans and environment notes |
| [`docs/manual-ssh/`](docs/manual-ssh/README.md) | Setting up SSH without the manager |

[CAN.md](docs/research/CAN.md) describes how CAN messages reach the NAC's own programs.
[FIRMWARE_FILES.md](docs/research/FIRMWARE_FILES.md) lists the firmware files the apps patch, for
supporting other firmware versions.

## Building and testing

Run these commands from the repository root with Python 3.11 or newer.

```powershell
python -m pip install -e "./manager[dev]"
python -m pytest
python nac/nac_payload.py
python tools/make_usb_update.py --list
```

`python tools/build_exe.py` makes the manager for Windows without Python:
`dist/nac-manager-<version>.zip`, with `nac-manager.exe` and the files for the NAC in the
`payload` folder next to it. Unpack the whole zip and start the .exe. The folder must stay next
to it, and the manager keeps its backups, screenshots and `config.toml` there too.
`python tools/make_release.py <number>` makes that and the apps as one release; see
[RELEASES.md](docs/development/RELEASES.md).

The manager and [USB builder](docs/guides/USB_UPDATES.md) assemble `payload/`
automatically. It mirrors the NAC filesystem and is safe to regenerate. Edit
the inputs under `nac/`. The checkout includes the [ARM programs](nac/BUILD.md)
and [built settings page](nac/webapp/README.md), so installing apps requires
neither a cross-compiler nor Node.js.

If upgrading an old checkout, reinstall the editable manager from its new
location. Keep local settings and history in `manager/`. Close the manager
before moving an existing `config.toml`, `nac_journal.db*`, backups, screenshots
and relay logs from `nac-uart-manager/`. USB releases now go in the root `dist/`.

This project is not affiliated with or endorsed by Stellantis, its brands or Continental.


## Notice

:warning: The software is provided "as is", without warranty of any kind. Use it at your own risk.

SERIOUSLY, YOU CAN DAMAGE YOUR HEAD UNIT IF YOU DON'T KNOW WHAT YOU'RE DOING. I HAVE WARNED YOU.
