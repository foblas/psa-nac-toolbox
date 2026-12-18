# The NAC page on your phone

The NAC settings page (the **NAC** button in the bridge app) also opens in a
phone's browser. You get the same page as on the NAC's screen, with the same
settings. This works when the NAC is connected to the bridge's Wi-Fi.

## Setting it up once

1. **Switch it on.** On the NAC's screen, open the NAC page, select
   **App service** and switch on **Open this page from a phone on the bridge's
   Wi-Fi**. It's off by default.
2. **Connect the phone** to the bridge's Wi-Fi.
3. **Open `http://<bridge>/nac`** in the phone's browser. On the bridge's own
   network that is `http://192.168.100.1/nac`. **Bookmark this address**, not
   the one the browser shows afterwards: the bridge forwards you to the NAC's
   current address, which can change.

If Android asks whether to stay connected to a network without internet,
answer **Stay connected**. Otherwise the phone may try the page over mobile
data and not find it.

## Downloading the logs

On the phone, **Logs** has a **Download logs** button above "Copy logs to USB".
It saves one ZIP file, `nac-logs_<date>_<time>.zip`, with the same files as a
copy to a USB drive (see "Copying the logs to a USB drive" in the
[USB guide](USB_UPDATES.md)). It isn't compressed, so it can take a while over
Wi-Fi. Most logs are lost when the NAC restarts, so download them before that.

## What you see

- **The NAC page.** The bridge forwards the phone to `http://<NAC>:18303/`,
  where the App service serves the page.
- **"Waiting for the NAC..."** The bridge hasn't heard from the NAC yet. The
  App service connects to the bridge about a minute after the NAC starts, and
  then every 5 minutes. The page tries again by itself every 5 seconds.
- **"Phone access to the NAC page is off".** Switch it on as in step 1.

## Requirements

- The App service from this release or later, and a bridge firmware with
  `/nac` (PSA VAN-CAN bridge, December 2026 or later).
- The NAC connected to the bridge's Wi-Fi as a client. The page isn't offered
  on the NAC's own hotspot.

## Security

There is no extra password. Anyone connected to the bridge's Wi-Fi can open
the page and change the settings while phone access is on. The bridge's Wi-Fi
password protects it, so keep that password private. Switch phone access off
when you don't need it.
