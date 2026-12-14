# USB updater

The updater runs directly from `start.d/40-usbupdate.sh`. It has no native
build step. The [USB builder](../../../tools/make_usb_update.py) reads each
app's `app.toml` and packages the same files the manager installs.
See the [USB guide](../../../docs/guides/USB_UPDATES.md) and
[BusyBox integration tests](../../../tools/test_usbupdate.py).
