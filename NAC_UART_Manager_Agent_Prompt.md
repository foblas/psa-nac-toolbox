# Coding Agent Specification: NAC UART Manager

## Objective

Build a **real, working Windows-hosted Python terminal application** to manage a Linux-based Peugeot/Citroën NAC head unit through its **debug UART serial console**. It should automate repetitive tasks previously performed manually: console login and shell commands, inspecting device information, temporary firewall modifications, starting/stopping temporary services, and transferring files from a Windows computer to the NAC. The system must be **modular and extensible**, like a small framework with discrete commands/actions and a terminal user interface (TUI).

Do not merely write an implementation plan. Deliver tested source code, tests, configuration examples, packaging instructions, and a README. Use multiple source files with a maintainable architecture. Start with a reliable, useful MVP, then implement further functionality without sacrificing safety or observability.

## Known target environment (verified from actual NAC console output)

| Property | Value |
|---|---|
| UART console prompt | `root@imx6x-std:~#` (prompt may change) |
| Account | Root login via UART, no password required |
| OS / CPU | Linux `3.10.53...-rt56`, ARMv7 hard-float, Freescale i.MX6 Cortex-A9 |
| BusyBox | v1.21.1 |
| Root filesystem | UBIFS, read-only (`ubi0_51 on / type ubifs (ro,relatime)`) |
| Writable temporary filesystem | `/tmp` tmpfs, approx. 400 MB total; contents lost on reboot |
| Root home | `/home/root`, read-only |
| Network interface | `unifi0` |
| NAC IP during testing | `192.168.100.29/24` (dynamic; never hardcode) |
| Windows PC IP during testing | `192.168.100.3` (dynamic; never hardcode) |
| Firewall | iptables, original INPUT and OUTPUT default policies `DROP` |
| `nc` applet | `busybox nc` with `-l`, double `-ll` (persistent with `-e`), `-p PORT`, `-e PROG` |
| `ftpd` applet | `busybox ftpd [-wvS] [-t N] [-T N] [DIR]`; anonymous, inetd-style |
| Missing BusyBox applet | `tcpsvd` not present |
| Available BusyBox applets | `ftpd`, `httpd` (others to be discovered on device) |
| SSH | A statically linked ARM `dropbear` / `dropbearmulti` was cross-compiled externally and transferred to `/tmp/ssh` |
| Root account entry | `root::0:0:root:/home/root:/bin/sh` (shadow configuration not yet verified) |
| PTY support | `/dev/ptmx` exists, `devpts` mounted at `/dev/pts` |

Assume none of these values are permanent: **discover and revalidate the live device state on every new connection**. The UART serial port and baud rate are unknown and must be configurable. Do not presume that files in `/tmp`, firewall rules, IP addresses, or running processes persist after a reboot.

## User experience

The operator runs a Windows Python CLI such as `python -m nac_manager`. It opens a keyboard-driven, readable TUI (prefer **Textual** + **pyserial**, with minimal other dependencies). The application operates through the **UART console as its control plane** and performs local Windows operations, such as serving or sending files, as needed. Network transfer is optional: the tool must remain useful when the NAC has only UART connectivity.

Proposed screens or panes:

- **Dashboard:** serial connection status, device prompt, detected device name, kernel, BusyBox version, IP/interface, writable space, firewall summary, services, last action/result.
- **Serial console:** interactive terminal with history and clear separation of user typing vs programmatic commands. Do not send automation into an active interactive user command.
- **Actions:** searchable/categorized action list; inspect parameters and show the exact planned shell and Windows commands before execution; hotkeys to run/undo.
- **File transfer:** select local Windows file(s), choose NAC destination, see progress, integrity verification, restart/retry options.
- **Firewall:** list rules and policies, add/remove specific temporary rules, view which rules are managed by the app, optionally create and restore a guarded snapshot.
- **Services:** manage known short-lived processes (Netcat raw shell, Netcat file receiver, Dropbear, BusyBox FTP, custom HTTP file manager), PID/port, status and stop operations.
- **Journal:** chronological operation log with status, before/after checks, stdout/stderr (where separable), parameters, reversible/irreversible badge, and a one-click/keyboard undo where safe.
- **Settings:** serial port/baud/parity/flow control; device network interface/IP; Windows bind/source address; ports; paths; timeouts; known helper binaries.

