# Notes for coding agents

Traps that cost time again and again in past sessions. The device details live
in the docs named here; this file is the short list to read first.

## Editing files

- **Backslash escapes.** For code with backslash escapes (C `printf("...\n")`,
  sed `\1`, shell `\(`), for example in `nac-uart-manager/nac_src/` and the NAC
  shell scripts, use your editor tool directly. Don't write the change as
  Python or sed run from a shell heredoc or `python -c`. The shell or the
  Python string literal interprets the escapes on the way: `\n` becomes a real
  line break and `\1` a control character, and the file needs a second fix.
  If you really need a scripted bulk edit, write the script to its own file,
  use raw strings (`r'''...'''`) for every literal with a backslash, run the
  file, and search the result for the escape before building.
- **Unique anchors.** A scripted search-and-replace must anchor on text that
  occurs once. One script stopped because its anchor appeared twice.
- **LF line endings** for everything that runs on the NAC (`start.d/*.sh`,
  `bin/*.sh`). Check them after copying files from Windows.

## Windows shell (Git Bash / MSYS)

- **MSYS rewrites arguments that look like paths** (`/tmp/x`, `/usr/...`) in
  commands it passes to Windows programs, including `ssh` and `scp` command
  lines. Turning that off with `MSYS_NO_PATHCONV=1` also stops Windows `ssh`
  from finding its key. So set it only on the single command that needs it.
- **Windows tools print Windows paths.** `sha256sum` on a Windows path put a
  `\` in front of the hash. In tests, use `hashlib` instead.
- **Python output is cp1252 by default** and fails on characters like `ő` or
  `→`. `python -I` ignores `PYTHONIOENCODING`. Write output to a file opened
  with `encoding='utf-8'`, or call `sys.stdout.reconfigure(encoding='utf-8')`.
- **Timeouts:** a wait loop inside a command needs a tool timeout well above
  the loop's own length. A 60 s timeout around a 60 s wait fails even when the
  thing it waited for worked.

## The bench NAC

- **Rebooting the NAC.** The only reboot that is clean and works is the one
  the manager's reboot task uses (`nac-uart-manager/src/nac_manager/actions/reboot.py`):

  ```sh
  sync; setsid sh -c 'sleep 2; DBUS_SYSTEM_BUS_ADDRESS=unix:path=/run/dbus/system_bus_socket /sbin/reboot >/tmp/nac-reboot.log 2>&1; echo rc=$? >>/tmp/nac-reboot.log' </dev/null >/dev/null 2>&1 &
  ```

  `/sbin/reboot` is the NAC's `nsm-reboot`. It asks the Node State Manager
  over D-Bus, so the apps shut down as when the car switches off.
  - Without the bus address it prints "Failed to connect to dbus", exits 1,
    and the NAC stays up. Over SSH or the UART that is easy to miss, so check
    the uptime afterwards: a reboot that worked shows it under a few minutes.
  - `setsid` with a short delay lets the SSH command return before the link
    drops.
  - Don't use `echo b > /proc/sysrq-trigger` (used once as a workaround). It
    reboots the kernel at once, with no clean shutdown of the apps or the
    persistence stores.
- **`/tmp` is wiped by every reboot or power cut,** including test programs
  and captures copied there. After a reboot, SSH over Wi-Fi takes from under a
  minute to about 4 minutes to come back.
- **Commands outside an SSH login shell** (UART console, scripts, daemons)
  need `DBUS_SYSTEM_BUS_ADDRESS=unix:path=/run/dbus/system_bus_socket`.
  Without it, D-Bus calls, the reboot included, silently do nothing.
  See `nac-uart-manager/nac_src/BUILD.md`.
- **UART console** (`root`, empty password): a wait loop left running blocks
  it. Send Ctrl-C before the next command.
- **Reading the DLT log** (`dlt-receive`) needs temporary loopback firewall
  rules for port 3490. Remove them afterwards. See
  `nac-uart-manager/nac_src/ANDROID_AUTO.md`.
- **Don't restart `AndroidAutoApp`** to reload a hook: it leaves the NAC's
  Bluetooth stuck until `bluetooth.service` is restarted. See
  `nac-uart-manager/nac_src/AA_WIRELESS.md`.
- **Wireless Android Auto with `CLIENT_OFF=1` cuts SSH** while a session runs.
  Use the UART then.
- **Building NAC programs** (`nac-uart-manager/tools/build_nac.py`): commit the
  source first and build from a clean tree. The programs carry
  `git describe --dirty` as their version.
