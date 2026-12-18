# The NAC settings page

A Preact page for changing the custom apps' settings on the NAC, opened from the
bridge's web app. The plan, and the contract with the bridge app, are in
[settings plan](../../docs/development/NAC_SETTINGS_PLAN.md).

- **Output:** `dist/nac-page.js`, one ES5 script with its styles inside. It
  goes on the NAC as `share/appserver/nac-page.js`, where nac-appserver serves
  it (`GET nacpage.json`, `?nacpage=1`). `dist/nac-page.json` holds its size,
  its ID (as `nacpage.json` gives it) and a hash of its sources.
- **Requests:** only to nac-appserver, `ws://127.0.0.1:18300/?api=1`:
  `GET settings.json` and `POST settings.json` (the format is in
  `nac/apps/appserver/src/settings.h`), and `GET logs.json` and `POST logs.json`
  for copying the logs to a USB drive (`nac/apps/appserver/src/logcopy.h`).
- **Opening and closing:** the script starts by itself where it is written into
  a page. The bridge app posts `{type: 'nac-open', theme}` and
  `{type: 'nac-theme', theme}` (`theme`: `{fill, bright, text, dim, chip}`).
  The standalone launcher `nac-page.html` reads the brand and ambience from
  Device and posts `{type: 'nac-ambience', brand, id}` at startup and on
  `themeSet`. Both paths use the shared theme code to colour the backgrounds,
  tiles and controls. The iframe makes no native calls.
  The top-left Back button steps out of pickers, subpages and app views.
  At home it posts `nac-close` to the parent, or reloads when there is none.
  The factory Exit button is outside the page and can close it without warning.

## Toolbox navigation

`src/catalog.js` groups installed apps for display. Add a platform entry for
a wireless and display app with the same setting keys as Android Auto.
Either component may be absent. Preserve the app and key on every row,
including any additional options in Advanced. Other installed apps get
their own tile. With more than six entries the sixth tile opens More.
Settings lists the original app records and can hide the tile summaries
for this session. The NAC browser does not provide usable local storage.

Edits stay in the current group until Apply. Back asks before leaving a
group with edits. API 1 accepts one setting per request, so Apply sends
them sequentially and stops on a failure. A retry skips acknowledged keys.
Discard restores the last acknowledged values. A batch can trigger several
app restarts. Apply before using the factory Exit button.

The usable areas are 800 × 363, 1280 × 582 and 1280 × 620. A 1280 × 720
browser canvas leaves the bottom 100 px clear for the factory controls.
Tap the up/down arrows for long lists. The swipe area uses the native
gesture service's coordinate system, independent of the browser viewport.

Swipe area presets stage only the edges. Top bar uses the installed defaults,
and each side strip occupies 7.5% of the width. Custom area edits the four
coordinates. Sensitivity uses ten travel distances with 50% at 80 pixels
per step. Advanced keeps the original numeric controls. Non-preset values
stay unchanged unless edited.

USB updates reads the mounted FAT drive list from `logs.json` and the most
recent visible USB attempt from the tail of `update.log` in `settings.json`.
The updater version and a release named by an attempted archive are distinct.
Manager package updates are excluded from the USB summary.

Settings ends with About: the project page as text, with its QR code in the
side panel on the NAC (on a phone the link opens it). `src/repoLink.js` holds
the link and the code, made by `tools/make_repo_qr.py` (needs `segno`); run it
with `--check` to see whether the file and the manager's `REPO_URL` still match.

## Build and test (on the PC)

```powershell
npm.cmd install
npm.cmd run build
npm.cmd test
```

- `build` runs webpack, then `check-page.cjs`: the bridge app's bundle checks
  (ES5, no HTTP loaders, no source map), plus printable ASCII only, no
  `</script`, and at most 128 KiB. Commit `dist/nac-page.js` and its metadata
  in `dist/nac-page.json` after rebuilding. The [payload builder](../nac_payload.py)
  supplies that page to the manager and USB packages. The USB builder checks
  the page against the source hash before packaging it.
- `test` builds, then runs `test/model.test.mjs` (the logic) and
  `test/page.test.cjs` (the built page in jsdom, against a fake
  nac-appserver).
- The tool versions are pinned to the bridge app's lock file.

For the optional layout test, make Playwright available to Node and install
Chrome, then run `node test/layout.cjs` after building. It uses the shipped
settings descriptions with a fake WebSocket service. Set `NAC_SHOTS` to an
existing directory to collect screenshots. This exercises all three app
sizes and the 720 px canvas. Check on a real QtWebKit unit before release.

## The shared kit

`src/shared/` holds unchanged copies of the bridge app's `ui.jsx`,
`Scroller.jsx`, `theme.js`, `setup/styles.js` and `setup/socketBridge.js`.
`SHARED.json` names each file's source and the bridge commit they came from.
Change them in the bridge, then copy them over again, and check with:

```powershell
npm.cmd run check-shared -- C:\GIT\espidf\PSAVanCanBridgeNext_github_build
```