TUI must work on Windows 11 in Windows Terminal/PowerShell. Offer a `--no-tui` CLI for scripts and testability (e.g. `nac-manager status`, `nac-manager action list`, `nac-manager action run ...`, `nac-manager journal`, `nac-manager action undo <id>`). Keep all business logic independent of the TUI.

## Technical architecture (multiple files, extensible)

Use Python 3.11+ with type hints, structured results, dataclasses or Pydantic where useful, and a small number of targeted packages. Suggested tree (adapt if a better structure is justified):

```text
nac-uart-manager/
  pyproject.toml
  README.md
  config.example.toml
  src/nac_manager/
    __init__.py
    __main__.py
    config.py
    models.py
    events.py
    app.py
    tui/
      app.py
      dashboard.py
      console.py
      actions.py
      firewall.py
      services.py
      transfers.py
      journal.py
    transports/
      base.py
      serial_uart.py
      tcp_sender.py
    shell/
      session.py
      command_runner.py
      quoting.py
      discovery.py
    actions/
      base.py
      registry.py
      device_info.py
      firewall.py
      services.py
      transfers.py
      files.py
      diagnostics.py
    transfers/
      netcat.py
      http.py
      checksums.py
    journal/
      storage.py
      records.py
      recovery.py
    utils/
      timeouts.py
      redaction.py
  tests/
    fixtures/
    test_uart_protocol.py
    test_command_runner.py
    test_actions.py
    test_firewall.py
    test_journal.py
    test_transfers.py
```

Core abstractions:

1. **Transport**: open/close/read/write UART with reconnection, timeout, and no confusion between serial control and network transfer. Mockable in tests.
2. **ShellSession / CommandRunner**: serial shell state machine; robust command execution, result framing and exit status capture; no reliance on fixed prompt text; single-flight locking/queue.
3. **Action**: unique ID, description, typed parameters, preconditions, check/plan/apply/verify/undo methods, idempotence declaration, danger level, reversibility classification, and optional dry-run.
4. **ActionRegistry**: automatic discovery or explicit registration of action modules; easy to add new functionality without editing the core TUI.
5. **Journal**: durable local Windows SQLite database or JSONL+index. Record action arguments, timestamps, device fingerprint/session, exact commands, outcomes, created resources, before-state and undo metadata. Save continuously; survive app crashes.
6. **Task/TransferManager**: long-running transfer progress, cancellation, checksums and cleanup; never freeze the TUI.
7. **ServiceManager**: track process identity, ownership and lifecycle, and stop only managed processes.

Do not implement operations as a giant collection of unstructured shell strings embedded in UI widgets. Build testable action classes and reusable shell command templates.

## Serial UART and robust execution (high priority)

- Let user choose COM port from detected `pyserial` ports, baud rate and serial settings; allow save per device.
- Handle login banners, initial prompt, busy/slow shell, line echo, ANSI/control sequences, shell continuation prompts, missing prompts, and CRLF/LF conventions.
- Treat UART as an unreliable stream: chunking, delayed output, echo, asynchronous kernel messages, interrupted connections.
- Establish shell readiness with a harmless probe (`printf`), not assumptions about prompt name.
- For automated commands, use unique output markers plus explicit shell exit-code capture, e.g. `printf` markers around a command in one shell context; account for command echo and accidental marker appearance in output. Prefer randomized nonces, clear framing, serialized command dispatch, explicit timeouts and cancellation. Avoid assuming separate stderr is available over serial.
- For interactive commands that take over stdin (`nc -l`, editors, etc.), start them in a controlled background wrapper or handle foreground mode explicitly; do not hang waiting for a normal prompt. Record PID and verify with `netstat`, `ps`, or `/proc` when supported.
- Safely quote all filenames/arguments and reject shell metacharacter injection; validate ports/IPs/paths. Never concatenate raw user-supplied input into shell command strings.
- No destructive automated login/recovery loops; operator can take over console when automation cannot synchronize.
- UART is always the recovery path, even if the network goes down.
- Treat terminal line endings carefully: transferred `.sh` scripts must be LF-only. Prior script failed because `#!/bin/sh\r\n` produced `not found` / `can't cd` errors. Optionally normalize scripts before upload, and verify their first line/format.

