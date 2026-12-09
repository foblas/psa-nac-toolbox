#!/bin/sh
# Android Auto full screen: started at every boot by /Data/mnt-wt/custom/start.sh,
# and run again by nac-uart-manager or the NAC settings page after a change
# (Tasks > Android Auto full screen). See nac_src/AA_FULLSCREEN.md.
#
# Settings: /Data/mnt-wt/custom/etc/aafs.conf (FULLSCREEN=1 to switch it on;
# HIDE_COLUMNS=1, the default, also moves the side columns away while Android
# Auto is in front).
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
#     touches follow the new size). That one through 65-aanav.sh, which owns
#     the service's LD_PRELOAD and adds libnac-aafs.so to it while our drop-in
#     exists: it fixes the service's crop and touches for phones that choose 720p.
#   - with HIDE_COLUMNS=1: copies of the two side columns' QML (read-only
#     datastore, checked by SHA-256) are made in /run with three lines more
#     (below the screen and transparent while the status line is in its
#     projection state, "SMALL"), bind-mounted over the originals, and the
#     process that draws them (ovip-sys-hmi-uifwkappprocess.service)
#     restarted.
# With FULLSCREEN=0 all of that is undone, with the same restarts, but only if
# anything was on. Nothing on the root filesystem changes; a reboot without
# this script leaves the NAC as it came. Nothing is restarted when the NAC
# already runs the way the settings ask.
#
# If AndroidAutoApp doesn't stay up patched, everything is undone and that
# build of the library is remembered in FAILED: it isn't tried again (at the
# next boot either) until the library changes or FAILED is deleted (the
# manager does when it applies the settings). If the columns' process doesn't
# stay up with the copies, only they are undone. Status for the manager: STATE.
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
COLUMNS=ovip-sys-hmi-uifwkappprocess.service
D=/run/systemd/system/ovip-sys-connsrv-androidauto.service.d
F=$D/50-aafs.conf
R=/run/nac-aafs
H=/home/root
QD=/media/datastore/ui/HMIApplications/UIFramework/UIFwkApplications/HMIInternalApplication/qml/StatusBar
QL=LWHDScreenUILogicZ5.qml
QL_SHA=669a764529f436b50df3781cd0d5c16f4039f51d4c22abddea5b4ad735815983   # 42.01.72.32
QR=RWHDScreenUILogicZ5.qml
QR_SHA=f9a928324eb9e3fc6789368c9d5a00f0ff67a7f855d06fe6a82ba6431ddb52e5   # 42.01.72.32
STATE=/tmp/nac-aafs.state
LOG=/tmp/nac-aafs.log
CROP_LOG=/tmp/nac-aafs-crop.log   # the library's report from the Android Auto service
AANAV=/Data/mnt-wt/custom/start.d/65-aanav.sh
LOCK=/run/nac-aa.lock
PROC=/proc
SETTLE=20   # seconds AndroidAutoApp must stay up patched
COLUMNS_SETTLE=10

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
service_pid() { pidof conn_AndroidAutoProjection.out | cut -d' ' -f1; }
# the library in the Android Auto service too (only through 65-aanav.sh)
crop_loaded() { [ ! -f "$AANAV" ] || { p=$(service_pid); [ -n "$p" ] && grep -q libnac-aafs "$PROC/$p/maps" 2>/dev/null; }; }
crop_state() {
    [ -f "$AANAV" ] || { echo "720p phones: no crop fix ($AANAV missing)"; return; }
    p=$(service_pid)
    r=$(grep "^pid=$p crop=" "$CROP_LOG" 2>/dev/null | tail -n 1 | sed 's/.*crop=//; s/ touch=/, touch /')
    echo "720p crop ${r:-not reported}"
}
QM=$(readlink -f "$QD" 2>/dev/null); QM=${QM:-$QD}   # /proc/mounts has the real path (/media is a link)
# also a copy deleted while mounted: /proc/mounts then has "<path>\040(deleted)"
column_mounted() { grep -qF -e " $QM/$1 " -e " $QM/$1\040(deleted) " "$PROC/mounts"; }
columns_pid() { pidof HMIInternalApplication | cut -d' ' -f1; }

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
    # The service last: 65-aanav.sh puts libnac-aafs.so (the 720p crop) into its
    # LD_PRELOAD while our drop-in F exists, and restarts it
    rm -f "$CROP_LOG"
    if [ -f "$AANAV" ]; then
        NAC_AA_LOCKED=1 NAC_AA_RESTART=1 sh "$AANAV" > /dev/null 2>&1
    else
        systemctl restart "$SERVICE"
    fi
}

# The full screen out; restart only if AndroidAutoApp may have read any of it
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

# The columns' copies out; restart their process only if one was mounted
columns_off() {
    was=""
    for q in $QL $QR; do
        if column_mounted $q; then
            umount -l "$QD/$q"
            was=1
        fi
    done
    rm -rf "$R/qml"
    if [ -n "$was" ]; then
        systemctl reset-failed "$COLUMNS" 2>/dev/null
        systemctl restart "$COLUMNS"
    fi
}

