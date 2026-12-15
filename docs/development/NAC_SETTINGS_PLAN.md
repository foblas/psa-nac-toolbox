# A settings page for the NAC's apps, on the NAC

A plan written on 2026-12-02, to be built in a later session. Goal: change
the settings of the apps we put on the NAC (Swipe volume, the App service,
and whatever comes next) on the NAC's own screen, without SSH, the manager
or a PC. Related to [USB_UPDATE_PLAN.md](USB_UPDATE_PLAN.md): USB updates
install the apps, this page sets them up, and it shows what the updater
installed.

## What the user does

1. Open Connected Apps as usual. The bridge's web app starts.
2. On its Home, tap **NAC** (a button in the header, next to "Reload app").
   It is only there when the NAC has the App service (nac-appserver) with
   this page.
3. The NAC's page opens over the web app: the installed apps with their
   versions and whether they run, and each app's settings as switches,
   sliders and choices. A change takes effect at once.
4. Tap **Back**: the bridge's web app is there again, as it was left.

## What exists already

- **The web app runs from a `data:` page.** `URL_PSA` is a `data:` bootstrap
  (`docs/research/BROWSER_SECURITY_RESEARCH.md`), so the app's origin is `null`.
  Loader v4 gets `bootloader.js` and the bundle over
  `ws://127.0.0.1:18300` from nac-appserver, or from the bridge.
- **nac-appserver accepts only `Origin: null`** (and, since 2026-12-14,
  `file://`, for the loader below) and already answers requests
  that never reach the bridge: `media.json`, `mediaart.json`,
  `navigation.json`, `navturn.json`, `canframes.json` (requests like
  `{"GET", "media.json"}` on the `?api=1` socket). Those keep working when
  the bridge is offline, and the app's Home keeps Dashboard and Multimedia
  usable then (WEBAPP_ROADMAP.md, Phase 5).
- **The settings today:**
  - `etc/topswipe.conf`: `KEY=value` lines with comments, re-read on
    `kill -HUP` (no restart). Written by the manager's "Swipe volume:
    settings" Task, or by hand.
  - `etc/elm327.conf`: `websocket=<port>` (read by `60-appserver.sh` at start,
    which also opens that port in the firewall), the paired adapter's address
    (written by nac-appserver itself) and a PIN.
- **What USB updates leave behind:** `apps/<app>/VERSION` and `FILES`, and
  `update.log`.
- **The bridge's web app** (bridge repo, `webapp/app/`) is a Preact 10 SPA:
  - **Build:** webpack and Babel to one ES5 file (`dist/app.js`, about
    233 KB of the 256 KiB limit). The settings are `target: ['web', 'es5']`,
    `preset-env` for `ie: 9` with `loose`, JSX as `h()`, and terser with
    `ecma: 5` and `ascii_only`.
  - **Bundle checks:** `check-bundle.cjs` checks that the bundle is one file
    that parses as ES5, has no `XMLHttpRequest`/`fetch` and no source map,
    and fits the size limit.
  - **Shared look:** a frame with a top bar and Back
    (`components/ui.jsx`: `Frame`, `Row`, `Switch`, `Segments`, `Choice`,
    `Stepper`, `Button`, ...), a tap-rail scroller (`Scroller.jsx`), and
    the brand and ambience accent colours (`theme.js`, from
    `Device.GetCarBrand()` and `Device.GetHMITheme()`).
  - **Requests:** each goes on a short-lived `<endpoint>?api=1` socket as
    `{method, path, data}`, answered by `{ok, data}` or `{ok, error}`
    (`setup/socketBridge.js`).
  - **Rules for the NAC's QtWebKit 5.5** (`webapp/NAC_DEVELOPMENT_NOTES.md`;
    in this repo, with bench measurements: [docs/research/NAC_BROWSER.md](../research/NAC_BROWSER.md)):
    - ES5, with no Promise, Map, Set or Symbol;
    - `-webkit-` prefixes for transforms and animations;
    - taps only, no swipe scrolling, so overflowing content gets tap
      rails;
    - 44 px controls;
    - no text inputs where avoidable, because the virtual keyboard takes
      the whole screen and stops the app's events.

## Where the page lives: on the NAC, as its own Preact SPA

The page belongs to the NAC, not to the bridge's web app:

- **The bridge's web app doesn't grow.** It gets only a button and the few
  lines that open the page (below), once.
- **The page lives in this repo** and changes with the NAC's apps and
  nac-appserver's API: `nac/webapp/`, a Preact SPA built
  the same way as the bridge's app (below).
