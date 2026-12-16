# USB updater

The updater runs directly from `start.d/40-usbupdate.sh`. It has no native
build step. The [USB builder](../../../tools/make_usb_update.py) reads each
app's `app.toml` and packages the same files the manager installs.
See the [USB guide](../../../docs/guides/USB_UPDATES.md) and
[BusyBox integration tests](../../../tools/test_usbupdate.py).

The update page is embedded in the script. It reads the local `status.js`
file even while the app service is being replaced. It reads the vehicle
ambience through `Device.GetCarBrand()` and `Device.GetHMITheme()` and listens
for `themeSet` from `HMI.Settings`. Keep the bright accents in sync with
[`theme.js`](../../webapp/src/shared/theme.js). Without native bindings it uses blue.

With the webapp dependencies, Playwright and Chrome installed, run
`node tools/test_usb_screen.cjs` from the repository root to exercise the
embedded page offline at SD, HD, WHD and full browser height. Set `NAC_SHOTS`
to an existing directory to save screenshots.
