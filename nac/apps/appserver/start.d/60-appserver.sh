#!/bin/sh
# NAC app service: started at every boot by /Data/mnt-wt/custom/start.sh.
# Runs nac-appserver, which serves the bridge's web app from a local copy in
# /Data/mnt-wt/custom/www on ws://127.0.0.1:18300 (loader v4 tries it before
# the bridge). Without a copy it refuses, and the loader goes to the bridge.
# Delete this script to stop it from starting.
#
# With "websocket=<port>" in /Data/mnt-wt/custom/etc/elm327.conf it also keeps
# the paired Bluetooth ELM327 ready and serves ws://<NAC>:<port>/ws for
# PyPSADiag's Websocket mode (Tasks > Custom > ELM327 websocket for PyPSADiag;
# docs/research/BLUETOOTH_SPP.md). Without that line it doesn't touch Bluetooth.
#
# It also serves the NAC settings page to phones on the bridge's Wi-Fi at
# http://<NAC>:18303/, which the bridge's http://<bridge>/nac sends them to. The
# port is open only on the Wi-Fi client interface (unifi0, the bridge's network;
# not the NAC's own hotspot on unifi1). nac-appserver answers there only while
# PHONE=1 in /Data/mnt-wt/custom/etc/appserver.conf (App service on the NAC page).
#
# It also keeps errorPageEnabled=false, the factory value, in the browser's
# settings.ini. With true, Connected Apps replaces any page by an error page
# while the NAC has no network, and that page (customErrorPagePath) is only a
# placeholder that doesn't exist: the app served from here was thrown away at
# every start before the Wi-Fi came up (docs/research/NAC_BROWSER.md). A
# customErrorPagePath of one's own is left alone.
#
# Installed by nac-uart-manager from
# nac/apps/appserver/start.d/60-appserver.sh;
# source in nac/apps/appserver/src/. Must keep LF line endings.

B=/Data/mnt-wt/custom/bin/nac-appserver
W=/Data/mnt-wt/custom/www
PIDFILE=/tmp/nac-appserver.pid
ELM327_CONF=/Data/mnt-wt/custom/etc/elm327.conf
BRW_INI=/Data/mnt-wt/ovip-sys-brw-webbrowser/userdata/brw/uid0bcid0/settings.ini
PHONE_PORT=18303
PHONE_IFACE=unifi0

error_page_on() {
  grep -q '^errorPageEnabled=true' "$BRW_INI" 2>/dev/null &&
    grep -q '^customErrorPagePath=.*/uidXaidY/' "$BRW_INI"
}
error_page_off() {
  cp -p "$BRW_INI" "$BRW_INI.fix" &&
    sed 's/^errorPageEnabled=true/errorPageEnabled=false/' "$BRW_INI" > "$BRW_INI.fix" &&
    [ -s "$BRW_INI.fix" ] && mv "$BRW_INI.fix" "$BRW_INI" && sync
}
if error_page_on; then
  error_page_off && echo "browser: errorPageEnabled was on, switched off"
  # Connected Apps rewrites the file about now and can put the old value back,
  # and reads the setting about 20 s later: look again in between.
  (for i in 1 2 3 4 5; do sleep 3; error_page_on && error_page_off; done) < /dev/null > /dev/null 2>&1 &
fi

[ -x "$B" ] || { echo "$B missing"; exit 1; }
mkdir -p "$W"

p=$(cat "$PIDFILE" 2>/dev/null)
if [ -n "$p" ] && grep -q nac-appserver /proc/$p/cmdline 2>/dev/null; then
  echo "already running ($p)"
  exit 0
fi
# The NAC's firewall drops everything by default, in both directions.
iptables -w -C INPUT -i "$PHONE_IFACE" -p tcp --dport "$PHONE_PORT" -j ACCEPT 2>/dev/null ||
  iptables -w -I INPUT 1 -i "$PHONE_IFACE" -p tcp --dport "$PHONE_PORT" -j ACCEPT
iptables -w -C OUTPUT -o "$PHONE_IFACE" -p tcp --sport "$PHONE_PORT" -j ACCEPT 2>/dev/null ||
  iptables -w -I OUTPUT 1 -o "$PHONE_IFACE" -p tcp --sport "$PHONE_PORT" -j ACCEPT
# The ELM327 websocket: a port from 1024 to 65535, else off.
PORT=$(sed -n 's/^websocket=\([0-9][0-9]*\)[[:space:]]*$/\1/p' "$ELM327_CONF" 2>/dev/null | tail -n 1)
if [ -n "$PORT" ] && [ "$PORT" -ge 1024 ] && [ "$PORT" -le 65535 ]; then
  # The NAC's firewall drops everything by default, in both directions.
  iptables -w -C INPUT -p tcp --dport "$PORT" -j ACCEPT 2>/dev/null ||
    iptables -w -I INPUT 1 -p tcp --dport "$PORT" -j ACCEPT
  iptables -w -C OUTPUT -p tcp --sport "$PORT" -j ACCEPT 2>/dev/null ||
    iptables -w -I OUTPUT 1 -p tcp --sport "$PORT" -j ACCEPT
  echo "ELM327 websocket on port $PORT"
  exec "$B" -w "$W" -p "$PIDFILE" -W "$PHONE_PORT" -E auto -D "$PORT"
fi
exec "$B" -w "$W" -p "$PIDFILE" -W "$PHONE_PORT"
