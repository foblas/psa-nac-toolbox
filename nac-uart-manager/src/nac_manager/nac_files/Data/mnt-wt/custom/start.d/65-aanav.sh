#!/bin/sh
# Android Auto turn-by-turn: started at every boot by /Data/mnt-wt/custom/start.sh,
# and run again by nac-uart-manager after a change (Tasks > Android Auto
# turn-by-turn). Loads libnac-aanav.so into the NAC's Android Auto service, so
# the phone sends its turns and distances (nac-appserver: GET navigation.json).
# See nac_src/ANDROID_AUTO.md.
#
# Settings: /Data/mnt-wt/custom/etc/aanav.conf (ENABLED=0 leaves the service
# alone; START=1 also asks the phone to start the feed; TURN_IMAGE=1, the
# default, makes the hook ask the phone for its turn pictures too).
#
# How: a systemd drop-in in /run (tmpfs, so nothing on the root filesystem
# changes and nothing is left after a reboot) sets LD_PRELOAD, and the
# service is restarted once to apply it. Nothing is restarted when the
# service already runs the way the settings ask.
#
# If the service doesn't stay up with the hook, the drop-in is removed, the
# service restarted without it, and that build of the library is remembered
# in FAILED: it isn't tried again (at the next boot either) until the settings
# or the library change. Status for the manager: STATE.
#
# Installed by nac-uart-manager from
# src/nac_manager/nac_files/Data/mnt-wt/custom/start.d/65-aanav.sh; the
# library's source is nac_src/aanav/. Must keep LF line endings.

L=/Data/mnt-wt/custom/bin/libnac-aanav.so
C=/Data/mnt-wt/custom/etc/aanav.conf
FAILED=/Data/mnt-wt/custom/etc/aanav.failed
UNIT=oip-pi-androidauto.service
D=/run/systemd/system/oip-pi-androidauto.service.d
F=$D/50-aanav.conf
STATE=/tmp/nac-aanav.state
PROC=/proc
SETTLE=20   # seconds the service must stay up with the hook

state() { echo "$*" > "$STATE"; echo "$*"; }

# KEY=0|1 without sourcing the file (a broken file must not stop us); the last one wins
setting() { sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*\([01]\).*/\1/p" "$C" 2>/dev/null | tail -n 1; }

pid_of_service() { pidof conn_AndroidAutoProjection.out | cut -d' ' -f1; }
hooked() { p=$(pid_of_service); [ -n "$p" ] && grep -q libnac-aanav "$PROC/$p/maps" 2>/dev/null; }

ENABLED=$(setting ENABLED); ENABLED=${ENABLED:-1}
START=$(setting START); START=${START:-0}
TURN_IMAGE=$(setting TURN_IMAGE); TURN_IMAGE=${TURN_IMAGE:-1}

want=""
off="off: ENABLED=0 in $C"
if [ "$ENABLED" = 1 ]; then
  if [ ! -f "$L" ]; then
    off="off: $L missing"
  else
    sum=$(sha256sum "$L" | cut -d' ' -f1)
    if [ -f "$FAILED" ] && [ "$(cat "$FAILED")" = "$sum" ]; then
      off="off: the Android Auto service didn't stay up with this build of the hook (see $FAILED)"
    else
      want="[Service]
Environment=LD_PRELOAD=$L"
      [ "$START" = 1 ] && want="$want
Environment=NAC_AANAV_START=1"
      [ "$TURN_IMAGE" = 1 ] && want="$want
Environment=NAC_AANAV_IMAGE=1"
    fi
  fi
fi

have=$(cat "$F" 2>/dev/null)
if [ "$want" = "$have" ]; then
  if [ -n "$want" ] && hooked; then
    state "on: hooked into pid $(pid_of_service)"
    exit 0
  fi
  if [ -z "$want" ] && ! hooked; then
    state "$off"
    exit 0
  fi
fi

# Change the drop-in and restart the service to apply it
if [ -n "$want" ]; then
  mkdir -p "$D" && printf '%s\n' "$want" > "$F.new" && mv -f "$F.new" "$F"
else
  rm -f "$F"
fi
systemctl daemon-reload
systemctl reset-failed "$UNIT" 2>/dev/null
systemctl restart "$UNIT"

if [ -z "$want" ]; then
  if hooked; then
    state "error: the Android Auto service still has the hook after a restart"
    exit 1
  fi
  state "$off"
  exit 0
fi

# The hook is in: the service must stay up with it, with the same pid
sleep 3
first=$(pid_of_service)
sleep "$SETTLE"
if [ -n "$first" ] && [ "$(pid_of_service)" = "$first" ] && systemctl is-active "$UNIT" >/dev/null 2>&1 &&
   hooked; then
  state "on: hooked into pid $first"
  exit 0
fi

# It didn't: take the hook out again, and don't try this build again
echo "$sum" > "$FAILED.new" && mv -f "$FAILED.new" "$FAILED"
rm -f "$F"
systemctl daemon-reload
systemctl reset-failed "$UNIT" 2>/dev/null
systemctl restart "$UNIT"
state "off: the Android Auto service didn't stay up with the hook; removed again (see $FAILED)"
exit 1
