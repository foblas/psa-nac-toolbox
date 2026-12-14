#!/bin/sh
# Wireless Android Auto: the rare actions of nac-aawifi daemon (nac/apps/aawifi/src/,
# AA_WIRELESS.md). Must keep LF line endings.
#
#   aawifi-helper.sh ap-on SSID KEYFILE   the NAC's own hotspot (wifimgr) with
#                                         SSID and the key in KEYFILE, until ap-off
#   aawifi-helper.sh ap-off               the hotspot off, its own settings back
#   aawifi-helper.sh ap-lost              the hotspot went away by itself: only our config out
#   aawifi-helper.sh client-off           the NAC's Wi-Fi client off (it shares the
#                                         radio and its scans stall the session),
#                                         its networks without AutoConnect meanwhile
#   aawifi-helper.sh client-on            the client back on the networks it had
#   aawifi-helper.sh client-restore       at boot: AutoConnect back where a client-off
#                                         before the reboot took it
#   aawifi-helper.sh client-check         the client on a network? if not, a saved one in range
#   aawifi-helper.sh event TEXT           a line in the event log (below)
#
# The event log, /Data/mnt-wt/custom/var/aawifi-events.log, keeps what went on
# across reboots (/tmp and the journal, about 2 minutes here, don't): the
# daemon's decisions (66-aawifi.sh copies them), every hotspot try, and
# wifimgr's own lines when a start fails. At 64 KB it moves to .1.
#
# The hotspot settings are never changed: a config in /run (tmpfs) is
# bind-mounted over wifimgr's file while the hotspot is on, and unmounted after.
# Exit status 0 when it worked.

R=/run/nac-aawifi
C=/Data/mnt-wt/public/efs/wifi/shim-hostapd.conf
W="dbus-send --system --print-reply --dest=com.contiautomotive.WIFI.MgrService /com/contiautomotive/WIFI/WIFIObject com.contiautomotive.WIFIManager"
CM="dbus-send --system --print-reply --dest=net.connman"

EVENTS=/Data/mnt-wt/custom/var/aawifi-events.log
# The client's networks client-off took AutoConnect from, kept across a reboot
# (/run isn't): client-restore gives it back at boot (66-aawifi.sh).
KEEP=${EVENTS%/*}/aawifi-client.off

event() {
    mkdir -p "${EVENTS%/*}"
    [ -f "$EVENTS" ] && [ "$(wc -c < "$EVENTS")" -gt 65536 ] && mv -f "$EVENTS" "$EVENTS.1"
    echo "$(date '+%Y-%m-%d %H:%M:%S') up $(cut -d. -f1 /proc/uptime 2>/dev/null) $*" >> "$EVENTS"
}
# wifimgr's and hostapd's journal lines of the last $1 seconds, without its constant noise
wifimgr_lines() {
    journalctl -q --no-pager --since -"$1"s 2>/dev/null | grep -E 'wifimgr|hostapd|dnsmasq' |
        grep -vE 'P2P OUI|akmSuite|CsrWifiSmeMibAccess|ApFreeMessageContents|WifiApHandler|CSR_WIFI_SME_PRIM|unifi0 |Mode:|RTS thr|Encryption key|Power Management|Link Quality|Rx invalid|Tx excessive' |
        tail -n 15 | cut -c 1-200
}
mounted() { grep -q " $C " /proc/mounts; }
ap_address() { ip -4 addr show unifi1 2>/dev/null | grep -q "inet "; }
# the address alone can be left over from an earlier hotspot
ap_master() { iwconfig unifi1 2>/dev/null | grep -q "Mode:Master"; }
AP_TRIES=2   # then the daemon resets the Wi-Fi chip (RESCUE=1) and tries again
# wifimgr logged a failed hotspot start since $1 (seconds since the epoch)
bss_failed() {
    journalctl -q --no-pager --since -$(( $(date +%s) - $1 + 1 ))s 2>/dev/null |
        grep -qE "BSS-START FAIL|'BSS-START' command timed out"
}
autoconnect() { $CM "$1" net.connman.Service.SetProperty string:AutoConnect variant:boolean:"$2" > /dev/null 2>&1; }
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
    # The chip doesn't always start the hotspot: wifimgr logs "BSS-START FAIL" or
    # "'BSS-START' command timed out" and unifi1 stays Managed, and a later try
    # can work with nothing changed (bench 2026-12-09: six tries failed, the
    # seventh worked in 2 s). So try again at once, off and on, rather than wait
    # for the phone to ask again a minute or two later.
    try=1
    while :; do
        t0=$(date +%s)
        $W.ApEnable > /dev/null 2>&1
        i=0
        while [ $i -lt 25 ] && ! { ap_master && ap_address; }; do
            [ $i -ge 3 ] && bss_failed "$t0" && break
            sleep 1
            i=$((i + 1))
        done
        if ap_master && ap_address; then
            msg="ap-on: $(ip -4 addr show unifi1 | grep -o 'inet [0-9.]*') (try $try, $(( $(date +%s) - t0 )) s)"
            echo "$msg"
            event "$msg"
            exit 0
        fi
        msg="ap-on: try $try: unifi1 got no address ($(( $(date +%s) - t0 )) s)"
        echo "$msg"
        event "$msg"
        wifimgr_lines $(( $(date +%s) - t0 + 2 )) | while IFS= read -r l; do event "  | $l"; done
        [ $try -ge $AP_TRIES ] && exit 1
        $W.ApDisable > /dev/null 2>&1
        sleep 3
        try=$((try + 1))
    done
    ;;
ap-off)
    $W.ApDisable > /dev/null 2>&1
    sleep 3
    mounted && umount "$C"
    rm -f "$R/shim-hostapd.conf"
    event "ap-off: hotspot off"
    exit 0
    ;;
ap-lost)
    # the hotspot went away without the daemon (wifimgr restarted, or the NAC's
    # own hotspot switch): only our config out of wifimgr's way, no ApDisable (a
    # hotspot there now is the NAC's own)
    mounted && umount "$C"
    rm -f "$R/shim-hostapd.conf"
    event "ap-lost: the hotspot was gone; our config taken out of wifimgr's way"
    exit 0
    ;;
event)
    shift
    event "$*"
    exit 0
    ;;
client-off)
    # A Disconnect alone lasts seconds: connman's AutoConnect brings the client
    # back, and it shares the radio with the hotspot again (2026-12-09: the
    # phone went quiet ~7 s into every session, "No PingResponse"). So the
    # networks lose AutoConnect until client-on (or client-restore).
    : > "$R/client.services"
    for s in $($CM / net.connman.Manager.GetServices 2>/dev/null |
               sed -n 's/.*object path "\(\/net\/connman\/service\/wifi_[^"]*\)".*/\1/p'); do
        case "$(service_state "$s")" in
        online|ready|association|configuration)
            echo "$s" >> "$R/client.services"
            mkdir -p "${KEEP%/*}"
            grep -qxF "$s" "$KEEP" 2>/dev/null || echo "$s" >> "$KEEP"
            autoconnect "$s" false
            $CM "$s" net.connman.Service.Disconnect > /dev/null 2>&1
            echo "client-off: $s"
            event "client-off: $s"
            ;;
        esac
    done
    exit 0
    ;;
