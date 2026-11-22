#!/bin/sh
# NAC app service: started at every boot by /Data/mnt-wt/custom/start.sh.
# Runs nac-appserver, which serves the bridge's web app from a local copy in
# /Data/mnt-wt/custom/www on ws://127.0.0.1:18300 (loader v4 tries it before
# the bridge). Without a copy it refuses, and the loader goes to the bridge.
# Delete this script to stop it from starting.
#
# Installed by nac-uart-manager from
# src/nac_manager/nac_files/Data/mnt-wt/custom/start.d/60-appserver.sh;
# source in nac_src/appserver/. Must keep LF line endings.

B=/Data/mnt-wt/custom/bin/nac-appserver
W=/Data/mnt-wt/custom/www
PIDFILE=/tmp/nac-appserver.pid

[ -x "$B" ] || { echo "$B missing"; exit 1; }
mkdir -p "$W"

p=$(cat "$PIDFILE" 2>/dev/null)
if [ -n "$p" ] && grep -q nac-appserver /proc/$p/cmdline 2>/dev/null; then
  echo "already running ($p)"
  exit 0
fi
exec "$B" -w "$W" -p "$PIDFILE"
