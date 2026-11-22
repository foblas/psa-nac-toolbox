# Browser security research (dead end)

Moved here from `IDEAS.md` (idea 18) on 2026-11-18 to keep the ideas
file focused on development. This is **authorized lab research on an
owned NAC** into whether the Connected Apps browser could be used to run
native code on a non-rooted unit. It is a **dead end for the app-delivery
goal** and not a planned feature: the clean non-root path is the
`System.Settings` launcher described in `IDEAS.md` idea 18, and the
practical way to run native code on your own unit is a one-time SSH setup
(see `ENVIRONMENT.md` and `nac_src/BUILD.md`).

---

- **Non-rooted NAC, browser exploit path (research, 2026-11-17).**
  The earlier Codex research (EXP-0095 through EXP-0102) tried WebKit
  memory corruption to get arbitrary code execution from the browser.
  Bug 160680 (Array.sort UAF) works, JIT pages are permanently RWX (no
  W^X hardening), but the info-leak needed to aim the write was blocked:
  NaN canonicalization on 32-bit JSC prevents `addrof`, and
  `/proc/self/maps` is inaccessible from a `data:` page.
  **New finding (2026-11-17, with root SSH):** ASLR is on
  (`randomize_va_space=2`) BUT **shared libraries are NOT randomized** —
  `libQt5WebKit.so.5.5.0` (38 MB) loads at **the same address
  (`0x2f150000`) every restart**. The binary itself is also fixed
  (`0x00008000`, not PIE). Only the heap and mmap (JIT pages) move.
  JIT RWX pages cluster in a ~77 MiB band (`0x6e000000–0x75000000`) with
  only ~7 bits of page-level entropy. This changes the exploit calculus:
  - **No info leak needed for ROP gadgets** — every gadget in the 38 MB
    WebKit `.so` is at a known, fixed address.
  - **ROP → `mprotect` a known heap page → shellcode** avoids the JIT
    address problem entirely.
  - **JIT spray** (allocate many hot functions → many RWX pages in the
    narrow band) makes brute-force feasible in a few hundred attempts.
  - If code execution is achieved: arbitrary file write → drop a `.html`
    entry page, get a persistent shell, all from the browser alone — a
    non-rooted NAC becomes rooted through the browser.
  This is authorized lab research on an owned device; a working exploit
  would let non-rooted NACs reach the same "rooted-once" state as above.

  **ROP chain design (2026-11-17, gadgets verified in live browser
  memory).** Fixed addresses (confirmed across browser restart AND full
  NAC reboot):
  - `mprotect@plt`:  **`0x2fadcef0`** (valid PLT stub, `add ip,pc,#imm`)
  - `dlopen@plt`:    `0x2fad1fd0`
  - `dlsym@plt`:     `0x2faea42c`
  - 49,207 POP gadgets, 46 `svc #0` instructions in the 38 MB WebKit code

  **Gadget B** (the "dream gadget"): `0x30cd6280` — sets r0/r1/r2 from
  callee-saved regs and calls through r6:
  ```
  mov r0, r8      ; arg1 (addr)
  mov r1, r9      ; arg2 (size)
  mov r2, r4      ; arg3 (prot)
  mov r3, r5      ; (unused by mprotect)
  str r12, [sp]   ; harmless
  blx r6          ; -> mprotect(addr, size, prot)
  ; after return: ldr r0,[sp,#8]; cmp r0,#0; beq clean_path
  ; clean_path: ldr r2,[sp,#0xc]; ldr r3,[r7]; cmp r2,r3; beq exit
  ; exit: add sp,#0x14; pop {r4,r5,r6,r7,r8,r9,pc}
  ```
  **Gadget A** (chain entry): `pop {r4,r5,r6,r7,r8,r9,pc}` at
  `0x30cd62cc` (the epilogue of Gadget B itself — no null bytes).
  All gadget bytes verified against `/proc/<PID>/mem` on the live NAC.

  **Stack layout** (Gadget A loads regs, jumps to B, B calls mprotect,
  then returns to shellcode):
  ```
  [SP+0x00] r4 = 0x00000007  (PROT_RWX)
  [SP+0x04] r5 = junk
  [SP+0x08] r6 = 0x2fadcef0  (mprotect@plt)
  [SP+0x0c] r7 = 0x31490000  (ptr to known .rodata value)
  [SP+0x10] r8 = TARGET_PAGE (page-aligned heap addr)
  [SP+0x14] r9 = 0x00001000  (4 KiB)
  [SP+0x18] pc = 0x30cd6280  (Gadget B)
  ---- after mprotect returns, Gadget B's epilogue ----
  [SP+0x1c] junk            (str r12 writes here)
  [SP+0x20] junk
  [SP+0x24] 0x00000000      (triggers beq to clean path)
  [SP+0x28] 0x311b9f04      (must == [r7+0] = [0x31490000])
  [SP+0x2c] junk
  [SP+0x30..0x44] pop frame: r4-r9=junk, pc=TARGET_PAGE
  ```
  Post-call constraint: `[r7+0]` must equal `[sp+0xc]` after the blx.
  Fixed .rodata at `0x31490000` holds `0x311b9f04` (verified); we put
  the same value at `[sp+0x28]`.

  **On-device exploit experiments (2026-11-17, with root SSH).**
  Probes deployed via BusyBox `httpd -p 8888 -h /tmp` on the NAC,
  loaded through D-Bus `conn.brw.Browser1000000` / `IWebPageWindow.load`.

  - **T1 — CopiedSpace reclamation (confirmed).**
    Trigger Bug 160680 sort UAF with SIZE=4098 (oversized, >32 KB alloc),
    free in toString callback, spray 200 same-size ArrayBuffers.
    Result: `trig=true, hit=0, ch=94` — 94 of 200 spray slots overlapped
    the freed Butterfly. CopiedSpace reclamation works on this JSC.

  - **T2 — IndexingHeader corruption (confirmed).**
    N=4090 named OOL properties, M=8 indexed elements, SIZE=4098.
    Victim array element at index N−1 (4089) overwrites the spray
    array's IndexingHeader when the freed Butterfly is reclaimed.
    Double 1.1 (`0x3FF199999999999A`) corrupts:
    `publicLength` → 2,576,980,378; `vectorLength` → 1,072,693,657.
    Result: `oLen=8, nLen=2576980378, CORRUPTED!`
    BUT: OOB reads past M return `undefined` (empty slots in unmapped
    memory), and `oobHits=0`.

  - **T3 — OOB write on corrupted array → crash.**
    Wrote values at arr[M..M+256] on the corrupted T2 array.
    Result: **browser crash (SEGFAULT)**. Oversized CopiedSpace
    allocations (≥32 KB) are individually `mmap`'d with no adjacent
    data — OOB access hits unmapped pages.

  - **T4, T5 — Non-oversized CopiedSpace (failed).**
    SIZE=2048 (alloc ~8200 bytes, well under 32 KB): `noOverlap`.
    Multiple donor frees (victim + 4 donors, SIZE=1024): `noOverlap`.
    Non-oversized CopiedSpace uses a bump allocator that does NOT
    reclaim freed blocks via freelist — only GC compaction does.
    Bug 160680's freed Butterfly is only reclaimable by same-sized
    **oversized** allocations.

  - **T6 — Array.slice/splice on corrupted array → crash.**
    Tried tricking JSC's fast path into copying past the allocation
    using the corrupted length. Result: browser crash — `memcpy` still
    hits unmapped memory past the oversized mmap region.

  **Blocker: oversized CopiedSpace is individually mmap'd.**
  The overlap trick works (T1–T2), but the corrupted array's storage
  is an isolated mmap region with no adjacent heap data. Any access
  past the original M elements (even reads) hits unmapped pages → crash.
  This blocks the classic "corrupt length → OOB read/write adjacent
  objects" exploitation pattern for this specific JSC version.

  **NaN canonicalization blocks addrof/fakeobj.**
  32-bit JSC NaN-boxes: doubles are raw IEEE754, object pointers have
  tag `0xFFFFFFFE` in upper 32 bits. JSC canonicalizes NaN on every
  store, so JavaScript cannot construct a JSValue with upper 32 bits
  ≥ `0xFFFFFFFE` — blocking the standard addrof/fakeobj type confusion
  needed to turn the corrupted length into an arbitrary read/write.

  **HMI JS plugin API surface (2026-11-17, expanded 2026-11-18).**
  Multiple JS plugins are injected into ALL pages (empty applyOnlyList).
  From any `http://` or `file://` page, the following globals are
  accessible (all are QObject wrappers with `objectName`, `destroyed`,
  `deleteLater` etc.):
  - `System` / `Device` — `SetValue(key,val)`, `Value(key)`, `Save()`,
    `AllKeys()`, `Remove(key)`, `Clear()`, `DeleteStorageFromDisk()`,
    `sltFactoryReset()`, `GetSoftwareRelease()` → `42.01.72.32_NAC-r0`,
    `GetHardwareRelease()` → `0x550314`, `GetUIN()`, `GetCarBrand()`
  - `Car` — `GetInternalVINCode()`, `GetDrivingState()`, `GetMileage()`,
    `GetFuelLevel()`, `GetAutonomy()`, `GetTime()`, `GetDayNightStatus()`,
    `GetBatteryLevel()`, `GetFuelType()`, speed/distance/fuel units
  - `AIRQ` — air quality index data (PM2.5, PM10, O3, SO2, NO2, CO)
  - `Testing` — `executeCode(QString)`, `sltExecuteCode(QString)`,
    `sgnOutput` signal — **dead end**: no-op from page JS, no signal
    emitted (the D-Bus service `com.ovip.testing.TestingBrw` has
    `sltExecuteJsCode` for *external* tools to inject JS into the
    browser, not for JS to execute native code)
  - `HMI` — `show()`, `hide()`, `languageSet()`, `themeSet()`,
    `okBtnPopupRequestClicked()` — UI control only
  - `Navigation` / `Navi` — `GetCurrentPosition()`,
    `GetDestination()`, `GetManeuverInfo()`, `LaunchGuidance()` — nav
    data only
  - `Media` — `GetMediaState()`, `GetCurrentTrack()`,
    `GetTotalTracks()` — read-only media info
  - `MediaAudio` — audio configuration (enumerated, no useful methods)
  - `Phone` — `LaunchPhoneCall(QString)` — dials a number
  - `Radio` — `PTY()`, `TA()`, `RDS()`, `GetPreset()`, `GetBand()`
  - `Connectivity` — `connectivityOn()`, `connectivityOff()`,
    `GetInternetStatus()`
  - `Privacy` — `ModePublic()`, `ModeFull()`, `ModeGeoloc()`, `Mode()`

  **None of these objects provide a path to native code execution.**
  They are all high-level HMI wrappers: read-only vehicle data,
  UI control, or settings persistence. No file I/O, no process
  spawning, no dbus method invocation, no eval of native code.
  `System.SetValue`/`Save` is useful for persistent *JS* execution
  (see L key below) but not for getting to native.

  **Persistent code execution via `L` key overwrite (2026-11-17).**
  The `L` key in `WebBrowser.ini` holds the NACL v3 WebSocket bridge
  bootstrap loader (1509 chars). The working chain:
  1. `System.Value("L")` reads the current loader (confirmed: 1509 chars)
  2. `System.SetValue("L", malicious_code)` overwrites it
  3. `System.Save()` persists to `WebBrowser.ini`
  4. On browser restart, `URL_PSA` (`data:text/html,<body onload=
     document.write(System.Settings.Value('L'))>`) evaluates the
     overwritten `L` — executing our code.

  This is a **much simpler path to persistent code execution** than the
  full memory corruption chain (Bug 160680 → ROP → mprotect → shellcode).
  No ASLR bypass needed, no heap manipulation, no ROP chain — just
  `System.SetValue` from any HTTP page the browser loads.

  **Limitation:** requires the browser to load an attacker-controlled
  HTTP page at least once (the VehicleJsPlugin must be present for
  `System.SetValue` to work). On non-rooted NACs, this means either:
  (a) the bridge serves the page via its local HTTP server, or
  (b) the NAC connects to an attacker-controlled network.
  Once seeded, the payload persists across reboots without further
  network access.

  **Local services reachable from JS (discovered 2026-11-17).**
  BusyBox `httpd -p 8888 -h /tmp` runs as root, serving `/tmp`. From
  any `http://` page loaded in the browser, `XMLHttpRequest` to
  `http://127.0.0.1:8888/` returns **200** — same-origin policy does
  not block localhost-to-localhost. CGI scripts in `/tmp/cgi-bin/`
  execute as **uid=0** and return their output. This gives a
  near-complete chain: **JS → XHR to localhost:8888/cgi-bin/script →
  arbitrary command execution as root.**

  Other network services on the NAC:
  ```
  httpd -p 8888 -h /tmp          (BusyBox, root)
  mosquitto                       (MQTT, port 1883)
  tmcserver                       (127.0.0.1:5888)
  dlt-daemon                      (port 3490)
  brsCore                         (port 3011)
  CeaService                      (port 19016, 19000)
  CeaClients                      (port 19001)
  GenKit                          (127.0.0.1:40010)
  NavKitApp                       (127.0.0.1:3024, 3000)
  sem_dm_server                   (port 2737)
  conn_DigitalIP                  (port 7000)
  AudioTuningInf                  (port 4100, 3400)
  dropbear                        (port 2222)
  ```

  **file:// PUT creates files from JS (2026-11-17).** `XMLHttpRequest`
  PUT to `file:///tmp/<name>` creates a root-owned (0644) file at
  any path. But Qt WebKit's `file://` handler opens the file for
  writing then discards the request body — all files are **0 bytes**.
  Tested with string, Blob, ArrayBuffer, FormData bodies; all empty.
  POST doesn't create files; MKCOL doesn't create directories.

  **The gap (2026-11-17): writing CGI content + exec bit from JS.**
  The chain is: (1) `file://` PUT creates `/tmp/cgi-bin/script`
  (empty, 0644), (2) need content and execute permission, (3) XHR to
  `http://127.0.0.1:8888/cgi-bin/script` runs it as root. The file
  creation works, the CGI execution works, but the file is empty and
  not executable. Routes explored:
  - **WebSQL path traversal (tested 2026-11-17, failed):**
    `openDatabase` with `../../../tmp/name`, URL-encoded `../`,
    double-encoded, and absolute `/tmp/name` all returned success
    but created files only in the origin's DB directory
    (`http_127.0.0.1_8888/`) with sequential numeric names
    (`0000000000000002.db` etc.). Qt WebKit fully sanitizes the
    database name for the filesystem path.
  - **file:// PUT from http:// context (failed):** returns
    `NETWORK_ERR: XMLHttpRequest Exception 101`. file:// PUT only
    works from `file:` page origins (not `http://`, and not `data:`
    either — see 2026-11-18 update below).
  - **WebSQL + symlink:** `file://` PUT creates regular files only;
    no symlink creation from JS.
  - **BusyBox httpd PUT:** returns 501 Not Implemented (tested via
    raw TCP).
  - **MQTT WebSocket:** `ws://127.0.0.1:1883/` closes immediately
    (code 1006); mosquitto has no WebSocket listener configured.
  - **One-time SSH setup (the working path):** create a boot hook
    that writes the CGI script and starts httpd on every boot. Then
    the `L` key payload calls the CGI endpoint via XHR for arbitrary
    command execution. See "Complete chain" below.

  **setAttributeNodeNS UAF — lokihardt P0#1187 (tested 2026-11-18, dead end).**
  Attempted the `Element::setAttributeNodeNS` re-entry UAF (the same
  primitive used in EDB-44230 / PS4 WebKit exploit). Results:
  - The UAF trigger works: re-entry via `javascript:` iframe src during
    `setAttributeNodeNS` creates a stale `ownerElement` back-pointer on
    an Attr node that now lives in a different Element's attribute map.
  - **Not exploitable for heap corruption on this build.** Unlike the
    PS4's JSC (where `Attr::m_element` is a raw pointer), QtWebKit 5.5's
    Attr **ref-counts** the owner Element. The iframe stays alive via
    refcount even after `f.remove(); f = null;` + aggressive GC (tested
    up to 84 MB cumulative allocation pressure across multiple GC rounds).
  - Heap spray with ArrayBuffers (wrong allocator — system malloc, not
    fastMalloc), DOM elements (div, span, iframe), canvas ImageData
    (`ctx.createImageData`), and strings all failed to reclaim the
    freed slot — because nothing was actually freed.
  - Confirmed: `d.attributes[0].ownerElement === f` (same JS object),
    and after `f.remove()` the orphaned iframe can be re-attached to
    the DOM with `appendChild()` and regains a working `contentWindow`.
  - The variable `stale = d.attributes[0].ownerElement` saved before
    `f.remove()` is itself a GC root — an additional reason the iframe
    is never collected. The correct exploitation pattern (as in the PS4
    writeup) accesses `d.attributes[0].ownerElement` *after* the spray,
    but on this build that still returns the live (ref-counted) iframe.
  - Bottom line: this bug gives a stale reference to an orphaned-but-
    alive Element, not a dangling pointer to freed memory. No type
    confusion or heap corruption is achievable through this path on
    QtWebKit 5.5.

  **file:// access from file:// origin (confirmed 2026-11-18).**
  Pages loaded from `file:///` (via D-Bus `IWebPageWindow.load`) can:
  - `XMLHttpRequest GET file:///etc/passwd` → full content (4025 bytes).
  - `XMLHttpRequest PUT file:///tmp/name` → creates 0-byte root-owned
    file (0644). Request body is **always discarded** by Qt WebKit's
    `file://` handler — the file is always empty regardless of what
    is sent. This makes file:// PUT **useless for exploitation**:
    you can create filenames but never write content.
  From `data:` origins (including data: URLs loaded directly via D-Bus,
  not just navigated-to from http), all `file://` XHR returns
  NETWORK_ERR. Only `file:` origin pages get file:// access.

  **Remaining work (updated 2026-11-17):**
  1. ~~Write primitive~~ — **pivoted to `L` key overwrite** (simpler).
     Test: backup `L`, write modified `L` with marker, restart browser,
     verify marker code executed.
  2. **Payload design.** The `L` code runs at startup in the browser's
     main page context with `System.*` and `Car.*` globals. Build a
     payload that: (a) opens a reverse WebSocket to the bridge,
     (b) provides a command shell via the bridge's WebSocket API,
     (c) persists itself via `System.SetValue("L", self) + Save()`.
  3. **File write for full root.** The `L` payload + localhost httpd
     CGI chain is the most promising path. If the content/exec-bit
     gap can be bridged from JS alone (WebSQL tricks, existing exec
     files, or a service that writes controlled content), native code
     execution follows without any SSH. Otherwise, a one-time SSH
     drop of the CGI script bootstraps everything.
  4. **JS delivery.** Package the `System.SetValue("L", payload)`
     call as a one-shot page served by the bridge over HTTP.

  **Complete chain: JS → native code execution (2026-11-17).**
  One-time setup (SSH, persists across reboots):
  1. Drop `80-httpd-cgi.sh` in `/Data/mnt-wt/custom/start.d/`:
     creates `/tmp/cgi-bin/cmd.cgi` (accepts commands via POST body
     or `?c=` query param, runs as root) and starts
     `httpd -p 8888 -h /tmp`.
  2. Inject the L key payload via
     `System.SetValue("L", payload) + Save()` from any HTTP page
     (the bridge can serve this one-shot page).
  From then on, every boot:
  - The boot hook creates the CGI endpoint and starts httpd.
  - The browser loads `URL_PSA` (the `data:` bootstrap), which
    reads L from `WebBrowser.ini` and evals it.
  - The L key payload provides `exec(cmd)` (synchronous XHR POST
    to `http://127.0.0.1:8888/cgi-bin/cmd.cgi`) and a WebSocket
    reverse shell to the bridge.
  - Any shell command runs as root; the browser itself runs as root.
  Result: **persistent arbitrary code execution from JavaScript**,
  no interaction needed after the one-time SSH setup. The L key
  payload, the boot hook, and a test page are in the scratchpad
  (`l_key_payload.js`, `80-httpd-cgi.sh`, `test_exec15.html`).