- **It is a separate file on the NAC:** `share/appserver/nac-page.js`,
  shipped in the App service's USB package next to `bin/nac-appserver` (and
  copied by the manager's App service install). nac-appserver reads it from
  disk when asked, so a new page needs no new program. During development,
  copying the file over and tapping NAC again shows the change.
- **The page and the program can't drift apart unnoticed:** a stick or the
  manager installs both together, and the page checks nac-appserver's API
  version first (`nacpage.json`, below). If they don't match, the page shows
  "update the App service" instead of controls that might not work.
- **It works on NACs without a bridge** (a factory NAC with the App
  service), as long as the web app came from nac-appserver's local copy.

## The page: `nac/webapp/`

- **Same toolchain and checks as the bridge's app:** Preact 10, webpack,
  Babel with the same ES5 settings, terser `ecma: 5`, `ascii_only`. A
  `check-page.cjs` runs the same checks as `check-bundle.cjs`, plus two more:
  - the text `</script` must not appear, because the page is written into
    the iframe inside a `<script>` element;
  - a lower size limit, 128 KiB to start with.
  The output is one file, `dist/nac-page.js`, with its CSS inside, like
  `app.js`.
- **The same look:** copies of the bridge app's `components/ui.jsx`,
  `Scroller.jsx`, `theme.js` and the base styles, in `nac/webapp/src/shared/`,
  each with the bridge commit it was copied from. `npm run check-shared`
  compares them with a bridge checkout, if one is given, and lists what
  differs. Copies rather than imports, so this repo builds without the bridge
  checkout and the bridge can change its components without breaking the
  page.
- **The theme:** an iframe doesn't get the native objects (`Device`, `HMI`,
  `System`, `Car`: measured, see `docs/research/NAC_BROWSER.md`), so the web app
  passes its current palette when it opens the page (the `nac-open` message,
  below) and again when the driver changes the ambience
  (`{"type":"nac-theme","theme":...}`). Without one, the page uses the
  default blue.
- **Requests:** a copy of `socketBridge.js` pointed at
  `ws://127.0.0.1:18300`: the same `{method, path, data}` requests, to
  nac-appserver only.
- **Layout:** laid out for the documented 1280×620 app area (WHD). On the
  bench the page measured 1280×720, with the browser's back arrow and menu
  over the bottom-left corner (about x 15–160, y 620–700), so nothing goes
  in that corner. The shared
  `Frame`'s top bar holds Back. Apps are on the left, the chosen app's
  settings on the right (the bridge app's sidebar layout for screens 900 px
  and wider). No text fields: switches, segments, choices and steppers only.
- **Build and tests:** `npm run build` and `npm test` (jsdom, like the
  bridge's app tests), run on the PC. Node is needed only to build the page;
  the Python and C parts of this repo don't depend on it.
- **The package builder** (`tools/make_usb_update.py`) adds
  `share/appserver/nac-page.js` to the appserver package from
  `nac/webapp/dist/`. It refuses a page that is missing or older than its
  sources: `npm run build` writes the sources' hash next to the page, like
  `nac/manifest.json` does for the programs.

**Not** a page loaded from `http://127.0.0.1:...`: that would need an HTTP
server in nac-appserver, its WebSocket requests would carry a real origin
(refused today), and an `http://` page gets the browser's `System.*` objects,
which the research notes show are dangerous. The page stays in the web app's
`null`-origin world.

**Opened on its own (2026-12-14):** `share/appserver/nac-page.html`, installed
with the app service, is a small loader: it fetches the page over
`?nacpage=1` like the bridge app and writes it into a full-screen iframe; the
page's Back (`nac-close`) goes `history.back()`. Open it with Tasks → Browser:
open a URL, preset "NAC settings page", which is
`file:///Data/mnt-wt/custom/share/appserver/nac-page.html` (short enough for
the UART console too). This page runs in the `file:` origin, not `null`:
- The browser sends `Origin: file://` for every `file:` page (measured on the
  bench: `refused origin 'file://'`), so nac-appserver now accepts exactly
  that too. A `file:` page already has more than nac-appserver offers (it
  reads any file, calls `System.*`), so this opens nothing new, and `file:`
  pages come only from the NAC's own disk or a stick set as the start page.
- With the service started with `-o`, the whole page worked from the loader
  on the bench: 43,664 bytes in, the 6 apps listed, their settings shown.
- All `file:` pages share one localStorage with the stock portal
  (IDEAS.md): the page must never clear it.
- A self-contained setup page for the apps could start the same way later.

## Opening it and going back

In the bridge's web app (bridge repo, a small change done once):

1. **Is there a NAC page?** When Home opens, ask nac-appserver
   `GET nacpage.json`. If there's no answer or an error, show no button (a
   stock NAC, or an older nac-appserver). An answer,
   `{"ok":true,"data":{"title":"NAC","api":1,"size":...,"id":...}}`, shows
   the button. `id` is the first 32 hex digits of the page file's SHA-256,
   like the bundle's `bundleId`.
