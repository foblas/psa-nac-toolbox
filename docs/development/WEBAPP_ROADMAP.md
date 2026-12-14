# Bridge web app: littlefs, a NAC copy, local car data

A summary of the design discussed on 2026-11-22, and the steps to get there.
It extends IDEAS.md idea 18. Two other projects are involved: the bridge
firmware (`C:\GIT\espidf\PSAVanCanBridgeNext_github_build`) and, later,
espflasher (`C:\GIT\Web\espflasher`).

## Where it stood (2026-11-22, before these phases)

- The bridge's web app (`app.js`, `bootloader.js`, `wsloader.html`) is
  compiled into `firmware.bin` through `gzipped_webpage_data.h`. The bundle is
  about 83 KiB gzipped. Only about 67 KiB is free in the 1.25 MiB app slot, and
  the bundle is copied into both OTA slots.
- `littlefs` (1.375 MiB) holds only `settings.json`.
- The NAC starts the app through the loader in `System.Settings` key `L`
  (NACL v3). The loader connects to `ws://` + `H`. The bridge sends
  `bootloader.js`, which then downloads the bundle with `chunks-v1`. The
  bootloader takes its address from that first socket, so the app's API calls
  (`?api=1`) go to the same host.
- OTA is `POST /api/update` with a raw `firmware.bin`. Release zips (one per
  board) are made by `scripts/package_firmware.py` and hold `FLASHING.txt` and
  the images.

## The design in short

1. **Web app on littlefs.** The firmware keeps only `bootloader.js`, a small
   update page and the transfer code. The bundle lives in `/www/` on littlefs:
   stored once, room to grow to about 1.3 MiB gzipped. (Built as one
   uncompressed envelope file, up to 512 KiB; see Phase 1.)
2. **Firmware updates never depend on the web app.** The update page is
   compiled into the firmware and always works, even with littlefs empty or
   broken. A plain `firmware.bin` upload stays available.
3. **One zip updates both.** The update page takes the release zip, extracts
   `firmware.bin` and the web app in the browser, updates the firmware, waits
   for the restart, then uploads the web app to the new firmware. (Built the
   other way round, app first and firmware last, so the bridge restarts once
   and the user reconnects once; see Phase 1.)
4. **A missing web app is reported, not a failure.** The NAC shows "Web app not
   installed: open http://<bridge>/update on a phone or PC", instead of
   retrying forever.
5. **The same loader on every NAC.** Loader v4 tries `ws://127.0.0.1:<port>`
   first, then the bridge. On a stock NAC the local attempt is refused at once,
   so nothing changes for the user, who never needs to know whether the NAC is
   rooted.
6. **A native service on rooted NACs** (`nac-appserver`) speaks the bridge's
   protocol on `127.0.0.1`:
   - it delivers the app (`bootloader.js` and `chunks-v1`) from its own copy;
   - it gets that copy from the bridge itself and keeps it up to date;
   - it passes API calls to the bridge over Wi-Fi, and answers "bridge offline"
     when the bridge can't be reached;
   - it decodes car data itself from the CAN frames the NAC receives, so the
     dashboard keeps working when Wi-Fi drops.
7. **Car data from CAN should reuse the bridge's frame layouts.** Corrected
   2026-11-22: the 49 AEE2010 handlers all *have* a `Parse()`, but only 16
   decode anything, and those are frames from the NAC/radio side
   (multimedia, settings, clock). The car frames the NAC receives (`0x036`,
   `0x0B6`, `0x0E6`, `0x0F6`, `0x120`, `0x128`, `0x161`, `0x168`, `0x276`)
   have empty `Parse()` bodies: the bridge only generates them. Decoding them
   needs new code, either `Parse()` bodies in the bridge (the inverse of each
   `Generate()`) or decoders in the service. See Phase 6.

## Rules every step keeps

