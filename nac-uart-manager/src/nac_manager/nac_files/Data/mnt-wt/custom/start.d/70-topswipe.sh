#!/bin/sh
# Swipe volume: started at every boot by /Data/mnt-wt/custom/start.sh.
# Runs nac-topswipe, which changes the volume when you drag along the top bar
# of the screen. Settings: /Data/mnt-wt/custom/etc/topswipe.conf (ENABLED=0
# there stops it from starting).
#
# Installed by nac-uart-manager from
# src/nac_manager/nac_files/Data/mnt-wt/custom/start.d/70-topswipe.sh
# (Tasks > Swipe volume: install); source in nac_src/topswipe/.
# Must keep LF line endings.

B=/Data/mnt-wt/custom/bin/nac-topswipe
C=/Data/mnt-wt/custom/etc/topswipe.conf
PIDFILE=/tmp/nac-topswipe.pid

# Read ENABLED without sourcing the file (a broken file must not stop us)
ENABLED=$(sed -n 's/^[[:space:]]*ENABLED[[:space:]]*=[[:space:]]*\([01]\).*/\1/p' "$C" 2>/dev/null | tail -n 1)
if [ "${ENABLED:-1}" != 1 ]; then
  echo "disabled in $C"
  exit 0
fi
[ -x "$B" ] || { echo "$B missing"; exit 1; }

p=$(cat "$PIDFILE" 2>/dev/null)
if [ -n "$p" ] && grep -q nac-topswipe /proc/$p/cmdline 2>/dev/null; then
  echo "already running ($p)"
  exit 0
fi
exec "$B" -c "$C" -p "$PIDFILE"