2. **Open:**
   - Fetch the page the way the loader fetches the app bundle: a
     `?nacpage=1` socket, `chunks-v1` metadata, then text messages of at
     most 8192 bytes, with resume by `offset` and `bundleId`. nac-appserver reuses
     its bundle code for this, reading `share/appserver/nac-page.js` instead
     of `www/app-bundle.json`.
   - Create a full-screen `<iframe>` over the app.
   - Write into it a minimal document: the viewport meta tag, then the page
     in a `<script>` element (`iframe.contentDocument.open/write/close`;
     `srcdoc` works too).
   - Post `{"type":"nac-open","theme":<palette>}` to it, and
     `{"type":"nac-theme","theme":<palette>}` whenever the ambience changes
     (`themeSet`) while it is open.
   - The iframe stays in the `null` origin, so its own requests to
     nac-appserver are accepted like the app's. Both checked on the bench,
     see below.
3. **Back:** the page's Back button sends
   `parent.postMessage("nac-close", "*")`, and the app removes the iframe.
   The app was never unloaded, so it is exactly as it was. If the page has
   no parent (opened some other way), Back does `location.reload()`, which
   runs the loader and brings the app back.

The page talks only to nac-appserver; it needs nothing from the bridge. The
bridge's side is about 60 lines (button, fetch, iframe, two messages). The
open and close messages and the `nacpage.json` reply are a small contract,
versioned by `api`.

## Settings described by the apps

Each app ships a description of its settings in `share/<app>/settings`.
The first one is Swipe volume's
(`payload/Data/mnt-wt/custom/share/topswipe/settings`, shortened here):

```
# Swipe volume: the settings the NAC settings page shows and may change.
title=Swipe volume
file=etc/topswipe.conf
apply=hup /tmp/nac-topswipe.pid
# KEY        TYPE  RANGE      DEFAULT  LABEL
ENABLED      bool  -          1        "Swipe volume on"
AXIS         enum  x|y        x        "Drag direction (x: left and right, y: up and down)"
ZONE_Y1      int   1..720     85       "Swipe area: bottom edge (pixels)"
STEP_PX      int   5..1000    80       "Movement per volume step (pixels)"
```

- **The format:**
  - `#` lines are comments.
  - `name=value` lines describe the whole app: `title` (shown on the page),
    `file` (the settings file, relative to `/Data/mnt-wt/custom`) and
    `apply` (below).
  - Every other line is one setting: key, type, range, default, and a label
    in double quotes, separated by spaces.
  - The types are `bool` (0 or 1, range `-`), `int` (range `LO..HI`,
    inclusive) and `enum` (range `a|b|...`).
  - The default is what the program uses when the key is missing from the
    settings file.
  - The ranges are the program's own. For Swipe volume,
    `tests/test_topswipe.py` checks that the description agrees with the
    manager's settings list, which another test checks against
    `gesture.c`.
- The page builds its controls from these, so a new app, or a new setting,
  needs no change to the page or to nac-appserver.
- The files are lines rather than JSON so that nac-appserver can read them
  in C without a JSON parser. `settings.json` hands them to the page as
  JSON shaped like the bridge's `setup/schema.json` (sections with fields and
  options), so the bridge app's way of drawing a settings form carries over.
- `apply=` says what makes a change take effect: `hup <pidfile>`,
  `restart <start.d script> [<start.d script>...]`, or `none` (read at the
  next start).
  - `restart` (written 2026-12-03, for wireless Android Auto): after a
    save, nac-appserver runs the scripts again, in order, the way the boot
    runs them. They run detached (`setsid sh`), with output in
    `/tmp/nac-custom/<name>.log`, stdin from `/dev/null`, and the D-Bus
    address set, since the scripts use `systemctl` and `dbus-send`. One
    thread runs them. A save during a run queues one more round after it,
    so rounds never overlap, and the last value always gets applied. The
    reply says `"applied":"restarting"`, and `settings.json` says
    `"apply":"restart"`. The page warns that changes may restart the app
    and reports that it is applying the saved change.
  - At most four scripts, each `start.d/<name>.sh`; anything else makes
    the description invalid.
