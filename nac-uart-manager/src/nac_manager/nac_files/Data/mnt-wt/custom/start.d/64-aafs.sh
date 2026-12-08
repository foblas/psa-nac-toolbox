#!/bin/sh
# Android Auto full screen: started at every boot by /Data/mnt-wt/custom/start.sh,
# and run again by nac-uart-manager or the NAC settings page after a change
# (Tasks > Android Auto full screen). See nac_src/AA_FULLSCREEN.md.
#
# Settings: /Data/mnt-wt/custom/etc/aafs.conf (FULLSCREEN=1 to switch it on).
#
# With FULLSCREEN=1 (only on the firmware it was made for: the SHA-256 of
# libAAutoHMILib is checked first):
#   - /home/root/cfg asks AndroidAutoApp for 1080p video, of which the
#     middle 1920x720 is shown. /home/root is on the read-only root
#     filesystem, so a copy of it with cfg is made in /run (tmpfs) and
#     bind-mounted over it.
#   - a systemd drop-in in /run loads libnac-aafs.so into AndroidAutoApp; it
#     patches the app's visible area to the whole width as the app starts.
#   - AndroidAutoApp is restarted to read both, then Bluetooth (a restart of
#     that app leaves Bluetooth stuck otherwise, AA_WIRELESS.md) and the
#     Android Auto service (oip-pi-androidauto.service: its picture and
#     touches follow the new size).
# With FULLSCREEN=0 all of that is undone, with the same restarts, but only if
# anything was on. Nothing on the root filesystem changes; a reboot without
# this script leaves the NAC as it came. Nothing is restarted when the NAC
# already runs the way the settings ask.
#
# If AndroidAutoApp doesn't stay up patched, everything is undone and that
# build of the library is remembered in FAILED: it isn't tried again (at the
# next boot either) until the library changes or FAILED is deleted (the
# manager does when it applies the settings). Status for the manager: STATE.
#
# 64-aafs.sh, 65-aanav.sh and 66-aawifi.sh restart the same services, and
# start.sh starts them all at once: each takes LOCK first.
#
# Installed by nac-uart-manager from
# src/nac_manager/nac_files/Data/mnt-wt/custom/start.d/64-aafs.sh; the
# library's source is nac_src/aafs/. Must keep LF line endings.

C=/Data/mnt-wt/custom/etc/aafs.conf
L=/Data/mnt-wt/custom/bin/libnac-aafs.so
FAILED=/Data/mnt-wt/custom/etc/aafs.failed
HMILIB=/usr/lib/ovip/AAuto/libAAutoHMILib.so.1.0.0
HMI_SHA=b7d3a29c64d4fb2ab88f6a12c273b569d6dbbd72233124801c684c9622a8a270   # 42.01.72.32
APP=ovip-sys-connsrv-androidauto.service
SERVICE=oip-pi-androidauto.service
D=/run/systemd/system/ovip-sys-connsrv-androidauto.service.d
F=$D/50-aafs.conf
R=/run/nac-aafs
H=/home/root
STATE=/tmp/nac-aafs.state
LOG=/tmp/nac-aafs.log
LOCK=/run/nac-aa.lock
PROC=/proc
SETTLE=20   # seconds AndroidAutoApp must stay up patched

CFG="readFromFile=true
screenWidth=1920
screenHeight=1080
widthMargin=0
heigthMargin=360
videoDPI=240
videoResolution=1080p"

