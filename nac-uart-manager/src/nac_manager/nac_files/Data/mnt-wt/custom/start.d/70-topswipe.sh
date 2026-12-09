#!/bin/sh
# Swipe volume: started at every boot by /Data/mnt-wt/custom/start.sh.
# Runs nac-topswipe, which changes the volume when you drag along the top bar
# of the screen. Settings: /Data/mnt-wt/custom/etc/topswipe.conf (ENABLED=1
# switches it on; off by default, as every app's switch).
#
# Also run after each change on the NAC settings page (apply=restart in
# share/topswipe/settings), so it must not block: it starts the program in
# the background, makes a running one re-read its settings (SIGHUP), or stops
# it when switched off.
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
p=$(cat "$PIDFILE" 2>/dev/null)
running=
[ -n "$p" ] && grep -q nac-topswipe /proc/$p/cmdline 2>/dev/null && running=$p

if [ "${ENABLED:-0}" != 1 ]; then
  if [ -n "$running" ]; then
    kill "$running"
    echo "disabled in $C: stopped $running"
  else
    echo "disabled in $C"
  fi
  exit 0
fi
[ -x "$B" ] || { echo "$B missing"; exit 1; }

if [ -n "$running" ]; then
  kill -HUP "$running"
  echo "already running ($running): settings re-read"
  exit 0
fi
"$B" -c "$C" -p "$PIDFILE" < /dev/null &
echo "started ($!)"
