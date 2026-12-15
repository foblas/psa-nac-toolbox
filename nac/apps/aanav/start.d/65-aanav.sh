#!/bin/sh
# Android Auto turn-by-turn: started at every boot by /Data/mnt-wt/custom/start.sh,
# and run again by nac-uart-manager after a change (Tasks > Android Auto
# turn-by-turn). Loads libnac-aanav.so into the NAC's Android Auto service, so
# the phone sends its turns and distances (nac-appserver: GET navigation.json).
# See docs/research/ANDROID_AUTO.md.
#
# Settings: /Data/mnt-wt/custom/etc/aanav.conf (ENABLED=0 leaves the service
# alone; START=1 also asks the phone to start the feed; TURN_IMAGE=1, the
# default, makes the hook ask the phone for its turn pictures too; LANES=1,
# an experiment, makes it report Android Auto 1.6, so the phone sends lanes).
# LOG=1 makes the hook and nac-appserver log the directions; they read it from
# the file themselves, so changing it restarts nothing.
# Wireless Android Auto (etc/aawifi.conf, WIRELESS=1) adds libnac-aawifi.so to
# the same LD_PRELOAD, with AAWIFI_PORT; the rest of it is 66-aawifi.sh.
# Android Auto full screen adds libnac-aafs.so (its 720p crop) while it is on,
# i.e. while 64-aafs.sh's drop-in for AndroidAutoApp (AAFS_DROPIN) exists;
# 64-aafs.sh runs this script with NAC_AA_LOCKED=1 (it holds LOCK already)
# and NAC_AA_RESTART=1 (restart the service even if the drop-in stays).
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
# nac/apps/aanav/start.d/65-aanav.sh; the
# library's source is nac/apps/aanav/src/. Must keep LF line endings.

L=/Data/mnt-wt/custom/bin/libnac-aanav.so
C=/Data/mnt-wt/custom/etc/aanav.conf
AW=/Data/mnt-wt/custom/bin/libnac-aawifi.so
AWC=/Data/mnt-wt/custom/etc/aawifi.conf
AF=/Data/mnt-wt/custom/bin/libnac-aafs.so
AAFS_DROPIN=/run/systemd/system/ovip-sys-connsrv-androidauto.service.d/50-aafs.conf
FAILED=/Data/mnt-wt/custom/etc/aanav.failed
UNIT=oip-pi-androidauto.service
D=/run/systemd/system/oip-pi-androidauto.service.d
F=$D/50-aanav.conf
STATE=/tmp/nac-aanav.state
PROC=/proc
SETTLE=20   # seconds the service must stay up with the hook
LOCK=/run/nac-aa.lock   # shared with 64-aafs.sh and 66-aawifi.sh: they restart the same services

state() { echo "$*" > "$STATE"; echo "$*"; }

if [ "$NAC_AA_LOCKED" != 1 ] && [ -d "${LOCK%/*}" ]; then   # a failed redirection would end the script
    exec 9> "$LOCK"
    flock -w 300 9 || echo "waited 300 s for $LOCK, going on"
fi

# KEY=0|1 without sourcing the file (a broken file must not stop us); the last one wins
setting() { sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*\([01]\).*/\1/p" "${2:-$C}" 2>/dev/null | tail -n 1; }
number() { sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*\([0-9][0-9]*\).*/\1/p" "$2" 2>/dev/null | tail -n 1; }

pid_of_service() { pidof conn_AndroidAutoProjection.out | cut -d' ' -f1; }
# every library of $libs (separated by spaces) mapped (empty $libs: none of ours mapped)
hooked() {
  p=$(pid_of_service)
  [ -n "$p" ] || return 1
  if [ -z "$libs" ]; then
    grep -qE "libnac-aanav|libnac-aawifi|libnac-aafs" "$PROC/$p/maps" 2>/dev/null
    return $?
  fi
  for l in $libs; do
    grep -q "${l##*/}" "$PROC/$p/maps" 2>/dev/null || return 1
  done
  return 0
}

ENABLED=$(setting ENABLED); ENABLED=${ENABLED:-0}   # off by default, as every app's switch
START=$(setting START); START=${START:-0}
TURN_IMAGE=$(setting TURN_IMAGE); TURN_IMAGE=${TURN_IMAGE:-1}
LANES=$(setting LANES); LANES=${LANES:-0}   # experiment: protocol 1.6

WIRELESS=$(setting WIRELESS "$AWC"); WIRELESS=${WIRELESS:-0}
AW_PORT=$(number PORT "$AWC"); AW_PORT=${AW_PORT:-5288}

want=""
libs=""
off="off: ENABLED=0 in $C"
if [ "$ENABLED" = 1 ]; then
  if [ ! -f "$L" ]; then
    off="off: $L missing"
  else
    libs=$L
  fi
fi
if [ "$WIRELESS" = 1 ] && [ -f "$AW" ]; then
  libs="$libs${libs:+ }$AW"   # a list with spaces; LD_PRELOAD gets it with ':'
fi
if [ -f "$AAFS_DROPIN" ] && [ -f "$AF" ]; then
  libs="$libs${libs:+ }$AF"
fi
if [ -n "$libs" ]; then
  sum=$(for l in $libs; do sha256sum "$l" | cut -d' ' -f1; done | tr '\n' ' ')
  if [ -f "$FAILED" ] && [ "$(cat "$FAILED")" = "$sum" ]; then
    off="off: the Android Auto service didn't stay up with this build of the hook (see $FAILED)"
    libs=""
  else
    want="[Service]
Environment=LD_PRELOAD=$(echo $libs | tr ' ' ':')"
    if [ "$ENABLED" = 1 ] && [ -f "$L" ]; then
      [ "$START" = 1 ] && want="$want
Environment=NAC_AANAV_START=1"
      [ "$TURN_IMAGE" = 1 ] && want="$want
Environment=NAC_AANAV_IMAGE=1"
      [ "$LANES" = 1 ] && want="$want
Environment=NAC_AANAV_LANES=1"
    fi
    case "$libs" in *libnac-aawifi*) want="$want
Environment=AAWIFI_PORT=$AW_PORT" ;; esac
  fi
fi

have=$(cat "$F" 2>/dev/null)
if [ "$want" = "$have" ] && [ "$NAC_AA_RESTART" != 1 ]; then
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