state() { echo "$*" > "$STATE"; echo "$*"; }
setting() { sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*\([01]\).*/\1/p" "$C" 2>/dev/null | tail -n 1; }

app_pid() { pidof AndroidAutoApp | cut -d' ' -f1; }
mounted() { grep -q " $H " "$PROC/mounts"; }
loaded() { p=$(app_pid); [ -n "$p" ] && grep -q libnac-aafs "$PROC/$p/maps" 2>/dev/null; }
patched() { p=$(app_pid); loaded && grep -qE "^pid=$p (patched|already) " "$LOG" 2>/dev/null; }

if [ -d "${LOCK%/*}" ]; then   # a failed redirection would end the script
    exec 9> "$LOCK"
    flock -w 300 9 || echo "waited 300 s for $LOCK, going on"
fi

restart_all() {
    systemctl daemon-reload
    rm -f "$LOG"   # the app (not root) writes it
    systemctl reset-failed "$APP" 2>/dev/null
    systemctl restart "$APP"
    i=0
    while [ $i -lt 15 ] && [ -z "$(app_pid)" ]; do sleep 1; i=$((i + 1)); done
    systemctl restart bluetooth.service
    systemctl restart "$SERVICE"
}

# Everything out; restart only if AndroidAutoApp may have read any of it
undo() {
    was=""
    { [ -f "$F" ] || mounted || loaded; } && was=1
    rm -f "$F"
    mounted && umount -l "$H"
    rm -rf "$R/home"
    if [ -n "$was" ]; then
        restart_all
    fi
}

FULLSCREEN=$(setting FULLSCREEN); FULLSCREEN=${FULLSCREEN:-0}
DROPIN="[Service]
Environment=LD_PRELOAD=$L"

on=""
off="off: FULLSCREEN=0 in $C"
if [ "$FULLSCREEN" = 1 ]; then
    if [ ! -f "$L" ]; then
        off="off: $L missing"
    elif [ "$(sha256sum "$HMILIB" 2>/dev/null | cut -d' ' -f1)" != "$HMI_SHA" ]; then
        off="off: $HMILIB isn't the one this was made for (firmware 42.01.72.32)"
    else
        sum=$(sha256sum "$L" | cut -d' ' -f1)
        if [ -f "$FAILED" ] && [ "$(cat "$FAILED")" = "$sum" ]; then
            off="off: AndroidAutoApp didn't stay up with this build of the library (see $FAILED)"
        else
            on=1
        fi
    fi
fi

if [ -z "$on" ]; then
    undo
    if loaded || mounted; then
        state "error: still on after undoing it"
        exit 1
    fi
    state "$off"
    exit 0
fi

if [ "$(cat "$F" 2>/dev/null)" = "$DROPIN" ] && mounted && [ "$(cat "$R/home/cfg" 2>/dev/null)" = "$CFG" ] &&
   patched; then
    state "on: AndroidAutoApp pid $(app_pid) patched, 1080p cfg mounted"
    exit 0
fi

# --- switch it on ---
if ! mounted; then
    rm -rf "$R/home"
    mkdir -p "$R/home" && cp -a "$H/." "$R/home/"
fi
printf '%s\n' "$CFG" > "$R/home/cfg"
if ! mounted && ! mount --bind "$R/home" "$H"; then
    rm -rf "$R/home"
    state "error: mounting the cfg over $H failed"
    exit 1
fi
mkdir -p "$D" && printf '%s\n' "$DROPIN" > "$F.new" && mv -f "$F.new" "$F"
restart_all

# AndroidAutoApp must stay up patched, with the same pid
i=0
while [ $i -lt 15 ] && ! patched; do sleep 1; i=$((i + 1)); done
first=$(app_pid)
sleep "$SETTLE"
if [ -n "$first" ] && [ "$(app_pid)" = "$first" ] && systemctl is-active "$APP" > /dev/null 2>&1 && patched; then
    state "on: AndroidAutoApp pid $first patched, 1080p cfg mounted"
    exit 0
fi

# It didn't: take it all out again, and don't try this build again
why=$(tail -n 1 "$LOG" 2>/dev/null)
echo "$sum" > "$FAILED.new" && mv -f "$FAILED.new" "$FAILED"
undo
state "off: AndroidAutoApp didn't stay up patched (${why:-no report from the library}); undone (see $FAILED)"
exit 1
