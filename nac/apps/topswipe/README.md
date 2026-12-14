# Swipe volume

`src/gesture.c` handles swipe detection and settings. The native tests in
`src/test_topswipe.c` run with `make -C nac test` on Linux. Keep defaults in
`etc/topswipe.conf` and `share/topswipe/settings` in sync with the
[manager settings](../../../manager/src/nac_manager/topswipe.py).
See the [package contents](app.toml).