- **Wireless Android Auto** (`share/aawifi/settings`) has the on/off
  switch `WIRELESS` and `CLIENT_OFF`, `IDLE`, `RESCUE` and `STUCK`, with
  `apply=restart start.d/65-aanav.sh start.d/66-aawifi.sh`: the same two
  scripts, in the same order, as the manager's apply. Switching it on or
  off restarts the Android Auto service and Bluetooth, so a connected phone
  or a call drops; the label says Bluetooth restarts. A change of the
  other keys only restarts the daemon (a wireless session drops). `SSID`
  and `PORT` stay with the manager's Task. `tests/test_aawifi.py` checks the
  description against the manager's settings and scripts.
- **Android Auto turns** (`share/aanav/settings`) exposes switches for the
  turn feed, requesting the feed from the phone, turn images, car displays,
  and street-name replacements. `65-aanav.sh` restarts Android Auto when the
  hook configuration changes. Edit individual `MAP` entries in the manager.
- **Where it goes:** not in `etc/`, because the updater keeps existing `etc/`
  files (the user's settings) and would never update a description there.
  A new folder `share/<app>/` that updates like `bin/`. The updater's
  `allowed_path` and the package builder need `share/` added, and the
  updater must be updated before the first package with `share/` goes out
  (an older updater refuses it as "not a NAC update file").

## The API in nac-appserver

On the existing `?api=1` socket, like `media.json`, as `{method, path, data}`:

- **`GET nacpage.json`:** `{"title":"NAC","api":1,"size":...,"id":...}` if
  `share/appserver/nac-page.js` exists, otherwise an error (no button).
- **`GET settings.json`:** for each app in `apps/`: its name, version,
  whether its programs run (as the updater checks: `/proc/<pid>/exe`), and,
  if it has a description, each setting with its type, range, label and
  current value. Plus the last lines of `update.log`.
- **`POST settings.json`, `data: {"app": ..., "key": ..., "value": ...}`:**
  - the key must be in the app's description, and the value must fit its
    type and range; anything else → `{"ok":false,"error":...}` and nothing
    written;
  - rewrite only that key's line in the `.conf` file, keeping comments and
    the other lines (append the key if it's missing), written to a
    temporary file and renamed, as the updater and the manager do;
  - apply it (`apply=`), then answer with the value now in the file.
- **`GET logs.json`, `POST logs.json`, `data: {"drive": ...}`** (2026-12-15):
  the USB drives, and copying the apps' logs to one of them in the background.
  The formats, what is copied and the lock shared with the USB updater are in
  `nac/apps/appserver/src/logcopy.h`. The page sends only a drive's ID from the
  list, never a path. Not tried on a NAC yet.
- The request needs a small strict JSON reader for these three strings. The
  existing handlers only look for substrings (`strstr`), which is enough for
  a GET, not for values that get written.

## Safety

- **Who can change settings:** any page in the NAC's browser can open
  `ws://127.0.0.1:18300`, as it can today for the other requests. So a
  request can only set a described key to a value in its range: no paths,
  no free text, no commands.
- **Settings that open the NAC up** (the ELM327 websocket port opens a
  firewall port; Bluetooth PINs) are shown but read-only on the page at
  first, and stay with the manager. They can be added later with a
  confirmation on the screen.
- **Nothing new on the network:** no new port. The page is reached only from
  the NAC's own browser.

## Steps

1. **`share/`:**
   - add it to the updater (`allowed_path`), the package builder
     (`make_usb_update.py`, the APPS table in `nac_manager/usbupdate.py`)
     and their tests;
   - write `share/topswipe/settings`;
   - ship the updater first.

   **Done (2026-12-03):**
   - **The updater** (`40-usbupdate.sh`) accepts `share/` in a package
     (`allowed_path`), lists its files with the others, installs them like
     programs (replaced on update, the old copy kept as `.old`) but mode
     644, and on removal deletes them and the empty `share/<app>/` folder.
   - **The builder** packs `share/` files with mode 644. The app table
     (`nac_manager/usbupdate.py`) gives Swipe volume
     `share/topswipe/settings`.
   - **The manager:** Swipe volume's install copies the description, and its
     remove deletes it.
   - **Tests:**
     - a new updater case: a `share/` file installed, updated (with `.old`)
       and removed, with its folder;
     - the real-package case now takes its file lists from the app table;
     - `tests/test_topswipe.py` checks the description against the
       manager's settings list.
     - Results: updater suite 35 of 35 on the build VM and 34 of 34 on the
       NAC; pytest 275 passed (plus the known timing-dependent CAN tab
       test).
   - **Bench (2026-12-03):** a folder bind-mounted at `/media/TEST-0001`
     stood in for a stick, holding usbupdate 4 and topswipe 3.
     - First plug-in: updater 3 refused the Swipe volume package (`not a
       NAC update file (share/topswipe/settings)`) and installed 4.
     - Second: `topswipe: installed 3 (was 2)`, the description in
       place (644, identical to the repo's), listed in
       `apps/topswipe/FILES`, the service restarted.
     - So the order matters as planned: the updater with `share/` goes out
       before any package that uses it. The stand-in was unmounted and
       removed afterwards.
2. **nac-appserver:**
   - `nacpage.json`, the `?nacpage=1` transfer (the bundle code on another
     file), and `settings.json` GET and POST;
   - tests in `test_appserver.py`, on the build VM: reading descriptions
     and values, refusing an undescribed key and out-of-range values, the
     line rewritten with its comments kept, HUP sent, the page transferred
     and resumed.

   **`nacpage.json` and the page transfer done (2026-12-03, `8ba22ac`):**
   - **`GET nacpage.json`:** `{"ok":true,"data":{"title":"NAC","api":1,
     "size":N,"id":ID}}` when `share/appserver/nac-page.js` (under `-C`)
     is there, otherwise `{"ok":false,"error":"no NAC page"}`.
   - **`?nacpage=1[&offset=N&bundleId=ID]`:** always chunks-v1. The
     metadata has `"id":"nac-page"` and the same fields as the bundle's
     (`totalBytes`, `offset`, `bundleId`), so the bridge app can reuse its
     chunk receiver as it is. The resume parameter is called `bundleId`
     here too. Without a page: one `{"ok":false,...}` message, then close.
     The bundle and the page share the transfer code (`send_chunks`).
   - **Tests:** `test_nac_page` (no page, metadata, chunks of at most
     8192, resume, a wrong ID or an offset past the end starting over, an
     invalid offset refused). `make test` passes on the build VM.
   - **Bench (2026-12-03):**
     - The first attempt of the manager's App service install failed while
       copying: the NAC dropped off the network and rebooted. The old
       program stayed in place and the boot hook started it again, but a
       partial `nac-appserver.tmp.part<pid>` was left in `bin/` (removed
       by hand). The manager doesn't clean these up yet.
     - The second attempt installed 8ba22ac (`-V`) and started it.
     - On the installed service, reached through an SSH tunnel:
       - `nacpage.json` without a page: `no NAC page`;
       - with a 20000-byte stand-in page: the right size and ID;
       - `?nacpage=1` sent chunks of 8192, 8192 and 3616 bytes, identical
         to the file, then closed with 1000;
       - resuming at 10000 sent the rest;
       - `settings.json` answered as before.
     - The stand-in page and its folder were removed afterwards.
     - Android Auto nav shows `running: false`: its only program,
       `nac-aanavmon`, is a monitor tool that isn't normally running. The
       hook itself is a library inside the Android Auto service. The page
       shouldn't present that as a fault.

   **`settings.json` done (2026-12-03, `5981a77`):**
   - **The code:** `nac/apps/appserver/src/settings.c` and `settings.h` (the
     reply format is in the header). A new option `-C custom-dir` (default
     `/Data/mnt-wt/custom`) is for the tests.
   - **GET:**
     - every app in `apps/` with its version;
     - `running`: whether one of its programs runs. Programs are `bin/`
       files that aren't `.so` or `.sh`, since those never show as a
       process's exe. It is null when the app has none (`usbupdate`);
     - the settings with type, range or choices, label, default and value.
       bool values are `true`/`false`. A value in the file that isn't valid
       is shown as the default, with `invalid`;
     - the last 20 lines of `update.log`;
     - a description that can't be read gives `settings: null` and a
       `problem` naming the line.
   - **POST:**
     - strict JSON reading: a duplicate key or broken JSON is a `bad
       request`;
     - the app name, the key and the value checked against the description
       (an int must be a JSON number, an enum a string, a bool true/false
       or 1/0);
     - every line of that key rewritten in place (the indent, spacing and
       comment kept), or the key appended;
     - written through `.tmp` and a rename, under a lock, then read back;
     - `apply=hup` signals the pid in the pidfile only if
       `/proc/<pid>/exe` is one of the app's programs. The answer's
       `applied` is `reloaded`, `not running` or `next start`. `restart` is
       not done yet and counts as `next start`.
   - **Tests:** `test_settings` in `test_appserver.py` (a stand-in app whose
     program is a copy of the shell). The whole `make test` passes on the
     build VM, and the ARM build is clean.
   - **Bench (2026-12-03):** the work-in-progress build was run by hand as a
     second server (port 18301, no car data, no media) next to the
     installed one, and reached through an SSH tunnel:
     - GET listed the five apps and Swipe volume's real values (`ZONE_Y1`
       200, set by the manager), and the `update.log` tail;
     - `STEP_PX` 4 and `ZONE_Y1` `"85"` (a string) were refused;
     - `STEP_PX` 90 changed only that line, and nac-topswipe's log showed
       `step=90px` at once (same pid). Setting it back to 80 left the file
       byte-identical to before;
     - the temporary server and its files were removed afterwards.
   - **For the page:** Swipe volume keeps its old zone when
     `ZONE_X0 >= ZONE_X1` or `ZONE_Y0 >= ZONE_Y1` (`gesture.c`). Each POST
     checks one key only, so the page must not let the edges cross (or must
     move both in the right order).
3. **`nac/webapp/`:**
   - the toolchain and checks copied from the bridge's `webapp/app/`;
   - the shared components copied in, with `check-shared`;
   - the page: the app list, controls built from the descriptions, Back,
     and the "update the App service" notice;
   - for Swipe volume, a drawing of the screen with the zone on it;
   - jsdom tests against a fake nac-appserver;
   - `share/appserver/nac-page.js` added to the appserver package.

   **Done (2026-12-03): the page, tried on the bench NAC; the Swipe volume
   drawing; the packaging.** See `nac/webapp/README.md`.
   - **Toolchain:**
     - the bridge app's webpack and Babel settings, with the tool versions
       pinned to its lock file;
     - output `dist/nac-page.js`, about 41.7 KB, which starts by itself;
     - `check-page.cjs` runs the bridge's checks, plus printable ASCII
       only, no `</script`, and 128 KiB at most. It writes
       `dist/nac-page.json` (size, ID, source hash) for the package
       builder.
   - **Shared kit:** byte-identical copies from bridge `74cee4f`, listed in
     `src/shared/SHARED.json`. `npm run check-shared -- <bridge checkout>`
     reports them all the same.
   - **The page (`src/App.jsx`, logic in `src/model.js`):**
     - the apps on the left, with their version and an "on" badge when
       running, plus a "Logs" entry (copy the logs to USB, and the updater's
       log; first "USB update log");
     - the chosen app's settings on the right: bool as a switch, enum as
       segments (or the full-view picker for long lists), int as a stepper
       whose step is about a hundredth of its range;
     - each row's help gives the range and default, and after a change the
       outcome ("Saved, in use now", "Saved; used from the next start",
       "Not saved: ...");
     - switches and choices are saved at once. Steps are saved 0.8 s after
       the last tap, and at most one request per setting is in flight, with
       only the newest value sent after it;
     - Swipe volume's zone edges are limited so they can't cross
       (`PAIRS` in `model.js`);
     - another API version, or no `settings.json` (an older App service
       relays it to the bridge), shows the "update the App service" notice
       with Try again;
     - the posted palette is checked (five `#rrggbb` colours) before the
       CSS is themed;
     - the sidebar stops 110 px above the bottom, clear of the NAC
       browser's back arrow.
   - **Tests:** 13 pass under `npm test`: 5 for the logic, 8 for the built
     page in jsdom against a fake nac-appserver, including in an iframe
     (Back posts `nac-close`).
   - **Seen in a PC browser at 1280×720** with a fake server: all ten Swipe
     volume settings fit without scrolling. With the drawing (below) the
     last three need the scroll arrows.
   - **The Swipe volume drawing:** above its settings, the 1920×720
     screen at an eighth of its size (242×92 px) with the swipe area on it,
     in the theme's accent colours (grey when the app is off). Beside it, a
     sentence with the drag direction and the area in pixels. It follows
     the values as they are set, before they are saved (`zoneOf` in
     `model.js`).
   - **Packaging:**
     - The shared payload builder copies the versioned page from
       `nac/webapp/dist/` to `payload/.../share/appserver/nac-page.js`.
     - The appserver app (`usbupdate.APPS`) holds it, so its USB package
       installs it and a removal deletes `share/appserver/`.
     - `tools/make_usb_update.py` refuses to pack it unless
       `tools/nac_page.py` finds it current: `dist/nac-page.json` describes
       `dist/nac-page.js`, its source hash is that of today's sources (the
       same hash as `check-page.cjs`), and the payload copy is the same
       page.
     - The manager's App service install copies it too (over SSH, as a
       built file: `remote_files.is_binary`), and its removal deletes it.
     - Tested: `tests/test_make_usb_update.py` (stale sources, a new
       source file, a changed copy, a wrong sidecar) and
       `tools/test_usbupdate.py` (35 of 35, with the real packages).
   - **On the bench NAC (2026-12-03):**
     - The page was copied to `share/appserver/nac-page.js` by hand, and a
       test page standing in for the bridge app was loaded in the NAC
       browser over D-Bus. The test page:
       - asked `nacpage.json`;
       - fetched the page over `?nacpage=1` (6 chunks, 41,613 bytes, the
         right length);
       - wrote it into a full-screen iframe in a `<script>`;
       - posted `nac-open` with a red palette;
       - tapped through the page from outside (the iframe is in the same
         `null` origin).
     - **What worked:** it rendered as on the PC, in the posted colours,
       with the browser's back arrow over the empty bottom-left corner. It
       listed the five real apps with Swipe volume's real values, and Back
       posted `nac-close`, after which the test page removed the iframe.
     - **First run:** no change was saved, because `Object.assign` is
       missing in the NAC's browser (now in `docs/research/NAC_BROWSER.md`). The
       page uses small ES5 helpers instead, and the jsdom tests remove
       `Object.assign` and the other missing APIs before running it.
     - **Second run:** two + taps in one instant gave 85, not 90, because
       each tap stepped from the rendered value. + and − and the switches
       now work from the latest value (a ref), and the test taps three
       times in one instant.
     - **Third run:** + + saved `STEP_PX=90` once, and nac-topswipe's log
       showed `step=90px`. − − saved 80 (`step=80px`). Back closed the
       page.
     - **Afterwards:** the start page was loaded back, and the settings
       file was byte-identical to before. The test files and the
       hand-copied page were removed. (The page is now in the App
       service's package and install, but not yet installed on the bench.)
4. **The bridge's web app:** the NAC button, the transfer, the iframe and the
   two messages (bridge repo).

   **Committed in the bridge repo as `57b4a94` (2026-12-03).** See its
   `webapp/app/AGENTS.md`.
   - **Where:** a **NAC** button in Home's top bar, before "Reload app". It
     fits at 800×363 too (the title keeps 592 px).
   - **When:** only in an app loaded from nac-appserver
     (`ws://127.0.0.1:18300`; `platform.nacPage`). Home asks
     `GET nacpage.json` each time it opens, and shows the button for a
     valid answer (`api` 1, a 32-hex `id`, a size up to 128 KiB). The button
     stays while the bridge is offline: nac-appserver answers this itself.
   - **The transfer** (`src/nac/nacPage.js`): `?nacpage=1`, chunks-v1 checks
     like the bootloader's (printable ASCII, chunks up to 8192 bytes, the
     announced total), resumed up to twice with `offset` and `bundleId`,
     15 s timeout. A failure shows in Home's status line, and the button
     stays.
   - **The iframe** (`src/nac/NacFrame.jsx`): full screen
     (`position:fixed`), written with `open/write/close`; a page containing
     `</script` is refused. Then it posts `nac-open` with the palette, and
     `nac-theme` on each ambience change. The palette comes from the app's
     root theme, so there are no new native calls.
   - **One app at a time:** while the page is open, the bridge app renders
     only the iframe, so Home and its timers are gone. Back brings Home
     back, which asks `nacpage.json` again. This settles the open question
     about two Preact apps in memory (left to the bench to confirm).
   - **Tests:** four new tests in the bridge app's `app.test.cjs`, run in
     jsdom with scripts on, so the written page runs: open and theme, Back,
     resume after a cut at 8192 bytes, no button (no page, an older service,
     loaded from the bridge), and a failed load. Also the info and document
     checks. All 129 pass.
   - **Seen in a PC browser:** the real built NAC page opened from the
     button over the bridge app, and its Back brought Home back.
