# Task: a passive CAN tap inside SensorFramework (LD_PRELOAD)

> **Update 2026-11-16: probably not needed.** `/dev/vuc_spy` gives a
> complete, non-stealing copy of the CAN messages (verified on the bench:
> `0x0E6` at its full 100 ms rate, SensorFramework untouched). See "Update
> 2026-11-16" in [CAN.md](CAN.md). Keep this task as the fallback. Also
> since then: the cross-compiler exists (build VM, `nac_src/BUILD.md`).

Brief for an agent picking this up. Read [CAN.md](CAN.md) first for the
background research. Everything below was found on firmware
`NAC_SOC_SYS_42.01.72.32_NAC` (build `#1-200318`), extracted in
`42.01.72.32_NAC-r0_extracted/`.

## Goal

Get a live, complete copy of the CAN messages the head unit receives, so a
custom service on the NAC can stream them to the PC (and later log them),
**without taking any messages away from the head unit** and **without ever
sending anything to the vehicle**.

## Why a tap and not a direct reader

- The CAN data reaches Linux from the vehicle microcontroller ("VUC") through
  the kernel `vuc` driver as `/dev/vuc_can` (char major 246). Linux itself has
  no CAN interface.
- `/usr/bin/SensorFramework` reads it through its plugin
  `/usr/lib/libCanPlugIn.so`.
- A test on the bench (2026-11-15) read `/dev/vuc_can` from a second process
  while SensorFramework was running. Frames of ID 0x0E6 arrive every 100 ms,
  but the second reader got only one every 0.5–3 s, plus some empty reads.
  So the device most likely has **one shared queue**: each message goes to
  whichever reader asks first. A second reader would make SensorFramework
  miss frames (speed and other vehicle data the head unit uses).
  - Not yet proven from the driver code. Optional first step: confirm it in
    the `vuc` driver's read handler in `boot/zImage` of the extract (see
    "Optional: confirm in the driver").
- `/dev/vuc_canspy` is **not** what we want: it feeds the head unit's own
  diagnostic CAN recorder in `sem_dm_server` (writes `CANspy.asc` files),
  with a fixed set of IDs and limited length.

So the copy has to be taken inside SensorFramework, at the point where it
reads `/dev/vuc_can`.

## How libCanPlugIn.so reads the device (from Ghidra)

- It waits until `/sys/bus/vuc/drivers/vuc_rtp/sync_state` reads `1`
  (the link to the VUC is up).
- It opens `/dev/vuc_can` **twice**:
  - `open("/dev/vuc_can", O_RDONLY)` for receiving: the receive thread
    (`CCanPlugIn::mRunRecThread` → `mCheckRTPData`) loops on
    `read(fd, buf, 255)`. One `read()` returns one message (≤ 255 bytes).
    No `ioctl`s are used. The thread runs at real-time priority.
  - `open("/dev/vuc_can", O_WRONLY)` for sending: `sendReady` writes the
    6-byte message `42 00 00 00 00 01`, plus "catalogue type" and
    "sensor shutdown" messages.
- Messages are queued in a ring buffer and decoded by `CCanPlugIn::getData`.

### Message layout (one `read()`)

