# NAC https probe

Can a stock NAC keep a web app itself, served over https? See IDEAS.md idea
18 for why this matters (a `data:` start page gets no storage, and
`System.Settings` is capped at 20 KiB).

**Results (bench NAC, firmware 42.01.72.32). See IDEAS.md idea 18.**
- **https: no.** "SSL handshake failed" with stock settings, with SSL errors
  accepted, and for other public https sites too (2026-11-17).
- **file: (USB stick): yes.** Served from a stick (and from `/tmp`) the page
  gets localStorage, WebSQL, the native bridges and the `ws://` bridge link,
  with the stock browser settings (2026-11-17/18). All `file:` pages share
  one internal, persistent storage origin (~5 MB), so an app can be installed
  into internal storage and read back by any later `file:` page. Open
  problem: a permanent internal entry page without root.

## Hosting

Put `index.html` and `nac.appcache` in one folder of an https site (e.g.
GitHub Pages, which serves `.appcache` as `text/cache-manifest`). Open
`https://<site>/<folder>/` in a desktop browser first: the page should show
"localStorage works".

Query parameters: `?ws=ws://192.168.100.15/?api=1` (the bridge's app API;
`off` to skip), `?big=2048` (KiB of localStorage to try; `0` to skip).

## What each row answers

| Row | Question |
|---|---|
| origin | Did the page load at all over https (certificate accepted)? |
| System.Settings | Do the native bridges exist on an https page too? |
| localStorage | Does it work, and does the load counter go up across reloads and reboots? |
| localStorage size | How much fits (the profile's quota is 5 MB) |
| WebSQL | Does it work (counter as well)? |
| AppCache | `cached` on the first load, `noupdate` later: the page is kept and can start offline |
| ws:// bridge | Can an https page reach the bridge over plain `ws://` (mixed content)? |

## Testing on the bench NAC with stock browser settings

The bench's user settings
(`/Data/mnt-wt/ovip-sys-brw-webbrowser/userdata/brw/uid0bcid0/settings.ini`)
are not stock: `http` is allowed, `sslErrorHandling=1` (ignore SSL errors)
and the PSA CA is imported. For a fair test:

1. Back up `settings.ini`, then set the stock values:
   `enabledOnlyProtocols="https;data;ws;wss;tel;geo;file;about"`,
   `sslErrorHandling=0`, `importCertificates=` (as in `settings.ini.orig`).
2. Restart the browser (Tasks → Restart the browser).
3. Open the page (Browser → open a URL), screenshot. If it doesn't load:
   the certificate was rejected (expected with no system CAs).
4. Reload; reboot the NAC and open it again (counters, AppCache).
5. Offline start: block the NAC's internet (Firewall tab) and open it again.
6. Put the backed-up `settings.ini` back and restart the browser.
