#!/bin/sh
# Wireless Android Auto: started at every boot by /Data/mnt-wt/custom/start.sh
# (after 65-aanav.sh, which loads libnac-aawifi.so into the Android Auto
# service), and run again by nac-uart-manager after a change (Tasks > Wireless
# Android Auto). See nac_src/AA_WIRELESS.md.
#
# Settings: /Data/mnt-wt/custom/etc/aawifi.conf (WIRELESS=1 to switch it on).
#
# With WIRELESS=1:
#   - Bluetooth: a patched copy of the NAC's own /usr/lib/libbt-spp.so.1.0 is
#     made in /run (tmpfs) and bind-mounted over it, and Bluetooth restarted:
#     the stack then serves Android Auto's wireless UUID on serial port "MIP"
#     (instead of the unused "PSA"). Only for the libraries this was made for
#     (firmware 42.01.72.32 and 44.07.05.22; the SHA-256 is checked before
#     and after the patch). If Bluetooth doesn't
#     come back with the MIP port, the mount is undone, Bluetooth restarted
#     without it, and FAILED keeps it from being tried again (until it's
#     deleted, or the settings change).
#   - firewall: TCP PORT and DHCP opened on unifi1 (the hotspot) only.
#   - the key for the hotspot is made once (etc/aawifi.key, 0600).
#   - nac-aawifi daemon runs (restarted if it stops), log /tmp/nac-aawifi.log.
#     Running this again restarts the daemon without cutting a session: the
#     old one leaves the hotspot to the new one (/run/nac-aawifi/handover).
# With WIRELESS=0 all of that is undone (the hotspot too). Nothing on the root filesystem
# changes; a reboot without this script leaves the NAC as it was.
# With WIRELESS=0 and RESCUE=1 (the default) only "nac-aawifi client-watch"
# runs: it puts the NAC's own Wi-Fi client back on its network and resets the
# Wi-Fi chip when that keeps failing (the chip can fail and stay off the
# network until then). RESCUE=0 switches it off too.
#
# Installed by nac-uart-manager from
# src/nac_manager/nac_files/Data/mnt-wt/custom/start.d/66-aawifi.sh. Must keep
# LF line endings.

CUSTOM=/Data/mnt-wt/custom
C=$CUSTOM/etc/aawifi.conf
KEY=$CUSTOM/etc/aawifi.key
FAILED=$CUSTOM/etc/aawifi.failed
BIN=$CUSTOM/bin
R=/run/nac-aawifi
STATE=/tmp/nac-aawifi.state
LOG=/tmp/nac-aawifi.log
SPP=/usr/lib/libbt-spp.so.1.0
# The libraries the patch is for, and what each becomes (the patched SHA-256)
patched_sha() {
    case "$1" in
        0a18694f26a4e3e40b36da3cb907cbc424de9bfb2f1927b75f9e23199773a8e7)   # 42.01.72.32
            echo 405630aee9d47b8c4ae0294cb63518e7b09d3626d8fd7696aca14798060f7865 ;;
        8003855095e3a8af117b721b7515dfb31b770ec8f5bacc4f36d2dcb4ca17768a)   # 44.07.05.22
            echo f6a3e739b539f749b99570c94cdc6655f65780f3accbc6ee7041e25334beb662 ;;
    esac
}
BT="dbus-send --system --print-reply --dest=com.contiautomotive.Bluetooth.MgrService"

