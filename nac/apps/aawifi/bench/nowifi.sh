#!/bin/sh
# Wireless Android Auto research: runs wireless.sh with the NAC's Wi-Fi client
# disconnected (as in a car), so the shared radio serves only the hotspot.
# Disconnects the ConnMan service $1 (default: the bench's home network),
# runs the DLT capture and wireless.sh for $2 s (default 240), then
# connects the service again (retrying for up to 2 minutes). Log:
# /tmp/aa-ap/nowifi.log. Meant to run under nohup: SSH over that Wi-Fi is
# gone while it runs.
SVC=${1:-/net/connman/service/wifi_acc35849c8ac_426c75654f7973746572426172_managed_psk}
T=${2:-240}
D=/tmp/aa-ap
L=$D/nowifi.log
log() { echo "$(date +%T) $*" >> $L; }
state() {
    dbus-send --system --print-reply --dest=net.connman $SVC net.connman.Service.GetProperties 2>/dev/null |
        grep -A1 '"State"' | grep -o 'string "[a-z]*"' | tail -1
}
: > $L
log "client before: $(state), $(iwconfig unifi0 2>/dev/null | grep -o 'Frequency:[0-9.]* GHz')"
dbus-send --system --print-reply --dest=net.connman $SVC net.connman.Service.Disconnect > /dev/null 2>&1
sleep 3
log "client after Disconnect: $(state), $(iwconfig unifi0 2>/dev/null | grep -o 'Access Point: [^ ]*')"

rm -f $D/dlt-aa.done
$D/dltcap2.sh $((T + 40)) > /dev/null 2>&1 &
sleep 2
$D/wireless.sh $T > /dev/null 2>&1
log "wireless.sh finished"
while [ ! -f $D/dlt-aa.done ]; do sleep 2; done

i=0
while [ $i -lt 12 ]; do
    dbus-send --system --print-reply --dest=net.connman $SVC net.connman.Service.Connect > /dev/null 2>&1
    sleep 10
    s=$(state)
    log "Connect attempt $((i + 1)): $s"
    case "$s" in *online*|*ready*) break ;; esac
    i=$((i + 1))
done
log "client at the end: $(state), $(ip -4 addr show unifi0 | grep -o 'inet [0-9.]*')"
log "done"
