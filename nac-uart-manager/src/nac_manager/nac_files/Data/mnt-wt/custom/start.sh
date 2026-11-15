#!/bin/sh
# nac-custom runner: runs /Data/mnt-wt/custom/start.d/*.sh once at boot
# (started by /etc/systemd/system/nac-custom.service), in name order, in the
# background, each logged to /tmp/nac-custom/<name>.log.
# Delete a script to stop it; create /Data/mnt-wt/custom/disabled to skip
# them all at the next boot.
#
# Installed by nac-uart-manager from
# src/nac_manager/nac_files/Data/mnt-wt/custom/start.sh (Tasks > Enable SSH
# access, "Keep after reboot"). Must keep LF line endings.

mkdir -p /tmp/nac-custom
for f in /Data/mnt-wt/custom/start.d/*.sh; do
  [ -f "$f" ] || continue
  n=$(basename "$f" .sh)
  echo "$(date) $n" >> /tmp/nac-custom/boot.log
  sh "$f" > "/tmp/nac-custom/$n.log" 2>&1 < /dev/null &
done