# Prints what the columns are like afterwards
columns_on() {
    if column_mounted $QL && column_mounted $QR && grep -q aafsHide "$R/qml/$QL" 2>/dev/null &&
       grep -q aafsHide "$R/qml/$QR" 2>/dev/null; then
        echo "side columns away while Android Auto is in front"
        return 0
    fi
    columns_off > /dev/null   # half of it (one mounted): start again
    if [ "$(sha256sum "$QD/$QL" 2>/dev/null | cut -d' ' -f1)" != "$QL_SHA" ] ||
       [ "$(sha256sum "$QD/$QR" 2>/dev/null | cut -d' ' -f1)" != "$QR_SHA" ]; then
        echo "side columns left as they are: not the QML this was made for"
        return 1
    fi
    mkdir -p "$R/qml"
    printf '%s\n' \
        '    // nac-uart-manager (Android Auto full screen): off the screen while a projection is in front' \
        '    property bool aafsHide: StatusLineApi.statusBarState === "SMALL"' \
        '    y: aafsHide ? ScreenInfo.height : 0' \
        '    opacity: aafsHide ? 0 : 1' > "$R/qml/insert"
    for q in $QL $QR; do
        sed '/^    width: 320$/r '"$R/qml/insert" "$QD/$q" > "$R/qml/$q"
        if [ "$(grep -c aafsHide "$R/qml/$q")" != 3 ]; then
            rm -rf "$R/qml"
            echo "side columns left as they are: the copy of $q came out wrong"
            return 1
        fi
    done
    for q in $QL $QR; do
        if ! mount --bind "$R/qml/$q" "$QD/$q"; then
            columns_off > /dev/null
            echo "side columns left as they are: mounting $q failed"
            return 1
        fi
    done
    systemctl reset-failed "$COLUMNS" 2>/dev/null
    systemctl restart "$COLUMNS"
    first=$(columns_pid)
    sleep "$COLUMNS_SETTLE"
    if [ -n "$first" ] && [ "$(columns_pid)" = "$first" ] && systemctl is-active "$COLUMNS" > /dev/null 2>&1; then
        echo "side columns away while Android Auto is in front"
        return 0
    fi
    columns_off > /dev/null
    echo "side columns left as they are: their process didn't stay up with the copies; undone"
    return 1
}

FULLSCREEN=$(setting FULLSCREEN); FULLSCREEN=${FULLSCREEN:-0}
HIDE_COLUMNS=$(setting HIDE_COLUMNS); HIDE_COLUMNS=${HIDE_COLUMNS:-1}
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

# Done: the columns follow (away only with the full screen on and HIDE_COLUMNS=1)
finish() {   # rc, what the full screen is like
    if [ "$1" = 0 ] && [ -n "$on" ] && [ "$HIDE_COLUMNS" = 1 ]; then
        cols=$(columns_on)
    else
        columns_off
        cols="side columns as they came"
        if column_mounted $QL || column_mounted $QR; then
            state "error: $2; the side columns' copies are still mounted"
            exit 1
        fi
    fi
    state "$2; $cols"
    exit "$1"
}

if [ -z "$on" ]; then
    undo
    if loaded || mounted; then
        state "error: still on after undoing it"
        exit 1
    fi
    finish 0 "$off"
fi

if [ "$(cat "$F" 2>/dev/null)" = "$DROPIN" ] && mounted && [ "$(cat "$R/home/cfg" 2>/dev/null)" = "$CFG" ] &&
   patched && crop_loaded; then
    finish 0 "on: AndroidAutoApp pid $(app_pid) patched, 1080p cfg mounted, $(crop_state)"
fi

# --- switch it on ---
if ! mounted; then
    rm -rf "$R/home"
    mkdir -p "$R/home" && cp -a "$H/." "$R/home/"
fi
printf '%s\n' "$CFG" > "$R/home/cfg"
if ! mounted && ! mount --bind "$R/home" "$H"; then
    rm -rf "$R/home"
    on=""
    finish 1 "error: mounting the cfg over $H failed"
fi
mkdir -p "$D" && printf '%s\n' "$DROPIN" > "$F.new" && mv -f "$F.new" "$F"
restart_all

# AndroidAutoApp must stay up patched, with the same pid
i=0
while [ $i -lt 15 ] && ! patched; do sleep 1; i=$((i + 1)); done
first=$(app_pid)
sleep "$SETTLE"
if [ -n "$first" ] && [ "$(app_pid)" = "$first" ] && systemctl is-active "$APP" > /dev/null 2>&1 && patched; then
    finish 0 "on: AndroidAutoApp pid $first patched, 1080p cfg mounted, $(crop_state)"
fi

# It didn't: take it all out again, and don't try this build again
why=$(tail -n 1 "$LOG" 2>/dev/null)
echo "$sum" > "$FAILED.new" && mv -f "$FAILED.new" "$FAILED"
undo
on=""
finish 1 "off: AndroidAutoApp didn't stay up patched (${why:-no report from the library}); undone (see $FAILED)"