5. **Bench:** open, change Swipe volume's settings and try them on the
   screen, Back, the bridge offline, a NAC page missing (no button).

   **Bench results (2026-12-03)**

   - The bench bridge already served the packaged web app from `57b4a94`
     (bundle ID `fb678eca109c48bc90920c32a320ec1f`). The NAC's cached copy
     had the same ID. Connected Apps showed **NAC** on Home, opened the
     settings page with the current blue ambience, and returned to Home
     with **Back**.
   - Changing the native colour scheme to Red recoloured the open NAC
     page. Restoring Blue recoloured it again in the same browser window.
   - The manager installed App service (`4665b52`) and wireless Android
     Auto, recording both for the USB updater. Switching wireless Android
     Auto on from the page ran `65-aanav.sh` and `66-aawifi.sh`. Their logs
     showed the hook active and the MIP port served. Switching it off
     again returned `/tmp/nac-aawifi.state` to `off: WIRELESS=0` and
     restored the original config checksum. `CLIENT_OFF` stayed `0`.
   - Two **+** taps in Swipe volume raised `STEP_PX` from `80` to `90`. The
     existing process reloaded the new value and logged one knob notch
     each way during two test swipes. Two **−** taps restored `80` and the
     original config checksum.
   - The same `WebBrowser` process returned to Home through six open and
     close cycles. Its RSS was 80,620 KiB before the cycles, ranged from
     80,276 to 81,320 KiB after individual cycles, and ended at 80,488 KiB.
   - With the NAC's TCP traffic to the bridge blocked, **NAC** remained
     visible on Home and the page opened from the local service. With
     `nac-page.js` temporarily moved aside, the button disappeared on
     reload. The firewall rule was removed and the page was restored
     with its original checksum.
