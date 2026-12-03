# Writing pages for the NAC's browser (Connected Apps)

What a page shown in Connected Apps can count on, for the pages this repo
serves (the NAC settings page, [NAC_SETTINGS_PLAN.md](../NAC_SETTINGS_PLAN.md))
and anything later. Two kinds of facts, kept apart:

- **Documented:** from the bridge project's `webapp/NAC_DEVELOPMENT_NOTES.md`
  (PSAVanCanBridgeNext, last changed in 281596f, 2026-10-19; an older copy is
  in `webpage/`). Those summarize Stellantis' WebPortal documentation for
  NAC (WebPortal v1). The bridge repo also has a local copy of the WebPortal
  API reference in `webpage/_webportal-nac-reference/`, one file per native
  method (`Car.GetAutonomy.md`, ...).
- **Measured:** on the bench NAC (firmware 42.01.72.32, a 1920×720 screen),
  2026-12-02 and 2026-12-03, by loading test pages into the browser over
  D-Bus (see "How these were measured").

Security findings about this browser are in
[BROWSER_SECURITY_RESEARCH.md](BROWSER_SECURITY_RESEARCH.md), not here.

## The browser

- **Documented:** QtWebKit, roughly Safari 6 era: ES5 and CSS2 as the
  baseline. Wave 2.1 has 5.2.1; Waves 3 and 4 have 5.5.0. This NAC has
  `Qt5WebKit.so.5.5.0`.
- IVI / WebPortal v2 is a different platform (Chromium 67, a larger
  viewport). Nothing about it applies to the NAC.
