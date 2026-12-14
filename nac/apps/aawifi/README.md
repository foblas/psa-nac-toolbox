# Wireless Android Auto

`src/` contains the daemon and hook. The shell helper lives in `bin/`.
The scripts in `bench/` are for experiments and stay out of packages.

For individual USB updates, install `aanav` too. Its startup script loads
the wireless hook. See the [wireless notes](../../../docs/research/AA_WIRELESS.md)
and [package contents](app.toml).
