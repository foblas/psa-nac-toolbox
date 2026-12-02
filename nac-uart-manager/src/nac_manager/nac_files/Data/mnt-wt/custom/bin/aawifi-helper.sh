#!/bin/sh
# Wireless Android Auto: the rare actions of nac-aawifi daemon (nac_src/aawifi/,
# AA_WIRELESS.md). Must keep LF line endings.
#
#   aawifi-helper.sh ap-on SSID KEYFILE   the NAC's own hotspot (wifimgr) with
#                                         SSID and the key in KEYFILE, until ap-off
#   aawifi-helper.sh ap-off               the hotspot off, its own settings back
#   aawifi-helper.sh client-off           the NAC's Wi-Fi client off (it shares the
#                                         radio and its scans stall the session)
#   aawifi-helper.sh client-on            the client back on the networks it had
#
# The hotspot settings are never changed: a config in /run (tmpfs) is
# bind-mounted over wifimgr's file while the hotspot is on, and unmounted after.
# Exit status 0 when it worked.

R=/run/nac-aawifi
C=/Data/mnt-wt/public/efs/wifi/shim-hostapd.conf
W="dbus-send --system --print-reply --dest=com.contiautomotive.WIFI.MgrService /com/contiautomotive/WIFI/WIFIObject com.contiautomotive.WIFIManager"
CM="dbus-send --system --print-reply --dest=net.connman"

mounted() { grep -q " $C " /proc/mounts; }
ap_address() { ip -4 addr show unifi1 2>/dev/null | grep -q "inet "; }
# the address alone can be left over from an earlier hotspot
ap_master() { iwconfig unifi1 2>/dev/null | grep -q "Mode:Master"; }
service_state() {
    $CM "$1" net.connman.Service.GetProperties 2>/dev/null |
        grep -A1 '"State"' | sed -n 's/.*string "\([a-z]*\)".*/\1/p' | tail -n 1
}

mkdir -p "$R"
chmod 700 "$R"

case "$1" in
ap-on)
    SSID=$2
    KEY=$(head -n 1 "$3" 2>/dev/null)
    [ -n "$SSID" ] && [ ${#KEY} -ge 8 ] || { echo "ap-on: SSID or key missing"; exit 1; }
    mounted && umount "$C"
    umask 077
    sed -e "s/^ssid=.*/ssid=$SSID/" -e "/^wpa_passphrase=/d" -e "/^wpa_psk=/d" "$C" > "$R/shim-hostapd.conf" &&
        echo "wpa_passphrase=$KEY" >> "$R/shim-hostapd.conf" || exit 1
    mount --bind "$R/shim-hostapd.conf" "$C" || exit 1
    $W.ApEnable > /dev/null 2>&1
    i=0
    while [ $i -lt 25 ] && ! { ap_master && ap_address; }; do sleep 1; i=$((i + 1)); done
    ap_master && ap_address && { echo "ap-on: $(ip -4 addr show unifi1 | grep -o 'inet [0-9.]*')"; exit 0; }
    echo "ap-on: unifi1 got no address"
    exit 1
    ;;
ap-off)
    $W.ApDisable > /dev/null 2>&1
    sleep 3
    mounted && umount "$C"
    rm -f "$R/shim-hostapd.conf"
    exit 0
    ;;
client-off)
    : > "$R/client.services"
    for s in $($CM / net.connman.Manager.GetServices 2>/dev/null |
               sed -n 's/.*object path "\(\/net\/connman\/service\/wifi_[^"]*\)".*/\1/p'); do
        case "$(service_state "$s")" in
        online|ready|association|configuration)
            $CM "$s" net.connman.Service.Disconnect > /dev/null 2>&1
            echo "$s" >> "$R/client.services"
            echo "client-off: $s"
            ;;
        esac
    done
    exit 0
    ;;
client-on)
    [ -f "$R/client.services" ] || exit 0
    rc=0
    for s in $(cat "$R/client.services"); do
        i=0
        while [ $i -lt 6 ]; do
            $CM "$s" net.connman.Service.Connect > /dev/null 2>&1
            sleep 10
            case "$(service_state "$s")" in online|ready) break ;; esac
            i=$((i + 1))
        done
        st=$(service_state "$s")
        echo "client-on: $s $st"
        case "$st" in online|ready) ;; *) rc=1 ;; esac
    done
    rm -f "$R/client.services"
    exit $rc
    ;;
*)
    echo "usage: $0 ap-on SSID KEYFILE | ap-off | client-off | client-on"
    exit 2
    ;;
esac
