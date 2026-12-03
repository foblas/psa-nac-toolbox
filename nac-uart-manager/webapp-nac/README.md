# The NAC settings page

A Preact page for changing the custom apps' settings on the NAC, opened from the
bridge's web app. The plan, and the contract with the bridge app, are in
[../NAC_SETTINGS_PLAN.md](../NAC_SETTINGS_PLAN.md).

- **Output:** `dist/nac-page.js`, one ES5 script with its styles inside. It
  goes on the NAC as `share/appserver/nac-page.js`, where nac-appserver serves
  it (`GET nacpage.json`, `?nacpage=1`). `dist/nac-page.json` holds its size,
  its ID (as `nacpage.json` gives it) and a hash of its sources.
- **Requests:** only to nac-appserver, `ws://127.0.0.1:18300/?api=1`:
  `GET settings.json` and `POST settings.json` (the format is in
  `nac_src/appserver/settings.h`).
- **Opening and closing:** the script starts by itself where it is written into
  a page. The bridge app posts `{type: 'nac-open', theme}` and
  `{type: 'nac-theme', theme}` (`theme`: `{fill, bright, text, dim, chip}`).
  Back posts `'nac-close'` to the parent, or reloads when there is none.

## Build and test (on the PC)

```powershell
npm.cmd install
npm.cmd run build
npm.cmd test
```

- `build` runs webpack, then `check-page.cjs`: the bridge app's bundle checks
  (ES5, no HTTP loaders, no source map), plus printable ASCII only, no
  `</script`, and at most 128 KiB. Then it writes `dist/nac-page.json` and
  copies the page into `../src/nac_manager/nac_files/Data/mnt-wt/custom/share/appserver/`,
  where the manager's install and the USB package builder take it from.
  `tools/make_usb_update.py` refuses a page older than its sources
  (`tools/nac_page.py`), so commit `dist/` and the copy after each change.
- `test` builds, then runs `test/model.test.mjs` (the logic) and
  `test/page.test.cjs` (the built page in jsdom, against a fake
  nac-appserver).
- The tool versions are pinned to the bridge app's lock file.

## The shared kit

`src/shared/` holds unchanged copies of the bridge app's `ui.jsx`,
`Scroller.jsx`, `theme.js`, `setup/styles.js` and `setup/socketBridge.js`.
`SHARED.json` names each file's source and the bridge commit they came from.
Change them in the bridge, then copy them over again, and check with:

```powershell
npm.cmd run check-shared -- C:\GIT\espidf\PSAVanCanBridgeNext_github_build
```
