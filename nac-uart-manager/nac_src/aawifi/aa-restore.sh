#!/bin/sh
# Stops a wireless.sh run and puts everything back (the same steps as its end).
kill $(ps | grep "wireless.sh" | grep -v grep | awk '{print $1}') 2>/dev/null
sleep 1
pkill -f "nac-aawifi rfcomm" 2>/dev/null
C=/Data/mnt-wt/public/efs/wifi/shim-hostapd.conf
iptables -w -D INPUT -i unifi1 -p tcp --dport 5288 -j ACCEPT 2>/dev/null
iptables -w -D OUTPUT -o unifi1 -p tcp --sport 5288 -j ACCEPT 2>/dev/null
iptables -w -D INPUT -i unifi1 -p udp --dport 67:68 -j ACCEPT 2>/dev/null
iptables -w -D OUTPUT -o unifi1 -p udp --sport 67:68 -j ACCEPT 2>/dev/null
dbus-send --system --print-reply --dest=com.contiautomotive.WIFI.MgrService /com/contiautomotive/WIFI/WIFIObject com.contiautomotive.WIFIManager.ApDisable >/dev/null 2>&1
sleep 3
mount | grep -q shim-hostapd && umount $C
rm -f /tmp/aa-ap/passphrase /tmp/aa-ap/shim-24.conf /run/systemd/system/oip-pi-androidauto.service.d/60-aawifi.conf
systemctl daemon-reload
systemctl restart oip-pi-androidauto.service
sleep 5
P=$(pidof conn_AndroidAutoProjection.out)
echo "restored: firewall unifi1 rules $(iptables -S | grep -c unifi1), $(grep ^ssid= $C), hotspot mounts $(mount | grep -c shim-hostapd), AA pid $P aawifi $(grep -c libnac-aawifi /proc/$P/maps) aanav $(grep -c libnac-aanav /proc/$P/maps)"