client-restore)
    # At boot: networks a client-off before the reboot left without AutoConnect
    # get it back (connman then joins them itself)
    [ -f "$KEEP" ] || exit 0
    for s in $(cat "$KEEP"); do
        autoconnect "$s" true
        event "client-restore: $s"
    done
    rm -f "$KEEP"
    exit 0
    ;;
client-on)
    [ -f "$R/client.services" ] || exit 0
    rc=0
    for s in $(cat "$R/client.services"); do
        autoconnect "$s" true
        i=0
        while [ $i -lt 6 ]; do
            $CM "$s" net.connman.Service.Connect > /dev/null 2>&1
            sleep 10
            case "$(service_state "$s")" in online|ready) break ;; esac
            i=$((i + 1))
        done
        st=$(service_state "$s")
        echo "client-on: $s $st"
        event "client-on: $s $st"
        case "$st" in online|ready) ;; *) rc=1 ;; esac
    done
    rm -f "$R/client.services" "$KEEP"
    exit $rc
    ;;
client-check)
    # The NAC's own client with nothing to do for Android Auto (the daemon asks
    # every 5 minutes while idle): on a network, fine (0). Else a saved network
    # in range (connman lists only those in range, the best first): connect it
    # once; 0 when it came online, 1 when not. No saved network in range (the
    # usual case in a car): 2, nothing done. On the bench (2026-12-09) the
    # client stayed off its network for an hour without anyone noticing.
    favorite=""
    for s in $($CM / net.connman.Manager.GetServices 2>/dev/null |
               sed -n 's/.*object path "\(\/net\/connman\/service\/wifi_[^"]*\)".*/\1/p'); do
        case "$(service_state "$s")" in online|ready) exit 0 ;; esac
        [ -z "$favorite" ] && $CM "$s" net.connman.Service.GetProperties 2>/dev/null |
            grep -A1 '"Favorite"' | grep -q 'boolean true' && favorite=$s
    done
    [ -n "$favorite" ] || exit 2
    $CM "$favorite" net.connman.Service.Connect > /dev/null 2>&1
    i=0
    while [ $i -lt 30 ]; do
        case "$(service_state "$favorite")" in online|ready) break ;; esac
        sleep 1; i=$((i + 1))
    done
    st=$(service_state "$favorite")
    event "client-check: not on a network; connected ${favorite##*/}: $st"
    case "$st" in online|ready) exit 0 ;; esac
    exit 1
    ;;
*)
    echo "usage: $0 ap-on SSID KEYFILE | ap-off | ap-lost | client-off | client-on | client-restore | client-check | event TEXT"
    exit 2
    ;;
esac
