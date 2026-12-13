# PSA NAC Toolbox

Apps and tools for the **NAC** head unit in Peugeot, Citroën, DS and Opel cars (PSA /
Stellantis): wireless and full-screen Android Auto, volume by swipe, remote view of the
screen, SSH, firmware backup and more.

You can connect to a jailbroken NAC over its UART console, or over a WebSocket relay or SSH once it's set up.

You have several methods to jailbreak the NAC:

* [open-my-nac](https://github.com/ludwig-v/open-my-nac) by ludwig-v
* [NAC shell bridge](https://github.com/morcibacsi/nac-shell-bridge) which creates a WebSocket relay to the shell on the NAC
* [RP2040 based uart gadget](https://github.com/morcibacsi/nac-uart-gadget-rp2040) which creates a passwordless root on the UART on the NAC

![Android Auto with Google Maps across the full width of a NAC's screen, on a test bench](images/android-auto-fullscreen.jpg)

It has two parts:

- **Apps that run on the NAC.** They start at boot, each has its own on/off switch, and
  they can be updated from a USB stick.
- **The NAC manager**, a terminal program for a Windows PC. It sets the NAC up over its UART
  (serial) console, then works over SSH.

> NAC here is the car's infotainment unit (made by Continental), not network access control.

## Apps for the NAC

| App | What it does | Firmware |
|---|---|---|
| **Wireless Android Auto** | Android Auto without the cable, over the NAC's own Wi-Fi hotspot ([notes](nac-uart-manager/nac_src/AA_WIRELESS.md)) | 42.01.72.32, 44.07.05.22 |
| **Android Auto full screen** | Uses the whole 1920x720 screen instead of a window in the middle ([notes](nac-uart-manager/nac_src/AA_FULLSCREEN.md)) | 42.01.72.32 only |
| **Android Auto turns** | Receives the next turn from Android Auto and can show it on the car's displays ([notes](nac-uart-manager/nac_src/ANDROID_AUTO.md)) | 42.01.72.32; 44.07.05.22 needs a display offset setting |
| **Swipe volume** | Drag along the top bar of the screen to change the volume | 42.01.72.32 |
| **App service** | Serves the web app of a separate VAN/CAN bridge project, and the NAC settings page, from the NAC itself ([notes](nac-uart-manager/WEBAPP_ROADMAP.md)) | 42.01.72.32 |
| **USB updater** | Installs, updates and removes the apps from a FAT32 USB stick ([guide](nac-uart-manager/USB_UPDATES.md)) | 42.01.72.32 |

The firmware column shows what each app was made for or tried on, on a bench NAC. On
other versions, expect that something may not work.

## Tools on the PC

![The manager's Dashboard, connected to a NAC over SSH, with its firmware version and device details](images/dashboard.png)

- **SSH** on the NAC, once or at every boot
- **Live view:** the NAC's screen in your browser, with remote touch
- **Screenshots** of the NAC's displays
- **Firmware backup** to the PC or a USB drive, with SHA-256 checks
- **Monitor:** CPU, memory, network, Wi-Fi and processes
- **CAN and ELM327:** watch the CAN messages the NAC receives, and use a Bluetooth ELM327
  adapter paired with the NAC
- **Files, firewall, services and browser** on the NAC

The [manager's README](nac-uart-manager/README.md) describes them all.

The **live view**, with the NAC's screen in a browser. Clicks and drags on it are touches on the NAC:

![The live view page in a browser, showing the NAC's Connectivity screen](images/browser-live-view.png)

The **Monitor** tab, with the NAC's load, Wi-Fi signal, free space and processes:

![The Monitor tab, showing CPU, memory, network, filesystems and the process list](images/monitor.png)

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
cd nac-uart-manager
pip install -e .
python -m nac_manager
```

1. Connect to the NAC's serial port on the **Dashboard**.
2. In **Tasks → Connect**, run **Set up SSH access**. Tick **Keep after reboot** if you want
   to install apps: they need it to start at boot.
3. Run **Back up firmware**.
4. Install the apps you want from **Tasks → Apps & updates**. Each one's switch is in its
   settings there.

![The Tasks tab, with the apps and their versions under Apps & updates](images/tasks.png)

If the manager can't be used, SSH can also be [set up by hand](docs/manual-ssh/README.md).

## What's in the repo

| Folder | |
|---|---|
| [`nac-uart-manager/`](nac-uart-manager/README.md) | The manager, and the apps it installs |
| [`nac-uart-manager/nac_src/`](nac-uart-manager/nac_src/BUILD.md) | C sources of the programs for the NAC, how to build them, and research notes |
| [`nac-uart-manager/can_table/`](nac-uart-manager/can_table/README.md) | Table of the AEE2010 CAN frames the NAC sees |
| [`docs/manual-ssh/`](docs/manual-ssh/README.md) | Setting up SSH without the manager |

[CAN.md](CAN.md) describes how CAN messages reach the NAC's own programs.

The project started as a manager for the NAC's UART console, which is why the folder is
still called `nac-uart-manager`.

This project is not affiliated with or endorsed by Stellantis, its brands or Continental.


## Notice

:warning: The software is provided "as is", without warranty of any kind. Use it at your own risk.

SERIOUSLY, YOU CAN DAMAGE YOUR HEAD UNIT IF YOU DON'T KNOW WHAT YOU'RE DOING. I HAVE WARNED YOU.