6. **The App service's own settings** and the manager: the manager's "Swipe
   volume: settings" Task reads the same description, so the two can't
   drift apart. USB_UPDATES.md: "settings are on the NAC's screen".

   **Implemented (2026-12-03, `525dcb0`)**

   - The page shows the ELM327 WebSocket port and Bluetooth adapter as
     read-only values. The PIN row reports whether a custom PIN is set.
     `settings.json` rejects writes to App service settings.
   - The manager uses the packaged Swipe volume description for labels,
     defaults, ranges, and choices. Its existing Task still loads the
     values from the NAC and reloads the running program after saving.
   - The USB guide describes how to reach the settings and which updater
     version is needed. The App service install summary lists the page.
   - The build VM's native tests and ARM build passed, along with all 16
     page tests, 285 manager tests, and all 35 USB updater cases.
   - The manager installed the final App service build from `34de9a6` on
     the bench. Its page showed the configured port, remembered adapter,
     and default PIN status with the read-only heading.

## Checked on the bench NAC (2026-12-02)

A test page loaded into Connected Apps over D-Bus
(`conn.brw.IWebPageWindow.load`, a `data:text/html;base64,...` page, like
`URL_PSA`), reporting each step to a throwaway BusyBox `httpd` CGI on
`127.0.0.1:18399` (loopback is open in the NAC's firewall). Everything the
plan needs works:

- The main page's origin is `null`.
- An iframe created by the page and filled with
  `contentDocument.open/write/close` runs its script. Its `location.href` is
  the parent's `data:` URL, its origin `null`, and it sees its parent.
  `srcdoc` is supported too.
- From inside the iframe, `ws://127.0.0.1:18300/?api=1` opens and
  nac-appserver answers `media.json` (`{"ok":true,...}`, then close 1000).
  So the page's own requests are accepted like the app's, with no change to
  nac-appserver's origin check.
- `parent.postMessage("nac-close", "*")` from the iframe reaches the parent
  (`e.origin` is `"null"`), and the parent removes the iframe: Back works
  as planned, without reloading the app.
- **Screen space** (measured again 2026-12-03, see
  [docs/research/NAC_BROWSER.md](../research/NAC_BROWSER.md)): the page is 1280×720
  at a pixel ratio of 1, at x 320 to 1600 of the 1920×720 screen, not the
  documented 1280×620. The browser's own back arrow and menu are drawn over
  the bottom-left corner (about x 15–160, y 620–700 of the page), so the
  page keeps that corner free.
- **Native objects:** the start page has `Device`, `HMI`, `System` and
  `Car`; an iframe it creates has none of them (2026-12-03).
- **The web app's Home is full:** four tiles in a 2×2 grid fill the page. A
  "NAC" button in the header next to "Reload app" fits without changing the
  grid.
- The browser was put back afterwards (its URL saved before and loaded
  again; the test `httpd` stopped and its files removed).

## Open questions

- ~~Where the bridge's web app puts the entry~~: a header button next to
  "Reload app" (step 4).
- ~~Two Preact apps in memory at once~~: the bridge app renders only the
  iframe while the page is open (step 4). Check the memory on the bench.
- Should the page also offer "restart this app" and "remove this app"?
  Remove is what `nac-remove-<app>.txt` does; on the screen it would need a
  confirmation.