## Built-in action catalog: previous NAC commands and workflows

Implement these as distinct actions with explicit plans, verification and reverse actions where applicable. Examples are *templates*; inspect command support on this specific BusyBox build.

### A. Diagnostics (read-only; no undo)

```sh
uname -a
cat /proc/cpuinfo
id
ip addr
ifconfig -a
netstat -lnt
busybox --list
busybox nc --help
busybox ftpd --help
df -h /tmp
mount
cat /proc/sys/net/ipv6/bindv6only
iptables -L INPUT -n -v
iptables -L OUTPUT -n -v
iptables -S
ps
```

Provide structured output where possible and retain raw output in the journal. Show network reachability and validate live IPs before transfers. `ping -c 3 192.168.100.3` is the correct syntax; `ping -c 192.168.100.3` is invalid.

### B. Firewall: add and remove precisely scoped rules

Previously used examples (PC `192.168.100.3`, NAC interface `unifi0`):

```sh
# Example: allow the PC to initiate a TCP connection to NAC port 9001
iptables -I INPUT 1 -i unifi0 -s 192.168.100.3 -p tcp --dport 9001 -j ACCEPT
iptables -I OUTPUT 1 -o unifi0 -d 192.168.100.3 -p tcp --sport 9001 -j ACCEPT

# Reverse: delete the exact corresponding rule specifications
iptables -D INPUT -i unifi0 -s 192.168.100.3 -p tcp --dport 9001 -j ACCEPT
iptables -D OUTPUT -o unifi0 -d 192.168.100.3 -p tcp --sport 9001 -j ACCEPT
```

Also support managed ports `23` (raw shell), `2121` (FTP control), `2222` (Dropbear), `8080` (HTTP file manager), and arbitrary user-selected ports, using configurable network parameters. Never blindly duplicate rules. Prefer unique comments where the kernel/iptables build supports them; otherwise record exact rule specs and compare counters/order. Inserting at position 1 avoids an existing DROP/REJECT rule blocking the new connection. Treat incoming and corresponding outgoing rules as a transaction, with rollback if the second step fails.

The earlier manual **open firewall** commands were:

```sh
iptables -P INPUT ACCEPT
iptables -P OUTPUT ACCEPT
iptables -F INPUT
iptables -F OUTPUT
```

These **delete existing IPv4 filter rules and change policies**, so a simple inverse command is *not* sufficient. If implementing this as an optional expert-only action:

- Display a clear warning and require explicit confirmation.
- Save the full original ruleset to the **host-side journal** before any change (prefer `iptables-save`, if available); verify capture and provide an escape hatch using UART.
- Offer a **Restore Snapshot** action that uses `iptables-restore` if available, or else reconstructs known rules with careful validation; if exact restoration cannot be guaranteed, mark as **manual recovery only** and refuse to claim automatic undo.
- Also record and restore policies. Preserve any unrelated chains/rules and do not touch the FORWARD chain or non-filter tables without explicit intent.
- Default to scoped rules, not blanket `ACCEPT` / flushing.

The target firmware may reapply firewall rules at boot; never treat reboot as guaranteed restoration without verifying.

### C. Managed services and reverse operations

**Raw remote shell via BusyBox Netcat** (previously tested):

```sh
busybox nc -ll -p 23 -e /bin/sh &
```

