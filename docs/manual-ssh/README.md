# SSH on the NAC by hand

A fallback for when the NAC UART Manager can't be used. Its "Set up SSH access" task
does all of this by itself.

1. Run `transfer.ps1` on the PC and follow what it prints. It sends `start.sh` and the
   bundled SSH server
   (`nac-uart-manager/src/nac_manager/nac_files/tmp/ssh/dropbearmulti`) to `/tmp/ssh`.
2. Run `sh /tmp/ssh/start.sh` on the NAC. SSH is then on port 2222, as `root` with an
   empty password, until the next reboot wipes `/tmp`.