state() { echo "$*" > "$STATE"; echo "$*"; sh "$BIN/aawifi-helper.sh" event "66-aawifi.sh: $*"; }
setting() { sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*\([^[:space:]#]*\).*/\1/p" "$C" 2>/dev/null | tail -n 1; }
spp_mounted() { grep -q " $SPP " /proc/mounts; }
mip_port() { $BT /com/contiautomotive/Serial/Manager/BtSppObject com.contiautomotive.Serial.Manager.GetDevices 2>/dev/null | grep -q "spp/local/MIP"; }
supervisor_pid() { cat "$R/supervisor.pid" 2>/dev/null; }

WIRELESS=$(setting WIRELESS); WIRELESS=${WIRELESS:-0}
RESCUE=$(setting RESCUE); RESCUE=${RESCUE:-1}
PORT=$(setting PORT); PORT=${PORT:-5288}
mkdir -p "$R"
chmod 700 "$R"

# 64-aafs.sh and 65-aanav.sh restart the same services (Bluetooth, Android Auto)
LOCK=/run/nac-aa.lock
if [ -d "${LOCK%/*}" ]; then   # a failed redirection would end the script
    exec 9> "$LOCK"
    flock -w 300 9 || echo "waited 300 s for $LOCK, going on"
fi

stop_daemon() {
    p=$(supervisor_pid)
    [ -n "$p" ] && kill "$p" 2>/dev/null
    for d in $(pidof nac-aawifi); do kill "$d" 2>/dev/null; done
    i=0
    while [ $i -lt 30 ] && pidof nac-aawifi > /dev/null; do sleep 1; i=$((i + 1)); done
    rm -f "$R/supervisor.pid"
}

# nac-aawifi $1 (daemon or client-watch), restarted if it stops. Its lines go to
# $LOG; its decisions and the handshake's outcome also to the event log, which
# survives a reboot (aawifi-helper.sh event)
start_supervisor() {
    : > "$LOG"
    nohup sh -c "echo \$\$ > $R/supervisor.pid
while :; do
    [ \$(wc -c < $LOG) -gt 1048576 ] && : > $LOG
    $BIN/nac-aawifi $1 $C 2>&1 | while IFS= read -r l; do
        echo \"\$l\" >> $LOG
        case \"\$l\" in *' daemon: '*|*' rfcomm: done'*) sh $BIN/aawifi-helper.sh event \"\$l\" ;; esac
    done
    sleep 5
done" > /dev/null 2>&1 < /dev/null 9>&- &   # without the lock's fd: it would hold the lock forever
    sleep 1
}

firewall() {   # -I to open, -D to close; each rule exactly once (this iptables has no working -C)
    for r in "INPUT -i unifi1 -p tcp --dport $PORT" "OUTPUT -o unifi1 -p tcp --sport $PORT" \
             "INPUT -i unifi1 -p udp --dport 67:68" "OUTPUT -o unifi1 -p udp --sport 67:68"; do
        while iptables -w -D ${r%% *} ${r#* } -j ACCEPT 2>/dev/null; do :; done
        [ "$1" = -I ] && iptables -w -I ${r%% *} 1 ${r#* } -j ACCEPT
    done
}

# The library is mapped while Bluetooth runs ("target is busy"): stop it first
unpatch() {
    spp_mounted || return 0
    systemctl stop bluetooth.service
    umount "$SPP"
    systemctl start bluetooth.service
}

# A stopped daemon leaves the hotspot (and the client off) for the next one, so a
# restart doesn't cut a session: put them back when no daemon follows.
put_back() {
    [ -f "$R/handover" ] || return 0
    read ap client < "$R/handover"
    rm -f "$R/handover"
    [ "$ap" = 1 ] && sh "$BIN/aawifi-helper.sh" ap-off > /dev/null
    [ "$client" = 1 ] && sh "$BIN/aawifi-helper.sh" client-on > /dev/null
    return 0
}

# After a reboot (/run is empty, so no daemon has the client off): the client's
# networks get back the AutoConnect a client-off before it took
[ -f "$R/client.services" ] || sh "$BIN/aawifi-helper.sh" client-restore > /dev/null

if [ "$WIRELESS" != 1 ]; then
    stop_daemon
    put_back
    firewall -D
    unpatch
    if [ "$RESCUE" != 0 ] && [ -x "$BIN/nac-aawifi" ]; then
        start_supervisor client-watch
        state "off: WIRELESS=0 in $C; Wi-Fi client watch $(pidof nac-aawifi), log $LOG"
    else
        state "off: WIRELESS=0 in $C"
    fi
    exit 0
fi

# --- the Bluetooth patch ---
sum=$(sha256sum "$SPP" | cut -d' ' -f1)
conf_sum=$(sha256sum "$C" 2>/dev/null | cut -d' ' -f1)
if ! spp_mounted; then
    PATCHED_SHA=$(patched_sha "$sum")
    if [ -z "$PATCHED_SHA" ]; then
        state "off: $SPP isn't the library the patch was made for (sha256 $sum)"
        exit 1
    fi
    if [ -f "$FAILED" ] && [ "$(cat "$FAILED")" = "$conf_sum" ]; then
        state "off: Bluetooth didn't come back with the patch (see $FAILED)"
        exit 1
    fi
    "$BIN/nac-aawifi" patch-spp "$SPP" "$R/libbt-spp.so.1.0"
    if [ "$(sha256sum "$R/libbt-spp.so.1.0" | cut -d' ' -f1)" != "$PATCHED_SHA" ]; then
        rm -f "$R/libbt-spp.so.1.0"
        state "error: the patched library came out wrong"
        exit 1
    fi
    mount --bind "$R/libbt-spp.so.1.0" "$SPP" || { state "error: mounting the patched library failed"; exit 1; }
    systemctl restart bluetooth.service
    i=0
    while [ $i -lt 40 ] && ! mip_port; do sleep 1; i=$((i + 1)); done
    if ! mip_port || ! systemctl is-active bluetooth.service > /dev/null 2>&1; then
        unpatch
        echo "$conf_sum" > "$FAILED"
        state "off: Bluetooth didn't come back with the patch; undone (see $FAILED)"
        exit 1
    fi
fi
rm -f "$FAILED"

# --- the rest ---
if [ ! -s "$KEY" ]; then
    (umask 077; head -c 24 /dev/urandom | md5sum | cut -c1-20 > "$KEY")
fi
firewall -I

stop_daemon
start_supervisor daemon
state "on: MIP port served, daemon $(pidof nac-aawifi), log $LOG"
exit 0