`-ll` with `-e` is specifically supported by this BusyBox 1.21.1 build as a persistent listener. It is a **raw TCP shell, not a real Telnet daemon**, and has no PTY. Action must start, verify port/process, journal PID/port, and stop **only the process it created** (verify command line/process start if possible). Warn that it has no authentication.

**Simple Netcat file receiver** (prior working workflow):

```sh
mkdir -p /tmp/ssh
busybox nc -l -p 9001 > /tmp/ssh/dropbear
```

Run as a managed background transfer job or carefully execute in a foreground UART mode. Ensure the chosen destination is writable, avoid unintended overwrite, terminate on completion or cancellation, and journal any created/overwritten file. Readily support multiple files one by one. If overwriting, backup the previous version when feasible and provide restore.

**Dropbear SSH**, if supplied as a binary by operator (not built by this Windows app):

```sh
mkdir -p /tmp/ssh
chmod 755 /tmp/ssh/dropbear /tmp/ssh/dropbearkey
/tmp/ssh/dropbearkey -t ed25519 -f /tmp/ssh/hostkey
/tmp/ssh/dropbear -E -B -p 2222 -r /tmp/ssh/hostkey -P /tmp/ssh/dropbear.pid
```

Support `dropbearmulti` plus symlinks created **under `/tmp/ssh`**, not in `/home/root` (read-only):

```sh
cd /tmp/ssh || exit 1
ln -sf dropbearmulti dropbear
ln -sf dropbearmulti dropbearkey
ln -sf dropbearmulti scp
ln -sf dropbearmulti dbclient
```

Only create symlinks for applets actually included in the build. Inspect `dropbear -h` or `-V` as appropriate. `-B` allows blank-password authentication in supported Dropbear versions; do not assume empty root login succeeds without checking account configuration. Host keys are required even when using empty passwords. Enable only when explicitly selected; stop via recorded PID and verify shutdown. Don't delete pre-existing keys on stop.

**BusyBox anonymous FTP server** (tested via Netcat because `tcpsvd` is missing):

```sh
cat > /tmp/ftp-session.sh <<'EOS'
#!/bin/sh
exec busybox ftpd -w -v /tmp
EOS
chmod 755 /tmp/ftp-session.sh
busybox nc -ll -p 2121 -e /tmp/ftp-session.sh &
```

Important: FTP control connection and anonymous login worked, but `PASV` advertised `0.0.0.0` because of the Netcat socket arrangement, which broke directory listings in WinSCP. **Do not mark this workflow as fully working or use it as the preferred transfer method.** Keep it as an experimental/diagnostic action; start and stop it with proper journal entries.

**Custom standalone NAC HTTP file manager:** support uploading and starting an externally supplied ARMv7 static executable under `/tmp`, e.g. `/tmp/nac-file-server --port 8080 --root /`, but detect its actual options with `--help` or a user-defined command template. Do not assume the binary is present or runs successfully. Track PID and provide stop, port health and logs. Treat it as an optional plugin.

### D. Host-to-NAC file transfer: Windows Python sender + UART-managed receiver

This is a core feature and must work **without SCP/SFTP/FTP dependencies on the NAC**.

1. Discover NAC IPv4 address/interface and reachability, select host source IP/address. Check target path/writability and free space.
2. Use UART to create destination directory and set up a temporary, uniquely selected TCP listener via BusyBox `nc -l -p PORT` with stdout redirected to an explicitly chosen **temporary part file**, never directly to a critical final file.
3. Add temporary firewall INPUT/OUTPUT rules with the selected source IP and TCP port (unless already available). Journal the exact created rules.
4. Start the receiver in a controlled fashion; verify it listens. Windows sends **raw file bytes** over a `socket.create_connection` TCP socket and streams them in chunks with progress and cancellation. On completion call `shutdown(SHUT_WR)`/close cleanly.
5. Wait for receiver to finish and verify exact byte count and preferably SHA-256 on both sides. Detect actual NAC hash utilities (`sha256sum` or `busybox sha256sum`), fall back to size-only with an explicit weaker-integrity notice if unavailable. Never silently report success without validation.
6. Rename the verified part file atomically into destination where possible. If overwriting an existing destination, make a backup first (subject to space) and record how to undo. Preserve / set permissions only if explicitly requested.
7. Clean up receiver and temporary firewall rules in a `finally`-style recovery path. Retain incomplete part files only if requested or useful for diagnosis. Record every step and retries in journal.
8. On UART-only devices, optionally implement an extremely conservative **base64-chunk fallback** for small files (check availability, checksums, size limits and line lengths); never send unbounded binary through the serial command channel.