- **The NAC service follows only the bridge named in URL_PSA.** Neither the
  bridge nor the service has a login, and any page in the NAC browser can open
  `ws://127.0.0.1:18300`. So the service never accepts an uploaded app: it
  downloads only from the bridge address in the NAC's start-up URL (URL_PSA),
  which only CAN diagnostics can write (the bridge's `nacUrl` action), never a
  web page. A request from the app only says "check the bridge now", with no
  address. The NAC then trusts exactly what it trusts today: the bridge that
  wrote its start-up URL. Reading URL_PSA works (Phase 0, item 5).
- **No signing for now.** It adds nothing while the bridge takes unsigned
  firmware over `POST /api/update`. Add it if bridge firmware updates become
  signed, if the service ever accepts bundles from another source, or if the
  service gains powerful NAC controls (keys, HMI screens).
- **Check on upload, not while serving.** Unpack while receiving, compare
  SHA-256 and size with the manifest, write to a temporary folder, rename only
  when everything matches. A power cut leaves the old copy working.
- **Versions are explicit.** Each bundle has a manifest: version, API version
  it needs, SHA-256 of the envelope (its `bundleId`), unpacked size. It can be
  a small header in the bundle file instead of a separate file.
  The firmware and the NAC service report their API version. Mismatches are
  shown, never guessed.
- **On the NAC, read `vuc_spy`, never `vuc_can`.** A second reader on
  `vuc_can` takes frames away from SensorFramework (`docs/research/VUC_SIM.md`).
  Never write to `vuc_sys`, `vuc_pers`, `vuc_dia` or `vuc_lcevent`.

## Roadmap

Phases 1 and 2 don't depend on each other. Phase 3 needs phase 2 to be
reachable, phase 4 needs the manifest from phase 1, and phases 5 and 6 build
on phase 3.

### Phase 0: decisions and groundwork

1. Define the manifest: version, API version, SHA-256, unpacked size, as a
   header in the bundle file or a `webapp.json` next to it.
2. **Done (2026-11-22): port 18300.** Checked on the bench NAC:
   - Nothing listens on it (`netstat -lntu`), and no text config in the
     firmware extract mentions it.
   - It's below the kernel's ephemeral range (`32768 61000`), so an outgoing
     connection can't be holding it when the service starts, and it isn't on
     WebKit's list of blocked ports.
   - The firewall accepts everything on `lo` in both directions, and a closed
     local port is refused at once (`nc 127.0.0.1 18300`: "Connection
     refused").
   - Ports in use: 1883, 2222, 2737, 3000, 3001, 3011, 3024, 3400, 3434,
     3490, 4100, 5888, 7000, 19000, 19001, 19016, 40010 (and 8888 when the
     research httpd runs). Check again with CarPlay/Android Auto connected.
   - **The firewall's OUTPUT chain drops everything off `lo` except
     destination ports 80 and 443** (and DNS, DHCP, 8883). The bridge must keep
     serving on port 80, and the service's own connection to the bridge must
     use port 80 too.
3. **`/dev/vuc_canspy` (0x27) is taken (2026-11-22):** `sem_dm_server` holds
   it open, so reading it would take frames away from that process. Use
   `vuc_spy` (0x26), which nobody had open on the bench. (`vuc_dia` is read
   by `diagMgrProcess`.)
4. Check whether SensorFramework (over D-Bus, with `nac-dbusmon`) or the
   WebPortal JS APIs already offer decoded vehicle values.
5. **Done (2026-11-22): reading URL_PSA on the NAC.**
   - **Where it lives:** the resource table
     (`/Data/mnt-wt/shared/public/resource-table-cfg.itz`, an SQLite
     `LocalDB`) lists `ERG_OVIP_URL_PSA` as owned by
     `ovip-core-ssw-diag-calibration`, storage type `secure`, custom ID
     `0x0100b281`, 100 bytes. It isn't in the plain `wt.itz`/`cached.itz`
     stores; the `secure` PCL plugin (`/usr/lib/pcl-plugin-secured.so`) asks
     the daemon `ssw_pers_pccl_secured_svc` over message queues
     (`/ssw_pccl_secured_*`). The `default-data.itz` copies hold only the
     factory value.
   - **No D-Bus getter:** the calibration service
     (`com.contiautomotive.diagnostic.service.calibration`) offers only an
     opaque `DiagsvcFunction(v)`, and the browser services have nothing for it.
   - **What works:** the NAC's own persistence client library.
     `pclInitLibrary("ovip-sys-brw-webbrowser", 0)` then
     `pclKeyReadData(0 /* public */, "ERG_OVIP_URL_PSA", 0, 0, buf, …)` returns
     the 100-byte value, padded with spaces. Tested with a small reader
     linked against the NAC's `libc-2.18.so` and
     `libpersistence_client_library.so.7` from the firmware extract (own
     `_start`, since the VM's start files need a newer glibc; only
     `GLIBC_2.4` symbols).
   - **It follows the bridge at once:** after the bridge's `nacUrl` set action
     the read gave `data:text/html,<body onload=H='0xc0a8640f';eval(...)>`,
     and after "restore" the factory URL again, both without a restart.
   - **Conditions:**
     - `DBUS_SYSTEM_BUS_ADDRESS=unix:path=/run/dbus/system_bus_socket` must be
       set (an SSH shell lacks it; without it `pclInitLibrary` returns -36).
     - The application name must have a resource table: our own name gives
       "Not RCT available" (-6). The browser's name works, and the browser
       ran on undisturbed while both were registered.
     - Shutdown mode 0 registers no lifecycle client; deinit unregisters from
       the persistence admin service cleanly.
   - **For the service:** the PCL library can't be linked statically, so a
     small dynamically linked helper (like the test reader) reads URL_PSA and
     the static service runs it at start and when asked to check the bridge.
     `pclKeyRegisterNotifyOnChange` exists too, if a long-running helper
     should follow changes. The helper parses `H='0x…'` (loader mode) or the
     address in a Direct URL; the factory URL means "no bridge".

### Phase 1: bridge web app on littlefs (bridge repo)

**Done (2026-11-23), tried on the bench bridge and NAC.** Where it ended up,
differently from the first plan below:

- **Why now:** the firmware had reached 94.2 % of the 1.25 MiB app slot
  (1,234,434 bytes), and ELM327 support through the NAC comes next. Moving the
  app (79 KiB gzipped) freed 66 KiB; trimming mbedTLS (below) another 31 KiB.
  The C6 firmware is now at 86.7 % (1,136,892 bytes, about 170 KiB free).
- **The app file:** `/littlefs/www/app-bundle.json` is the `app-bundle`
  envelope as the bridge sends it, uncompressed ASCII (`ensure_ascii`), so the
  transfer reads 8 KiB at a time and resumes with a seek, with no inflating.
  No separate manifest: the `bundleId` is the first 32 hex digits of the
  file's SHA-256, as before. Up to 512 KiB (today 252 KiB). `WebAppStore`
  (`src/Helpers/WebApp/`) loads, reads and replaces it; a transfer stops if
  the app is replaced under it. Native tests in `test/webapp_store`: SHA-256
  known answers, refused uploads (wrong SHA-256, cut off, too big, not an
  envelope), and a restart in the middle of an upload keeps the old app.
- **`POST /api/webapp?sha256=<64 hex>`:** the envelope as the raw body; written
  to `app-bundle.new`, checked (size, SHA-256, envelope shape), then renamed
  over the app. No restart. **`GET /api/version`:** firmware version, chip,
  `api` (1) and the app's state (`installed`, `id`, `size`).
- **Missing app:** the bundle request answers
  `{"ok":false,"id":"app-bundle","error":"app-missing"}`. The bootloader shows
  "The web app is not installed on the bridge… open http://<bridge>/update",
  without retrying on its own; the address is a link in a phone or PC browser,
  plain text on the NAC. `/` is not redirected (the NAC's start page needs the
  WebSocket loader there).
- **The update page** (`/update`, `data/update.html` and `update.js`, compiled
  in, 6 KiB gzipped) takes the release zip, a `firmware.bin` or the app file.
  It reads the zip in the browser (stored entries, CRC-32 checked), computes
  SHA-256 itself (`crypto.subtle` needs https), checks the firmware's chip,
  then uploads **the app first, the firmware last**: one restart, one
  reconnect. An app that is already installed is skipped. After the firmware it
  waits for `/api/version` to answer again. Node tests:
  `test/update_page/test_update_page.mjs`.
- **Release zip:** `package_firmware.py` adds `app-bundle.json` (built from
  `data/app.js`) and stores every entry uncompressed; `FLASHING.txt` explains
  that the app isn't flashed and that `/update` installs it after a USB flash.
- **Setup's firmware update row** opens `/update` in a new tab instead of
  uploading a `.bin` itself. On the NAC it shows the address to type on a
  phone; an app served by nac-appserver takes the bridge's address from the
  loader's `H`, not `127.0.0.1:18300`.
- **Migration, as planned (item 7):** a bridge on older firmware takes
  `firmware.bin` through its old Setup upload, then shows "app not installed";
  one upload on `/update` installs the app, with no further restart. No
  transition firmware: there will always be bridges on old versions. Tried on
  the bench: old firmware → new `firmware.bin` → the message → the zip on
  `/update` → the app on Retry.
- **mbedTLS trimmed** (`sdkconfig.defaults`): no TLS, RSA, certificate bundle,
  GCM, CCM or SHA-384/512, and only the P-256 curve (the Wi-Fi supplicant
  selects ECP itself). ESP-TLS is switched to "custom stack" and
  `ESP_WIFI_REMOTE_ENABLED` (ESP-Hosted, not used: the C6 has its own radio) is
  off, since both forced TLS on. `config/mbedtls_user_config.h` works around
  IDF leaving the PSA RSA algorithms on without RSA. Using the supplicant's
  own crypto instead doesn't build (IDF provides no SHA-1 for it while mbedTLS
  SHA-1 is on, and the WebSocket handshake needs that). Wi-Fi checked on the
  bench (access point, app over WebSocket).
- **Partitions unchanged (decided 2026-11-23):** users shouldn't need USB, and
  only a USB flash can safely change the table. If the firmware nears
  1.25 MiB again, the option is a migration in the firmware that rewrites the
  table itself (only from `app0`, with a brick risk during the sector write),
  and it would have to ship while the firmware still fits the old slot.
- **Not done:** the PC test server (`http-sys-websocket-app-server.ps1`) still
  serves the app from `data/app.js` and knows neither the missing-app answer
  nor `/api/webapp`; the bootloader doesn't yet compare API versions (item 5);
  the old gzip inflater in `WebSocketAppTransfer.hpp` is unused and can go.

The first plan:

1. **Build:** produce the bundle as the `app-bundle` envelope, gzipped with an
   8 KiB window, plus the manifest.
   `package_firmware.py` adds them to the release zip, stored uncompressed so a
   small page can read the zip. `FLASHING.txt` names the web app on its own
   line (for example `Web app: webapp.json.gz`), not under `Flash layout`, so
   flash tools don't write it to an offset.
2. **Firmware, serving:** the bundle transfer reads `/www/` on littlefs instead
   of the compiled-in array. The `bundleId` comes from the stored manifest.
   `bootloader.js` and the update page stay compiled in.
3. **Firmware, missing app:** with no valid bundle, the transfer answers with
   its own error (a distinct close code or `{ok:false, error:"app-missing"}`).
   `/` redirects to `/update`.
4. **Firmware, upload:** `POST /api/webapp` unpacks while receiving, checks
   SHA-256 and size, writes `/www.new/`, renames it over `/www/`.
   `GET /api/version` reports firmware version, API version, chip and the web
   app's state.
5. **`bootloader.js`:** show the "not installed" message with the bridge's
   address and stop retrying. Show an "app too old / too new for this firmware"
   message on an API mismatch.
6. **Update page (`/update`):** read the zip (stored entries directly,
   compressed ones with `DecompressionStream('deflate-raw')` where available),
   check the chip, upload the firmware, wait for `GET /api/version` to answer
   again, upload the web app. Keep a plain `firmware.bin` upload as a fallback.
   Stop before the web app if the firmware is refused.
7. **Migration:** bridges on today's firmware update with `firmware.bin` from
   the old page. The new firmware then has no web app, and its update page asks
   for the zip. Document this in the release notes and the wiki.
8. **Tests:** the PC test server (`http-sys-websocket-app-server.ps1`) learns
   the missing-app answer and the upload. Native tests for the upload checks:
   wrong SHA-256, wrong size, cut-off upload, power loss between write and
   rename.

### Phase 2: loader v4 (bridge repo, web app)

1. **Written and tried on the bench NAC (2026-11-22), not committed:**
   `webapp/app/src/setup/loader.js` in the bridge repo. It tries
   `ws://127.0.0.1:18300` first (2 s limit), then `ws://` + `H` at once
   (10 s limit), and starts a new round 2 s after both fail. If the local
   service answers but has no bundle, it closes the startup socket so the
   loader moves on to the bridge. The tests in `webapp/app/app.test.cjs`
   cover the order, the limits, a missing `H` and a throwing bootloader.
2. **Bench test (2026-11-22), all passed.** Loader v4 written into `L` over
   SSH, the start-up URL set to loader mode with the bridge's `nacUrl` action,
   and the start page re-run with the browser's D-Bus `load` of the same
   `data:` URL. Times are from the `load` call, read from `netstat` every
   100 ms:

   | Port 18300 | What happened | Bridge connection |
   |---|---|---|
   | Nothing listening | refused, straight on to the bridge | 0.34 s |
   | Listener that closes at once | local connect at 0.34 s, closed at 0.36 s | 0.50 s |
   | Listener that stays silent | local connect at 0.04 s, given up at 2 s | 2.34 s |

   In every case the app then loaded from the bridge in full. Also seen:
   - The browser's handshake to the local port carries `Origin: null` and
     `Host: 127.0.0.1:18300`, as the service's origin check expects.
   - The current app (v3 loader) leaves a stored v4 alone; it replaces only
     older versions.
   - The loader is 1.7 KB in `WebBrowser.ini`, far below the file's limit
     (about 20 KiB for all keys).

   Afterwards the factory start page and the original `WebBrowser.ini` were
   put back, and the NAC restarted so the browser couldn't save v4 again from
   memory.
3. The app installs v4 through its existing Installed/Outdated check
   (`/* NACL vN */` marker). `URL_PSA` and `H` don't change.

### Phase 3: minimal NAC service (this repo)

**The order chosen (2026-11-22):** the local-service phases don't need
phase 1. The bridge already serves the app as a `chunks-v1` bundle from its
firmware, so the service downloads exactly that. A minimal service, built in
four steps, validates the approach before the littlefs move:

1. WebSocket server serving the bootloader and bundle from a local copy.
   **Done, see below.**
2. The service downloads the copy itself from the bridge named in URL_PSA
   (PCL helper, port 80), comparing `bundleId`. **Done, see below.**
3. `?api=1` relayed to the bridge; `bridge-offline` at once when it can't be
   reached. **Done, see below.**
4. Car data from `vuc_spy` with the bridge's AEE2010 decoders, answering
   `carstate.json` when the bridge is offline, only with fields actually
   received (the dashboard model already shows missing fields as
   "Unavailable"), plus a switch that forces local car data for comparison.

**Step 1 done (2026-11-22), not committed:** `nac/apps/appserver/src/`
(`appserver.c`, `hash.c`), C, static, one thread per connection (at most 16).
- Serves `www/bootloader.js` and `www/app-bundle.json` with the bridge's
  rules: the startup socket sends the bootloader and closes (1000); the
  bundle as `chunks-v1` metadata plus text messages of at most 8192 bytes,
  resume by `offset` + `bundleId` (the first 32 hex digits of SHA-256 of the
  envelope, computed by the service); the legacy single message;
  `{"ok":false,...}` for bad resume requests and unknown resources.
- Without both files it closes with 1011, so loader v4 moves on to the bridge.
- `?api=1` reads the request and answers `{"ok":false,"error":"bridge-offline"}`.
- Only `Origin: null` may connect (`-o` for tests); since 2026-12-14 also
  `file://`, for `file:` pages on the NAC (NAC_SETTINGS_PLAN.md).
- `make test` runs `appserver/test_appserver.py` on the build VM: handshake,
  transfers, resume cases, refusals, a silent client next to a normal one,
  SHA-256 padding edges and SHA-1/base64 against Python. All pass.
- `start.d/60-appserver.sh` starts it at boot. Tasks → Custom → **App
  service: install / remove** (`actions/appserver.py`, `appserver.py`) install
  and remove it; both tried on the bench NAC.
- Found while trying the Task: uploads over SSH had a fixed 10 s limit, too
  short for a 460 KB program when the Wi-Fi drops to a few KB/s, and a
  timed-out upload left its `cat` running on the NAC, holding the file the
  next copy was renamed over ("Text file busy"). `HybridRunner.upload` now
  allows 10 s plus 8 KB/s and writes to a temporary name of its own, renamed
  only when complete.

**Step 2 done (2026-11-22), not committed:** the service keeps its copy
itself; no bridge address is entered or stored anywhere.
- `nac/apps/appserver/src/urlpsa/` → `nac-urlpsa` prints the NAC's start page (URL_PSA) and
  the bridge in it (see BUILD.md: dynamically linked against the NAC's
  persistence library, no libc of its own). Tried in loader mode, Direct mode
  and on the factory page.
- The service (`appserver.c` keeper thread, `fetch.c`) runs it at start,
  every 5 minutes (`-i`), on `/?refresh=1` (for the app, later) and on
  SIGUSR1. When the start page names a bridge (loader or Direct), it reads
  the bundle metadata from it on port 80; a different `bundleId` means a
  download: size and SHA-256 checked, both files written under temporary
  names and renamed, the bundle last. A factory page means nothing to fetch;
  a failed check (at boot the Wi-Fi is often not up yet) is retried after
  15 s, doubling up to the interval. Only changes are logged.
- `-c` checks once and exits; `-B` replaces the start page (tests).
- The install Task has no fields any more: it copies `nac-appserver`,
  `nac-urlpsa` and the script, starts the service and reports its first check
  from the log. It works before or after the bridge's Setup writes the start
  page, and the service follows later changes.
- VM tests (`test_appserver.py`, a fake bridge and a fake `nac-urlpsa`):
  factory page (bridge not contacted), download, up to date (metadata only),
  a new app, a wrong bundle ID, a cut-off and an over-long transfer (copy
  kept), start-page errors, an unreachable bridge, refresh, SIGUSR1 and the
  retry. All pass.
- **Bench test, in the order asked about:** installed with the NAC on the
  factory page ("no bridge to follow", no copy, install verified). Then loader
  v4 into `L`, the start page to loader mode with the bridge's `nacUrl`, NAC
  restarted: the service started at 46.8 s and had downloaded the app (bundle
  `e55623ed…`, matching the bridge's) at 101.3 s, unasked. Its first check is
  slow this early, apparently waiting for the persistence services; an earlier
  boot instead failed at 48 s with "Network is unreachable", which led to the
  retry. A reload of the start page then got the whole app from the service,
  with no connection to the bridge's port 80. Afterwards: App service:
  remove, factory page, original `WebBrowser.ini`, restart.

**Step 3 done (2026-11-22), not committed:** the app's sockets that go to
the bridge are passed through.
- Served locally, the app sends everything to `127.0.0.1:18300`: its API
  calls (`?api=1`, one request and one reply: Dashboard, Setup,
  Multimedia) and Telecoding's diagnostic socket (`/ws`, long-lived, derived
  from the app's own address). `?report=1` is refused, as by the bridge.
- `relay()` in `appserver.c` opens the same path and query on the bridge the
  last check found (kept in memory only, cleared when the start page names no
  bridge) and passes frames both ways unchanged (opcode and FIN kept, pings
  included). The bridge side is `fetch.c`'s client (`wsc_*`).
- No bridge known or reachable (2 s connect limit): an API call gets
  `{"ok":false,"error":"bridge-offline"}` at once, `/ws` is closed with 1011
  "bridge-offline". No bridge known also asks for a new check.
- Idle limits: 30 s for an API reply, an hour for a Telecoding session.
- VM tests: an API call and `/ws` messages through a fake bridge, the path
  and query passed on, a close in both directions, a 70 KB binary message
  (64-bit lengths), an unreachable bridge (answered within 3 s), `/ws` with no
  bridge. All pass.
- **Bench test:** installed on the factory page, then loader v4 and loader
  mode, NAC restarted. At boot the download broke off twice (172 KB, then
  131 KB of 218 KB) under boot load; the retries got it at 151 s. A reload
  of the start page then loaded the app from the service, and its API calls
  were relayed (`relay /?api=1 to 192.168.100.15:80` in the log). The
  Dashboard, opened with a tap through the live view, showed live values
  every 2 s (speed, engine speed, fuel, temperatures, odometer). Restored
  afterwards as before.
- **Done (2026-11-22): a broken download is continued.** The complete
  messages are kept as `app-bundle.<bundleId>.part` (never served); the next
  check asks the bridge for the rest with `offset` + `bundleId`, the way the
  browser resumes, and logs "continued at N". If the bridge's app changed in
  the meantime it answers from offset 0 and the part is dropped. VM tests
  cover both; on the bench a 100 KB part was continued by the real bridge and
  the result matched a full download byte for byte.

**Bench test (2026-11-22):** service installed and started at boot (46 s
after power-up), app copied from the bridge (bootloader 13,366 bytes, app
218,361 bytes, bundle `e55623ed18cf4c99d01347e303b7bd2b`, matching the
bridge's), loader v4 in `L`, URL_PSA in loader mode. After a D-Bus `load` of
the start page: bootloader sent at 0.28 s, bundle at 0.31 s, the app running
and making its first API call at 0.6 s, and **no connection to the bridge's
port 80 at all** in the 8 s watched. Afterwards the factory page, the original
`WebBrowser.ini` and a service-free NAC were restored, and the NAC restarted.

**The original plan for this phase:**

1. `nac/apps/appserver/src/`: a static ARMv7 program like nac-liveview, listening
   on `127.0.0.1` only. A small WebSocket server (handshake with SHA-1 and
   base64, framing, several connections), written to be shared with
   nac-serialws (IDEAS idea 6).
2. Serves `bootloader.js` and the bundle with `chunks-v1`, including resume by
   `bundleId` and `offset`, from `/Data/mnt-wt/custom/www/`. The bundle is
   stored unpacked, so the NAC needs no inflate.
3. Accepts only WebSocket connections whose `Origin` is `null` (the `data:`
   start page). This only narrows who can ask; what the service accepts is
   limited by the URL_PSA rule.
4. Start-up script in `custom/start.d/`, entries in `manifest.json`,
   `build_nac.py` and the Makefile. A nac-uart-manager Task to install and
   remove it; removing it brings the NAC back to loading from the bridge.
5. Tests on the build VM: the same transfer checks as the bridge's, run against
   both implementations so they can't drift. `docs/WEBSOCKET-APP.md` in the
   bridge repo is the contract.

### Phase 4: the NAC copy installs and updates itself

1. When the app is loaded from the bridge, it checks for the local service and
   asks it to check the bridge now. The request carries no address.
   **Covered otherwise (2026-11-23):** the service checks the bridge at its
   start, every 5 minutes and sooner after a failed check, and Reload from the
   service asks it first (Phase 6, item 9), so the app's nudge isn't needed.
2. The service reads the bridge's address from URL_PSA (Phase 0, item 5),
   downloads the bundle from it as a `chunks-v1` client on port 80, and
   checks SHA-256 and size before storing it.
3. At every start the service checks the bridge for a different bundle in the
   background. It never replaces a newer bundle with an older one, unless the
   bridge's firmware needs that older API version.
4. Optional: the service tells the running app that a new bundle is there, and
   the bootloader swaps it in without reloading the page. **Done (2026-11-23),
   as an offer:** at the first boot after a bridge update the service serves
   its old copy while it fetches the new one (or fetches it only at a retry
   when the Wi-Fi comes up late). The app, when served by the service, asks
   `?refresh=1&wait=1` at start and `?status=1` every 30 s; once the service's
   copy is no longer the bundle it last served (the running app), the app shows
   "A newer app has arrived from the bridge" with Reload now / Later. Checked on
   the NAC with the bridge blocked at the service's start: the notice came on
   the first status poll after the retry had fetched the new app.

### Phase 5: API through the NAC service

1. `?api=1` and the `/ws` monitor go through the service to the bridge, one
   upstream connection per client connection. **Done (2026-11-22).**
2. With the bridge unreachable, answer at once with
   `{ok:false, error:"bridge-offline"}`. **Done;** since 2026-11-23 a failed
   connect is remembered for 4 s, so a silent bridge (Wi-Fi gone) doesn't
   make every call wait the 2-s connect limit (Dashboard reads stayed at
   2, 2, 4 s instead of 4 s each).
3. The app gets a "bridge not connected" state and greys out features that
   need the bridge. Features using the NAC's own data keep working.
   **Done (2026-11-23, bridge repo):** the app judges the bridge from its own
   calls' replies (`setup/bridgeStatus.js`); while it can't be reached, Home
   disables Setup and Telecoding, re-checks every 5 s and once on each return
   to Home; Dashboard (the NAC's own CAN) and Multimedia (native getters) stay
   available. Checked on the NAC with the bridge blocked by a firewall rule.

### Phase 6: car data from the NAC's CAN

**Done (2026-11-23).** Where it ended up, differently from the first plan below:
nac-appserver decodes nothing. It is `vuc_spy`'s one reader, passes every copy
on to nac-vucspy, and answers `GET canframes.json` with the NAC's CAN frames
as they are. The web app decodes them with the AEE2010 table (`can_table/`,
all 25 frames the bridge parses, cross-checked against the bridge's `Parse()`)
whenever `carstate.json` comes back `bridge-offline`, so a decoding fix is a
web app change, never a new NAC binary. While the bridge is reachable the app
uses its `carstate.json` as before. Tested end to end on the bench NAC with
the app served by the service and the bridge blocked: the Dashboard kept
reading from the NAC's CAN, showed the bridge's last slow values grey, and
Home disabled Setup and Telecoding; all of it came back when the bridge did.
Items 2–5 below record the C++ route that was built first and then replaced.

1. The service owns `vuc_spy`: it reads the link frames, takes the CAN frames
   (channel `02`) and passes a copy of the raw stream on, so the PC's VUC tab
   (F11) gets it from the service instead of running nac-vucspy.
2. Cross-compile `AEE2010ComfortBus`, the AEE2010 handlers, `CarState` and
   `CarStateJson` from the bridge repo at a pinned commit (C++17, the VM's
   `arm-linux-gnueabihf-g++`). **Blocked as planned (2026-11-22):** the
   AEE2010 handlers for these car frames have empty `Parse()` bodies (see
   "The design in short", point 7), and `CarStateJson` needs cJSON, which
   isn't in the bridge repo (it comes with ESP-IDF).
   **The frames (corrected 2026-11-22):** the VUC forwards most IDs only when
   their data changes, plus once at its start (`CAN.md`); with the simulated
   BSI changing values, 26 IDs came through: periodic `0x0E6`, `0x0F6`,
   `0x120`; on change `0x036`, `0x0B6`, `0x0E1`, `0x10B`, `0x126`, `0x128`,
   `0x161`, `0x168`, `0x1A1`, `0x221`, `0x227`, `0x228`, `0x236`, `0x260`,
   `0x261`, `0x276`, `0x2A1`, `0x2B6`, `0x2E1`, `0x336`, `0x350`, `0x3B6`,
   `0x3E7`. Consequences for the service: it starts after the VUC's start
   burst, so values unchanged since boot stay unknown locally until they
   change (seed them from the last bridge `carstate` it relayed); and only
   the three periodic IDs can be aged out.
   **`Parse()` written in the bridge (2026-11-22, not committed there):** 25
   of the 26 (all but `0x260`, the car's settings menu, which maps into the
   bridge's own configuration and isn't used by the dashboard), each the
   exact inverse of its `Generate()`. `0x0F6` also sets `Ignition` from the
   key position, as the AEE2004 `0x0F6` does, since the dashboard shows many
   values only with the ignition on. Bridge test `test/aee2010_parse`: random
   frames → `Parse()` → `Generate()` must give back every bit `Generate()`
   takes from the car state (2000 frames per handler; `0x120`'s three blocks
   in their turn; the doors pop-up of `0x1A1`). It passes, and a deliberately
   broken `Parse()` fails it.
   **Service side done (2026-11-22):** the field list moved out of
   `CarStateJson.cpp` into the bridge's `src/Helpers/CarStateFields.hpp`
   (names, getters, setters; no cJSON), so the service writes the same JSON
   as the bridge. The handlers, `CarState` and the field list are copied into
   `can_table/bridge/` by `tools/update_bridge_src.py` (only the files
   `g++ -MM` reports) and built into nac-appserver (`appserver/carstate.cpp`,
   `spy.c`). Item 1 with it: the service is `vuc_spy`'s reader and passes
   every copy on over `/tmp/nac-appserver.spy`; nac-vucspy reads that socket
   when the service runs, so the VUC tab keeps working unchanged. (Needed: the
   driver hands each copy to only one reader; two readers each got part.)
   Bench test: all 30 `0x0E6` frames in 3 s through the socket; with no bridge
   named, `carstate.json` answered from CAN (27 fields from the bench's
   frames); with the bridge named, its reply passed on; 0.1 % CPU, 408 kB.
3. Track which IDs have been received and report only those fields. **Done**
   (first in the service's C++, now in the web app's decoder: only fields a
   frame has given are in its reply).
4. Age values out when their frames stop arriving (CAN unplugged, ignition
   off). **Done for the periodic IDs** (`0x0E6`, `0x0F6`, `0x120`: after 5 s;
   now the table's `staleMs`); the others arrive only on change, so their
   silence means nothing.
5. Merge with the bridge's `carstate` per field: the local value for what both
   decode (it's 20–60 ms fresher), the bridge's for fields only it knows. When
   Wi-Fi drops, grey out only the bridge-only fields. **Partly:** while the
   bridge answers, its reply is passed on as it is and seeds the local state;
   when it can't be reached (or with `-L`), the local state answers, CAN
   values first (this C++ route was removed on 2026-11-23, item 7).
   **Decided (2026-11-23): no per-field merging.** With the
   bridge reachable, the web app uses the bridge's `carstate.json` (the bridge
   decodes AEE2001/2004/2010 itself); without it, the NAC's own frames (item 7).
6. The dashboard learns an "unavailable" state per value. **Done
   (2026-11-23, bridge repo):** missing values show "Unavailable", never 0.
   While the bridge is offline, the bridge's last values of slow fields the
   NAC hasn't received (odometer, fuel, trips, doors, alerts…) fill in, shown
   grey, with one status-line note ("Grey: bridge values from 14:27:48") and a
   grey dot on sections that have any; fast values (speed, rpm, lamps) never
   carry over, and the old ones are dropped when the NAC's key position
   changes. Home's handling of an unreachable bridge is Phase 5, item 3.
7. **Decode in the web app, from a table (started 2026-11-23),** so a decoding
   mistake is fixed with the web app instead of a new nac-appserver.
   `can_table/` has the AEE2010 table for all 25 frames the bridge parses
   (the parse direction checked for all, generate for five), `decoder.js` for
   the web app, and a cross-check against the bridge's `Parse()` on 20000
   random frames (passes). nac-appserver answers `GET canframes.json` with
   the raw frames (snapshot, then the frames since the last poll). **Wired
   in (2026-11-23, bridge repo):** the web app's
   platform bridge (`webapp/app/src/car/nacCarState.js`) decodes them when
   `carstate.json` comes back `bridge-offline`, which nac-appserver now
   replies by default. **C++ decoder removed (2026-11-23):** nac-appserver
   decodes nothing; the bridge code it used moved to `can_table/bridge/`,
   for the table's cross-check only. Left: the generate side of 20 frames. See
   `can_table/README.md`.
8. **Things the bench turned up (2026-11-23), fixed in the bridge repo:**
   0x0F6's key position was 1 bit wide (PSA's spec: 2 bits, bits 3–4); the
   0x276 month was sent 0-based; with `USE_IGNITION_SIGNAL_FROM_SOURCE_BUS`
   off the bridge sent the head unit "key in contact" while its own car state
   said "key out" (now the car state carries the emulated key, and the
   setting acts in one place, `IgnitionEmulation.hpp`).
9. **Updating the NAC's copy from the app (2026-11-23):** when the app came
   from the service, Reload first asks it to check the bridge
   (`/?refresh=1&wait=1`, answered once that check has run), so it reloads
   the bridge's newest app instead of the copy from the last 5-minute check;
   the NAC app section no longer takes `127.0.0.1` (the service) for the
   bridge's address. Checked on the NAC. (Phase 4, item 1 is the same idea
   for an app loaded from the bridge; not done.)

### Later

- Telecoding will keep the ESP32 WebSocket and add an ELM327 option through
  a WebSocket service on the NAC. The future web app
  flow covers scanning, first-time Bluetooth PIN pairing, and reconnecting
  previously paired adapters. See [Bluetooth SPP notes](../research/BLUETOOTH_SPP.md#telecoding-through-an-elm327).
- **espflasher:** first tell the user to finish with the bridge's `/update`
  page after flashing (no firmware change). Then a serial upload of the web app
  to the new firmware for a single-step USB install. A littlefs image only for
  a clean install, since writing one erases `settings.json`.
- **NAC extensions bundle** (IDEAS idea 18 item 2): NAC-only pages served by
  the service, using what the core bundle exposes. Planned differently
  (2026-12-02) in [NAC_SETTINGS_PLAN.md](NAC_SETTINGS_PLAN.md): the first
  NAC page, a settings page, is its own Preact SPA in this repo
  (`nac/webapp/`, built like the core app with copies of its shared
  components), not an extension of the core bundle. nac-appserver serves it
  from `share/appserver/nac-page.js`, and the core app opens it in an
  iframe from a button on Home. Back returns to the core app. The iframe
  and Back were checked on the bench.
- **Factory NACs without a bridge:** phases 3 to 6 already cover them; it needs
  testing in such a car.
- **More room:** an 8 or 16 MiB flash chip, if the web app ever outgrows
  littlefs. For the firmware: the in-firmware partition migration (Phase 1,
  "Partitions unchanged"), or moving `carstate.html` and `monitor.html`
  (32 KiB) to littlefs like the app.

## Open questions

- Is `vuc_canspy` a fuller CAN copy than `vuc_can`?
- Which dashboard values are missing on the NAC side, and does that make the
  local dashboard useful enough on its own? Partly answered on the bench
  (2026-11-23): the VUC forwards most frames only when they change, and the
  service starts after its start-up burst, so on a parked car speed, rpm and
  others stay "Unavailable"; the bridge's last slow values fill in grey. A
  real car (a real BSI, not the bridge's emulation) is still to be tried.
- Does reading URL_PSA under the browser's application name stay harmless
  over many reads, and does it work the same on other NAC firmware versions?
- When should signing come back (see "No signing for now")?
