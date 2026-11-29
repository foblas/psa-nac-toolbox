#!/bin/sh
# Permanent SSH: started at every boot by /Data/mnt-wt/custom/start.sh.
# Root with a blank password, on PORT from any address (IFACE empty) or only
# on interface IFACE. Settings: /Data/mnt-wt/ssh/ssh.conf.
#
# Installed by nac-uart-manager from
# src/nac_manager/nac_files/Data/mnt-wt/custom/start.d/50-ssh.sh (Tasks >
# Enable SSH access, "Keep after reboot"); removed by Tasks > Remove
# permanent SSH. Must keep LF line endings.

P=/Data/mnt-wt/ssh
PORT=2222
IFACE=
[ -f "$P/ssh.conf" ] && . "$P/ssh.conf"

[ -x "$P/dropbearmulti" ] || { echo "$P/dropbearmulti missing"; exit 1; }

# dropbearmulti (built with /tmp/ssh in its PATH and SFTP server path) and
# session.sh use /tmp/ssh paths: make /tmp/ssh the permanent folder.
[ -L /tmp/ssh ] || { rm -rf /tmp/ssh; ln -s "$P" /tmp/ssh; }
ln -sf /tmp/ssh/scp /tmp/scp
for a in dropbear dropbearkey scp dbclient; do
  [ -e "$P/$a" ] || ln -s dropbearmulti "$P/$a"
done
[ -f "$P/hostkey" ] || "$P/dropbearkey" -t ed25519 -f "$P/hostkey"
[ -f "$P/session.sh" ] || { echo "$P/session.sh missing"; exit 1; }

# The NAC's firewall drops everything by default, in both directions.
# -w: start.sh runs the start.d scripts at the same time, and without it an
# iptables call that finds another holding the xtables lock fails at once
# (seen at boot: the OUTPUT rule was never added, so SSH went silent).
iptables -w -C INPUT ${IFACE:+-i $IFACE} -p tcp --dport $PORT -j ACCEPT 2>/dev/null ||
  iptables -w -I INPUT 1 ${IFACE:+-i $IFACE} -p tcp --dport $PORT -j ACCEPT
iptables -w -C OUTPUT ${IFACE:+-o $IFACE} -p tcp --sport $PORT -j ACCEPT 2>/dev/null ||
  iptables -w -I OUTPUT 1 ${IFACE:+-o $IFACE} -p tcp --sport $PORT -j ACCEPT

p=$(cat /tmp/ssh/dropbear.pid 2>/dev/null)
if [ -n "$p" ] && grep -q dropbear /proc/$p/cmdline 2>/dev/null; then
  echo "already running ($p)"
  exit 0
fi
/tmp/ssh/dropbear -B -p $PORT -r /tmp/ssh/hostkey -P /tmp/ssh/dropbear.pid -c /tmp/ssh/session.sh >/tmp/ssh/dropbear.log 2>&1
echo "dropbear started (rc=$?)"
