#!/bin/sh
# Wireless Android Auto research, the whole chain for $1 s (default 600):
# libnac-aawifi.so in the Android Auto service, the 2.4 GHz test hotspot, the
# Bluetooth handshake on MIP, then CEDevice.connect with the wireless device
# path. Everything is put back at the end.
T=${1:-600}
D=/tmp/aa-ap
L=$D/wireless.log
C=/Data/mnt-wt/public/efs/wifi/shim-hostapd.conf
DROPIN=/run/systemd/system/oip-pi-androidauto.service.d/60-aawifi.conf
HOOK=/Data/mnt-wt/custom/aa-wireless/libnac-aawifi.so
URL=usb:///dev/bus/usb/999/001
W="dbus-send --system --print-reply --dest=com.contiautomotive.WIFI.MgrService /com/contiautomotive/WIFI/WIFIObject com.contiautomotive.WIFIManager"
S="dbus-send --system --print-reply --dest=com.contiautomotive.Bluetooth.MgrService /com/contiautomotive/serial/spp/local/MIP com.contiautomotive.Serial.Device"
A="dbus-send --system --print-reply --dest=com.contiautomotive.AAPService /com/contiautomotive/AAPService com.contiautomotive.AAPService.CEDevice"
log() { echo "$(date +%T) $*" >> $L; }
rules() {
    iptables -w $1 INPUT $2 -i unifi1 -p tcp --dport 5288 -j ACCEPT
    iptables -w $1 OUTPUT $2 -o unifi1 -p tcp --sport 5288 -j ACCEPT
    iptables -w $1 INPUT $2 -i unifi1 -p udp --dport 67:68 -j ACCEPT
    iptables -w $1 OUTPUT $2 -o unifi1 -p udp --sport 67:68 -j ACCEPT
}
: > $L
: > /tmp/nac-aawifi-hook.log

# 1. the hook
printf "[Service]\nEnvironment=LD_PRELOAD=/Data/mnt-wt/custom/bin/libnac-aanav.so:%s\nEnvironment=AAWIFI_PORT=5288\n" "$HOOK" > $DROPIN
systemctl daemon-reload
systemctl restart oip-pi-androidauto.service
sleep 5
P=$(pidof conn_AndroidAutoProjection.out)
log "Android Auto service pid $P, hook mapped: $(grep -c libnac-aawifi /proc/$P/maps 2>/dev/null)"
log "hook: $(tail -2 /tmp/nac-aawifi-hook.log | tr "\n" " ")"

# 2. the hotspot
PASS=$(head -c 12 /dev/urandom | md5sum | cut -c1-16)
echo "$PASS" > $D/passphrase
chmod 600 $D/passphrase
sed -e "s/^ssid=.*/ssid=NAC-AA-test/" -e "/^wpa_passphrase=/d" -e "/^wpa_psk=/d" $C > $D/shim-24.conf
echo "wpa_passphrase=$PASS" >> $D/shim-24.conf
mount --bind $D/shim-24.conf $C
log "ApEnable: $($W.ApEnable 2>&1 | tail -1 | cut -c1-30)"
i=0
while [ $i -lt 20 ] && ! ip -4 addr show unifi1 | grep -q inet; do sleep 1; i=$((i+1)); done
sleep 3
IP=$(ip -4 addr show unifi1 | grep -o "inet [0-9.]*" | cut -d" " -f2)
BSSID=$(cat /sys/class/net/unifi1/address)
log "access point: $(iwconfig unifi1 | grep -o "Mode:[A-Za-z]*  Frequency:[0-9.]* GHz") ip $IP bssid $BSSID"
rules -I 1

# 3. the handshake, then the session
PTY=$($S.GetName | sed -n "s/.*string \"\(.*\)\"/\1/p")
log "waiting for the phone on MIP ($PTY)"
end=$(( $(date +%s) + T ))
last=""
connected=0
hooklines=0
while [ $(date +%s) -lt $end ]; do
    st=$($S.GetStatus 2>&1 | tail -1 | tr -d " " | sed "s/boolean//")
    if [ "$st" = true ] && [ "$last" != true ]; then
        log "MIP connected"
        $D/nac-aawifi rfcomm $PTY $IP 5288 NAC-AA-test $D/passphrase $BSSID 15 >> $L 2>&1 &
        # at once, unless a session is running: LaunchAOA waits up to 20 s for
        # the phone's TCP connection
        if ! grep -E "LaunchAOA: session|session closed|no phone connection" /tmp/nac-aawifi-hook.log | tail -1 | grep -q "LaunchAOA: session"; then
            log "CEDevice.connect($URL, 1): $($A.connect string:$URL int32:1 2>&1 | tr "\n" " " | sed "s/  */ /g" | cut -c1-200)"
            connected=$((connected + 1))
        fi
        wait
        st=$($S.GetStatus 2>&1 | tail -1 | tr -d " " | sed "s/boolean//")
    fi
    last=$st
    n=$(wc -l < /tmp/nac-aawifi-hook.log)
    if [ "$n" -gt "$hooklines" ]; then
        tail -n $((n - hooklines)) /tmp/nac-aawifi-hook.log | sed "s/^/  hook: /" >> $L
        hooklines=$n
    fi
    sleep 1
done

# 4. put everything back
rules -D ""
log "ApDisable: $($W.ApDisable 2>&1 | tail -1 | cut -c1-30)"
sleep 3
umount $C && log "hotspot config restored: $(grep -E "^ssid=" $C)"
rm -f $D/passphrase $D/shim-24.conf $DROPIN
systemctl daemon-reload
systemctl restart oip-pi-androidauto.service
sleep 5
P=$(pidof conn_AndroidAutoProjection.out)
log "Android Auto service back without the hook: pid $P, aawifi mapped: $(grep -c libnac-aawifi /proc/$P/maps 2>/dev/null), aanav mapped: $(grep -c libnac-aanav /proc/$P/maps 2>/dev/null)"
log "done"