- **Measured** (on the NAC's own start page, a `data:` page like `URL_PSA`):

  | Available | Missing |
  |---|---|
  | `JSON`, `WebSocket`, `XMLHttpRequest` (the object), `requestAnimationFrame`, touch events (`ontouchstart`) | `Promise`, `Map`, `Set`, `Symbol`, `fetch` |

  `localStorage` throws when it is touched (a `data:` page has an opaque
  origin). The user agent string is just `LANG:en-GB`.
- **So:** write ES5, or compile to it (the bridge's web app uses webpack and
  Babel with `preset-env` for `ie: 9`, `loose`, and terser `ecma: 5`,
  `ascii_only`), and add no code that needs Promise, Map, Set or Symbol. An
  ES5 syntax check doesn't catch a missing runtime API.
- **`Object.assign` is missing too** (2026-12-03). The first NAC run of the
  settings page lost every change: its state updates called
  `Object.assign`, which threw in the click handler, while Back, which
  doesn't use it, worked. Babel's `preset-env` compiles syntax but adds no
  polyfills (`useBuiltIns: false`), so this broke only on the NAC.
  - `webapp-nac`'s jsdom tests now remove `Object.assign`, `Promise`, `Map`,
    `Set`, `Symbol`, `fetch` and a few ES2015 methods from the page's window
    before running it.
  - Errors in an iframe's handlers aren't reported by an `onerror` set
    before `document.open()`: the open replaces it.

## Screen space

- **Documented app areas**, the part of the screen the page gets (the rest
  belongs to the car's UI):

  | Screen | App area |
  |---|---|
  | SD | 800 × 363 |
  | HD | 1280 × 582 |
  | WHD | 1280 × 620 |

- **Measured on this NAC:**
  - The page is 1280×720 (`innerWidth`, `clientWidth` and `outerWidth`
    alike), at x 320 to 1600 of the 1920×720 screen, with
    `devicePixelRatio` 1. `screen` reports 1920×720.
  - So the page gets the full height, not the documented 620. The browser's
    own back arrow and menu (⋮) are drawn **over** the page's bottom-left
    corner, at about x 15–160 and y 620–700 of the page. Content there is
    hidden behind them.
- **So:** lay out for 1280×620 (and check 800×363 if the page could run on an
  SD unit). On a 720 px page, use the extra 100 px only for things that can
  sit to the right of the bottom-left corner, and never put a control there.

## Touch

- The touchscreen takes taps, not swipe scrolling (the bridge project owner's
  observation). Every area that can overflow needs tap controls. The bridge's
  web app uses a tall up/down tap rail beside the content, and each step
  keeps the last visible row on screen.
- Controls are 44 px high. Long option lists open a full-view picker. Nothing
  depends on hover.
- Test with taps only, including reaching the last setting or line.

## CSS

- **Measured by the bridge project (October 2026):** `@-webkit-keyframes`,
  `-webkit-animation` and an animated `-webkit-transform` work. An
  **unprefixed `transform` is ignored**. Write the `-webkit-` form, adding
  the unprefixed one after it only for PC browsers. Centre with negative
  margins, not `translate`.
- Keep to block and inline-block layout. No CSS variables: the bridge app
  themes by swapping hex values in its CSS.

## The virtual keyboard

- **Documented:**
  - Focusing a text input opens the system keyboard, which covers the
    whole touchscreen.
  - The page gets no events while the keyboard is shown, and the
    documentation doesn't say what happens to them: timers, WebSocket
    callbacks and other events may be held or lost.
- Older firmware clears a text field's existing value when it gets focus.
  The documented thresholds for keeping it are Wave 2 `21.08.63.40` and
  Wave 4 `42.03.06.50`, with none given for Wave 3. This NAC's
  42.01.72.32 is below the Wave 4 threshold.
- **So:** avoid text inputs. Use switches, segments, choices and steppers
  instead. Never autofocus a field.

## Native objects and themes

- **Measured:**
  - The start page (`data:`) has the native objects `Device`, `HMI`,
    `System` and `Car`.
  - An iframe the page creates (`about:blank`, filled by the parent) has
    **none of them**.
  - So a page in an iframe can't read the theme or car data itself: its
    parent must pass what it needs.
- **Documented:**
  - `Device.GetHMITheme()` gives the ambience id, and `HMI.Settings` fires
    `themeSet` when the driver changes the ambience.
  - Theme ids mean different colours per brand, for example id 0 is blue
    for Peugeot, orange for Citroën, gold for DS and grey for
    Opel/Vauxhall. The brand comes from `Device.GetCarBrand()`.
  - The bridge's `webapp/app/src/theme.js` maps them to accent colours.
- Read an API's entry in the WebPortal reference, including its firmware and
  privacy notes, before calling it, and check it on the NAC. The bridge app
  calls only a short, listed set of getters. Being listed in the reference
  doesn't make a method safe to call.
- **`System.Settings`:**
  - The bridge app keeps its loader in the key `L`. `URL_PSA` (100 bytes)
    holds only the bootstrap that reads and evaluates it.
  - `Save()` is debounced on the device: let a save settle before reading
    it back.
  - Don't write other keys.

## Network

- The bridge project found `XMLHttpRequest` unusable for its pages, even
  though the object exists. All of its traffic goes over short-lived
  WebSockets: `<endpoint>?api=1`, one `{method, path, data}` request and one
  `{ok, data}` or `{ok, error}` reply. Keep scripts, styles and assets inside
  the one bundle: no external script tags and no HTTP-loaded chunks.
- **Measured:**
  - From a `data:` page or its iframe, `ws://127.0.0.1:18300/?api=1`
    (nac-appserver) opens and answers. The origin is `null`, which
    nac-appserver requires.
  - An `<img>` request to `http://127.0.0.1:<port>/` reaches a local
    server.
  - The NAC's firewall accepts everything on loopback (`-i lo` and `-o lo`
    ACCEPT); other traffic is dropped unless a rule opens it.

## Frames and messages (measured 2026-12-02)

- An iframe made by the page and filled with
  `contentDocument.open/write/close` runs its scripts.
  - Its `location.href` is the parent's `data:` URL, and its origin is
    `null`.
  - `srcdoc` is supported too.
- `parent.postMessage(msg, "*")` from the iframe reaches the parent, with
  `e.origin` `"null"`. The parent can then remove the iframe.

## How these were measured

The test pages were loaded over D-Bus as `data:text/html;base64,...` pages,
like `URL_PSA`, with the `conn.brw.IWebPageWindow` call `load` on the
browser's page window, which `nac_manager/browser.py` looks up:
1. Save the current URL first (`getUrl`).
2. Each page reported its findings as image requests to a throwaway BusyBox
   `httpd` on `127.0.0.1:18399`. Its CGI appended the query string to a
   file in `/tmp`.
3. A framebuffer screenshot (`python -m nac_manager.screenshot`) showed the
   result on the screen.
4. Afterwards, load the saved URL again, stop that `httpd` and delete its
   files.