The prior Windows host used a PowerShell `TcpClient` and `FileStream.CopyTo`, but the new application should implement sending directly in Python; do not require users to paste PowerShell snippets. The transfer workflow should support `.tar.gz`, `.sh`, and executable files as binary; do not change their bytes, with optional explicit LF normalization only for scripts before packaging.

**Reverse:** remove files created by the app only after confirming expected inode/path/content or recorded checksum, restore backed-up overwritten files if appropriate, remove owned receiver process and firewall rules. Uploading and removing files are not automatically reversible unless a backup or intact original is available; make this distinction visible.

### E. Optional NAC-to-Windows downloads

If achievable safely with the available BusyBox `nc` applet, implement streaming a NAC file to a Windows Python listener. Arrange listener binding and access via configurable PC network/firewall permissions; negotiate using UART and verify size/checksum. Otherwise make this a separate plugin and clearly mark not implemented. Do not claim transfers succeed based on TCP connection alone.

### F. Useful local file actions

Implement read-only listing, `ls -l`, existence, permissions, free space, `cat` for bounded text, `stat` when supported, and file hash. Support mkdir/remove/rename/chmod as explicit actions; require confirmation for destructive actions. Only provide undo when enough before-state/backups exist. Rootfs paths may be read-only. Do not recursively delete the device's filesystem or treat `/` as a safe deletion target.

## Journal and reversibility (first-class requirement)

Record **every mutating action and every transfer**, not just log strings. Each journal entry must include at least:

- Unique ID; wall-clock timestamp; start/end/duration; app version.
- Device identity (fingerprint from stable non-secret properties), UART session ID, interface and IP observed.
- Action name and schema version; user-supplied parameters; exact NAC and host commands (with secrets redacted).
- Preflight checks and snapshots of relevant before-state.
- Every substep; status (`planned`, `running`, `verified`, `failed`, `cancelled`, `partially_applied`, `undone`, `undo_failed`, `manual_recovery_needed`).
- Relevant stdout/stderr combined UART capture, error messages, exit codes/timeouts, verification evidence.
- Resource ownership info (rule specs, PIDs with process identity, filenames, temporary ports, backups, host-side listening socket).
- Undo plan and whether it is safe, partial, impossible or unknown.

At startup inspect unfinished entries and offer **reconciliation** (is process still running? did `/tmp` reset? does the rule still exist? was file moved?). Never automatically replay a potentially destructive action or blindly undo unrelated changes.

Expose: `View details`, `Retry`, `Undo`, `Cleanup managed resources`, `Export journal (JSON/CSV)`, and `Copy commands`. The journal database lives on **Windows**, not the NAC. Make timestamps and ordering reliable. Capture any manually typed UART commands in a separate interactive console transcript, clearly labeled *unmanaged / no automatic undo*.

Undo examples:

| Action | Undo behavior |
|---|---|
| Add scoped iptables rule | Delete exact app-created rule after verifying it still matches |
| Remove scoped app-created rule | Re-add original rule if appropriate, preserving before-state |
| Start managed service | Stop only recorded process and verify |
| Stop managed service | Restart only when original binary/parameters are still available; otherwise partial/no undo |
| Create temporary directory | Remove only when empty and owned by this action |
| Upload new file | Offer remove after path/hash confirmation |
| Overwrite file | Restore recorded backup when available |
| Change chmod | Restore recorded original mode |
| Flush firewall | Restore complete original snapshot or mark non-reversible; never invent inverse |
| Read-only inspection | No undo needed |