| Byte 1 (type) | Meaning | Layout |
|---|---|---|
| 3, 4 | CAN frame with timestamp | bytes 2–5 VUC timestamp, big-endian, ms (matches the NAC's uptime); 6–7 CAN ID, big-endian; 8 length; 9.. data |
| other low types (seen: 1) | CAN frame without timestamp | bytes 2–3 CAN ID; 4 length; 5.. data |
| 6 | temperatures | byte 2, 3: main board / display board in °C |
| 7, 8, 9, 0x0b, 0x0c | other status values (voltage, "scrambled mode", ...) | from byte 2 |
| 0x0a | clock sync from the VUC | |
| 0x0e | CAN catalogue type (AE2004 / AE2010) | byte 2 |
| > 0x80 | "notification frame missing" | |

Byte 0 was always `0x02` on the bench (probably a channel or header byte).

Examples from the bench:

```
02 03 00 fa 65 93 00 e6 08 00 ff ff ff ff 00 00 00   type 3, t=0x00fa6593 ms, ID 0x0E6, 8 bytes
02 01 01 20 08 fc 00 00 00 00 00 00 00                type 1, ID 0x120, 8 bytes
02 06 00 31 31                                        type 6, temperatures 49 °C / 49 °C
```

SensorFramework only uses 119 known CAN IDs (`g_CanFrameInfo_Table`) and drops
the rest, so the VUC probably only forwards a subset of the bus. The tap
gets everything the device delivers, before that filtering.

## What to build

### 1. `libcantap.so` (ARMv7 hard-float, glibc 2.18)

A small `LD_PRELOAD` library loaded into SensorFramework only:

- Wrap `open` / `open64` / `openat` (and `close`): remember the fds that were
  opened on `/dev/vuc_can` with `O_RDONLY`. Forget them on `close`.
- Wrap `read`: call the real `read`. If the fd is a remembered one and the
  result is > 0, **copy** the bytes out. Always return exactly what the real
  call returned, unchanged.
- Do **not** wrap or touch `write`, `ioctl` or anything on the `O_WRONLY` fd.
  The tap must never send anything to the VUC.
- The copy must never block or slow the real-time receive thread:
  - send each message as one datagram on a `SOCK_DGRAM` Unix socket to a
    fixed path (e.g. `/tmp/cantap.sock`), with `MSG_DONTWAIT`;
  - if nobody listens, or the socket buffer is full, drop the copy silently;
  - no locks held across system calls, no allocation per message, no logging
    in the read path;
  - prefix each datagram with a small header: a magic or version byte and a
    host monotonic timestamp. The VUC timestamp is only in some message
    types.
- Kill switch: if `/Data/mnt-wt/custom/cantap.disabled` exists when the
  library loads, it does nothing (passes everything through). Also make it a
  no-op in any process other than SensorFramework (check
  `/proc/self/comm`), in case it gets loaded elsewhere by mistake.
- Build with `-O2 -fPIC -shared`, link only libc and libdl (`dlsym(RTLD_NEXT, ...)`).

### 2. The relay service (custom start-up script)

- `nac_files/Data/mnt-wt/custom/start.d/60-cantap.sh`, in the repo layout
  used by permanent SSH (see `nac-uart-manager/src/nac_manager/nac_files/`
  and `permanent_ssh.py`). Keep LF line endings: `.gitattributes` already
  forces them for `nac_files/**`.
- It starts a small relay that binds `/tmp/cantap.sock` and serves the
  messages on a TCP port (e.g. 2223) to one client at a time, length-prefixed.
  Opening the port in the firewall works like `50-ssh.sh` does: `iptables -C`
  || `iptables -I` for INPUT and OUTPUT. Make the port configurable like
  `ssh.conf`.
- BusyBox has no `socat`, so the relay is probably a second tiny C program
  (or part of the same build).
- It must start before SensorFramework sends data, or tolerate that it
  doesn't. Messages sent while nobody listens are simply dropped.

### 3. Loading the library into SensorFramework

- Find SensorFramework's systemd unit (`grep -l SensorFramework
  /lib/systemd/system/*.service`). Add a drop-in
  `/etc/systemd/system/<unit>.d/cantap.conf` with
  `Environment=LD_PRELOAD=/Data/mnt-wt/custom/lib/libcantap.so`.
- The drop-in lives on the read-only root filesystem. Install it the way the
  boot hook is installed in `permanent_ssh.py`:
  - stage the file on `/Data/mnt-wt` and check its SHA-256 there;
  - remount `/` read-write only for one short `cp`/`mv`;
  - remount read-only again;
  - run `systemctl daemon-reload`.

  The root filesystem change itself was tested safe: the firmware's boot
  accepts a modified root (see CAN.md and the permanent SSH work).
- Do **not** use `/etc/ld.so.preload`: that would load the library into every
  process on the system.
- Restart SensorFramework only on the bench, and only after the library is in
  place: `systemctl restart <unit>`. It has a watchdog and an `OnFailure=`
  recovery: check its unit first, so you know what happens if it fails to
  start.

### 4. PC side (nac-uart-manager)

- A client that connects to the TCP port, decodes the messages with the
  layout above, and prints `candump`-style lines (`ID#DATA` with timestamps).
- Later: a CAN tab in the TUI, recording to a file, tasks to install and
  remove the tap, like Enable/Remove permanent SSH.

## Constraints

- **Read-only towards the vehicle.** No writes to `/dev/vuc_can`,
  `/dev/vuc_canspy`, `/dev/vuc_sim` or any other `/dev/vuc_*`, not even for
  testing.
- **Never change what SensorFramework receives.** The wrapper returns the real
  `read()` result untouched, and never blocks the reading thread.
- Bench only until it is proven. The NAC is powered on the bench, not in a
  car. On the bench the VUC still sends a few frames (IDs 0x0E6, 0x0F6, 0x120
  and status messages), enough to test with.
- Ask the user before:
  - each change to the root filesystem;
  - each restart of SensorFramework;
  - installing it so it persists across reboots.
- Commit to `main` directly (no branches). Never push unless asked. Commit
  messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Practical notes

- Access: SSH to `root@192.168.100.29` port 2222 (Dropbear, blank password,
  permanent: starts at boot). Use the Windows OpenSSH client
  (`C:\Windows\System32\OpenSSH\ssh.exe`). The UART console is on COM21 at
  115200 baud, but the user's TUI may hold it.
- Commands over the UART must stay under ~1000 bytes (BusyBox line editor
  limit). The manager's `CommandRunner` refuses longer ones.
- Writable storage: `/Data/mnt-wt` (persistent, ~100 MB free) and `/tmp`
  (RAM).
- Cross-compiler: **unknown**, so ask the user. They built the bundled
  `dropbearmulti`, so a toolchain probably exists. The target is ARMv7
  (i.MX6, 4 cores), hard-float (`ld-linux-armhf.so.3`), glibc 2.18,
  kernel 3.10.53.
- Ghidra: `C:\Utils\ghidra` (12.1.4), headless with
  `JAVA_HOME=C:\Program Files\Java\jdk-21.0.12.1`. A small `DumpDecomp.java`
  post-script that decompiles every function to a `.c` file worked for
  `libCanPlugIn.so`. The REA MCP server's Ghidra on Windows doesn't accept
  ARM ELF files.

## Verification

1. **On the bench, with the tap loaded:**
   - `0x0E6` frames arrive at the relay at their real rate (~10/s, 100 ms
     apart by VUC timestamp), not sporadically as in the direct-read test;
   - SensorFramework keeps running (same PID, no restarts in `journalctl` or
     `dmesg`);
   - CPU use of SensorFramework is unchanged in the manager's Monitor tab.
2. **With no listener on the socket:** no change in SensorFramework's
   behaviour.
3. **Kill switch:** with `cantap.disabled` present and SensorFramework
   restarted, nothing is copied.
4. **Removal:** delete the drop-in (root fs), `daemon-reload`, restart
   SensorFramework, and check it no longer maps `libcantap.so`
   (`grep cantap /proc/$(pidof SensorFramework)/maps`).

## Optional: confirm the shared queue in the driver

The kernel is in `42.01.72.32_NAC-r0_extracted/boot/zImage`:
`3.10.53.f9344a384ef85deaea147e31ea06401dc35a26e3-rt56`, built in, not a
module. Decompress it to a raw image, load it in Ghidra as ARM little-endian
at the kernel's link address (usually `0xc0008000`), find the `vuc` driver
through its strings (`vuc_can`, `/sys/bus/vuc`), and check whether its
`read` takes messages from a per-device or a per-open queue. It doesn't
change the plan: the tap is needed either way, unless the queue is per-open.