## Safety and scope decisions

This is a local developer tool for a user-owned, isolated test head unit with existing root UART access. Do **not** add complicated authentication, TLS, or Wi-Fi binding requirements to the tool's core workflow. However, still provide warnings and sane defaults for unauthenticated root shells, FTP, and HTTP services. Ask confirmation before exposing them or opening all firewall traffic. Prefer scoped reversible rules, avoiding permanent firmware modification, especially given read-only UBIFS. Do not wipe or reconfigure the device without explicit per-action approval. Default to `/tmp` for files and scripts. A reboot usually clears `/tmp` and live iptables state, but re-discovery must verify rather than assume.

## UX details that matter

- A single screen should let the operator choose **Transfer file → select local file → NAC destination → Start**, while the app orchestrates UART commands, temporary firewall, port listener, TCP stream, verification and cleanup. No need to copy/paste manual commands into Windows PowerShell.
- An **Action preview** shows exact commands and planned undo actions prior to execution.
- Display progress, elapsed time, transfer rate and verification status; show readable logs during failure.
- Support COM port disconnect/reconnect and a connected-device status indicator.
- Keep commands and program outputs scrollable and copyable.
- Always distinguish what the tool **observed** from what it **assumes**.
- Avoid brittle prompt matching, unsafe process kills (`killall nc` could kill an unrelated service), unquoted paths and global firewall changes.
- Provide application diagnostics export that can be pasted into an agent/chat without revealing secrets.

## Implementation strategy and validation

1. Implement project skeleton, package metadata, sample configuration, mock UART shell, structured action registry and durable journal.
2. Implement UART connection, shell command protocol, device discovery, raw interactive console.
3. Implement firewall actions and exact undo, with tests validating commands and state changes.
4. Implement managed network receivers and the Windows→NAC binary file transfer pipeline, including checksums and cleanup. **This is the highest-value end-to-end feature.**
5. Implement dashboard, services and optional Dropbear/FTP/HTTP actions.
6. Add NAC→Windows transfer if realistically supported and testable.

Tests must include: noisy/echoed/fragmented UART output; variable prompt text; CRLF; command timeout; serial disconnect; repeated action idempotence; duplicate firewall rule handling; receiver startup failure; TCP interruption midway; checksum mismatch; cleanup after failure; same filename overwrite; journal crash recovery; missing BusyBox applets; and a simulated reboot that clears `/tmp` but might restore firmware firewall rules.

Use unit tests with **mocked transports** by default. Add an **opt-in hardware integration test mode**, never automatically run destructive tests on a real NAC. Provide precise commands to install (`pip install -e .`), launch TUI, run tests, and build a Windows package (`PyInstaller` optional). Include a short demo workflow.

## Acceptance criteria

- Runs on Windows 11 and connects to the NAC root UART shell through a selected COM port.
- Clean, keyboard-operated TUI with independent dashboard, console, actions, transfers and journal.
- Multiple Python modules with clear interfaces; new actions can be registered without editing core UI screens.
- Can discover NAC IP, list firewall, add a temporary port rule, **remove exactly that rule**, and prove the change in journal.
- Can transfer an arbitrary binary from Windows to NAC `/tmp` automatically, verify it, clean up managed temporary processes/rules, and record every step.
- Can invoke and stop supplied Dropbear or HTTP manager binaries when available.
- Journal persists across restarts and offers safe undo for supported actions, honest warnings for irreversible actions, and reconciliation after interruptions.
- No change to NAC's persistent read-only root filesystem is required.
- README describes verified behavior and limitations; do not claim tests were run unless they actually were.

Proceed to implement the project. If uncertain about NAC-specific shell or BusyBox behavior, isolate it behind an adapter/capability probe and mark it as unverified, rather than hardcoding guesses.
