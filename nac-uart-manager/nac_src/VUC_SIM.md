# /dev/vuc_sim: injecting VUC messages on the NAC

The NAC's apps get vehicle input (keys, CAN data, audio events) from the VUC,
a separate microcontroller, through the `ntw.ko` driver and its
`/dev/vuc_<name>` devices. `/dev/vuc_sim` lets a program on the NAC inject a
message **as if it had come from the VUC**: the apps can't tell it from a real
one. nac-topswipe uses it to turn the volume knob (see
`topswipe/topswipe.c`, `knob_step()`).

What's here comes from the decompiled driver (`ntw.ko`: `vuc_rtp_write_sim`,
`rtp_dispatch`, `rtp_spy_dispatch`) and from tests on the bench NAC
(firmware 42.01.72.32). Each fact is marked **verified** (tried on the NAC)
or **from the code** (read in the driver, not tried yet).

## The device

| | |
|---|---|
| Node | `/dev/vuc_sim`, char 244:0, `crw-------` root only |
| Driver | `ntw.ko` (`/lib/modules/.../kernel/oip/ntw.ko`), class `/sys/class/vuc_sim` |
| Direction | **into the NAC only.** Nothing is sent to the VUC or to the car. |
| Open | `O_WRONLY`. Reading isn't supported; poll only reports "writable". |

Don't confuse it with the other two directions:

- **Writing** to `/dev/vuc_<name>` sends a message **to the VUC**: the
  opposite direction.
- **Reading** `/dev/vuc_<name>` takes messages off that channel's queue.
  The app that normally reads it (e.g. AudioSystemAdapter on `vuc_key2`) then
  misses them. Only read a channel nobody else has open (see
  [Capturing real messages](#capturing-real-messages)).

## Message format

One `write()` is one message:

```
byte 0     channel (0x00..0x3f; the driver keeps the low 6 bits)
byte 1..   payload, in the format of that channel's app
```

- **Length:** 2..1019 bytes (from the code). Shorter or longer writes fail with
  `ENOMEM` (-12).
- **What the app receives:** exactly the bytes written, the channel byte
  included (from the code; verified for keys: what `vuc_key3` delivers is
  what was written to `vuc_sim`).
- **Unknown channel:** the write succeeds, but the message is dropped (the
  driver counts it as lost).
- **Full queue:** if the channel's app isn't reading, the queue fills up and
  writes fail with `EFAULT` (-14). A failed copy from user space also
  gives `EFAULT`.
- **Logging:** the driver has debug output for every write, but on this unit it
  doesn't reach `dmesg` (verified: nothing logged).
- Injected messages are **not** copied to `vuc_spy`, and they skip the
  receive timestamp ring (from the code).

The driver's own header (4 bytes before the channel byte) is filled by the
driver; don't write it.

## Channels

The driver lists them under `/sys/bus/vuc/devices/<name>:<channel, hex>`:

```sh
ls /sys/bus/vuc/devices/
```

| Channel | Device | Read by (bench NAC) | Notes |
|---|---|---|---|
| 0x01 | vuc_sys | | system / power: don't inject blindly |
| 0x02 | vuc_can | SensorFramework (libCanPlugIn.so) | vehicle CAN data, see the CAN research notes |
| 0x04 | vuc_amp | | |
| **0x05** | **vuc_key** | **UIFwkMasterProc** (system HMI) | **keys; also copied to 0x31 and 0x33, see below** |
| 0x06 | vuc_pers | | persistence: don't inject blindly |
| 0x07 | vuc_tra | | |
| 0x09 | vuc_swl | | |
| 0x0b | vuc_engsnd | | |
| 0x0f | vuc_lvds | | |
| 0x10 | vuc_dia | | diagnostics: don't inject blindly |
| 0x11 | vuc_pro | | |
| 0x12 | vuc_sel | | |
| 0x13 | vuc_usbvbus | | |
| 0x15 | vuc_ecnr | | |
| 0x16 | vuc_lcevent | | lifecycle events: don't inject blindly |
| 0x21 | vuc_aud | AudioSystemAdapter | |
| 0x22 | vuc_rad | | |
| 0x23 | vuc_blu | | |
| 0x25 | vuc_dab | | |
| 0x26 | vuc_spy | (nobody seen) | copy of all VUC traffic, see below |
| 0x27 | vuc_canspy | | |
| 0x30 | vuc_dabserv | | |
| 0x31 | vuc_key2 | AudioSystemAdapter | copy of channel 5 |
| 0x32 | vuc_test | | the driver timestamps some of these messages |
| 0x33 | vuc_key3 | (nobody) | copy of channel 5 |
| 0xff | vuc_err | | can't be reached from vuc_sim (above 0x3f) |

To see who reads a channel now:

```sh
for p in /proc/[0-9]*; do
  k=$(ls -l $p/fd 2>/dev/null | grep -o "/dev/vuc_[a-z0-9_]*" | sort -u | tr '\n' ' ')
  [ -n "$k" ] && echo "$(cat $p/comm): $k"
done
```

### Channel 5 fan-out (keys)

A message on channel 5, injected or real, goes to `vuc_key` and also to
`vuc_key2` (0x31) and `vuc_key3` (0x33), **if** those are open (from the code;
verified for key2 and key3). So one key frame reaches the system HMI and
AudioSystemAdapter, just like a real key press.

## Known messages

### Keys (channel 5): `05 01 <key> <state>`

Verified: captured from the real volume knob on `vuc_key3`, then replayed
through `vuc_sim`.

| Key | Meaning |
|---|---|
| `0c` | volume up (knob, one notch) |
| `0d` | volume down (knob, one notch) |

One knob notch is four frames, in this order:

```
05 01 0c 00
05 01 0c 10
05 01 0c 05
05 01 0c 09
```

The real knob sends them about 20-40 ms apart; nac-topswipe sends them 10 ms
apart, which works. What each state means isn't known yet. The rest of the
sequence was replayed as captured.

The effect is the same as the real knob: AudioSystemAdapter changes the volume
and sends `IAudioConfig.sgnSetPrimaryVolumeChange`, and the head unit shows its
own volume pop-up with the right level (verified).

**Steering-wheel volume buttons give the same frames** (verified
2026-11-16): the steering-wheel radio controls come over CAN as `0x21F`
(AEE2004: byte 0 buttons: bit 2 volume−, bit 3 volume+, bit 6/7 seek, bit 1
mode, bit 0 list; byte 1 scroll position; byte 2: source, list±, command
valid). The VUC doesn't pass `0x21F` on to `vuc_can`; it turns the buttons
into key messages. A volume+ press (`0x21F` = `08 7D 00`, sent by the
VAN/CAN bridge) arrived on channel 5 as `01 0c 00`, `01 0c 10`, `01 0c 05`,
`01 0c 09`: the same as one knob notch up.

All six bridge buttons, mapped with the bridge's virtual presses
(`POST multimediaControl` on its app API), each give `01 <key> 00/10/05/09`:

| Button | `0x21F` bits | `vuc_key` key |
|---|---|---|
| volume+ | byte 0 `0x08` | `0C` |
| volume− | byte 0 `0x04` | `0D` |
| next (seek up) | byte 0 `0x80` | `0A` |
| previous (seek down) | byte 0 `0x40` | `0B` |
| mute | byte 0 `0x0C` (both volume bits) | `1B` |
| source | byte 2 `0x40` | `11` |

The VUC tab's Bridge ↔ NAC view follows each `0x21F` press into its key
(`canmon.steering_key`), with the latency.

### The key codes: the HMI's `EHnetFlux` enum

The `<key>` byte is the HMI's key ID. libHmiCommon
(`/usr/lib/ovip/AppFwk/Domains/libHmiCommon.so.1.0.0`) has it as the Qt enum
`MyEnum::EHnetFlux` (the names and values are in its meta-object data, at
file offset 0x55638 in 42.01.72.32). It agrees with every code captured
above (seek up `0A`, volume+ `0C`, source `11`, mute `1B`). Names:
`INFO_FMUX_*` = the dashboard key panel ("FMUX", newer cars),
`INFO_HDC_*` = steering wheel / radio controls (`HDC`), `COMODO` = stalk,
`MOLETTE` = thumbwheel.

**FMUX panel keys, injected through `vuc_sim` (verified 2026-11-16 on the
bench, `05 01 <key> 00/10/05/09`, all with no FMUX panel present):**

| Key | Enum name | What it did |
|---|---|---|
| `00` | INFO_FMUX_CLIMATE | climate (A/C) screen |
| `01` | INFO_FMUX_NAV | navigation map |
| `02` | INFO_FMUX_DRIVE | Vehicle: driving functions |
| `03` | INFO_FMUX_MEDIA | media (the radio, the current source) |
| `04` | INFO_FMUX_WEB | Connectivity (CarPlay / Connected Apps / Android Auto) |
| `05` | INFO_FMUX_CONFIG | settings (profiles) |
| `06` | INFO_FMUX_PHONE | phone |
| `08` | INFO_FMUX_Mode | nothing seen |
| `20` | INFO_FMUX_MULTIDRIVE | the home menu (no Multidrive on this car) |
| `21` | INFO_FMUX_HYBRID | hybrid energy flow (Flow / Statistics / Charge) |
| `22` | INFO_FMUX_CLIMATE_OPTIONS | climate options |
| `23` | INFO_FMUX_DARK | screen off (black). A second Dark press didn't wake it; MENU did |
| `24` | INFO_FMUX_MENU | the home menu |

Not tried: `07` MICRO, `09` SOURCE, `1F` EJECT, `65`/`66` FMUX_VOLUME_UP/DWN,
`1C` FMUX_Mode_Source, `1D` PUSH_STANDBYMODE.

The rest of the enum (from the code; not tried):

| Key | Name | Key | Name |
|---|---|---|---|
| `0A` | HDC_SEEK_UP (verified) | `17` | HDC_Push_Mode |
| `0B` | HDC_SEEK_DWN (verified) | `18` | HDC_COMODO_DROIT (right stalk) |
| `0C` | HDC_VOLUME_UP (verified) | `19` | HDC_City_Park_Push |
| `0D` | HDC_VOLUME_DWN (verified) | `1A` | HDC_MEM_Push |
| `0E` | HDC_SOURCE_TEL | `1B` | HDC_MUTE (verified) |
| `0F` | HDC_LISTE | `1E` | HDC_RECO_VOC (voice) |
| `10` | HDC_OK_AUDIO (thumbwheel push) | `25`/`26` | HDC_LISTE_MOINS / PLUS |
| `11` | HDC_SOURCE (verified) | `27` | HDC_LISTE_TEL |
| `12` | HDC_OK_MENU | `28` | HDC_LISTE_VALIDATION |
| `13` | HDC_Escape | `29` | HDC_SOURCE_MUTE |
| `14` | HDC_Mode | `2A`/`2B` | PUSH_MASSAGING_DRIVER / PASSENGER |
| `15` | HDC_COMODO_GAUCHE (left stalk) | `16` | HDC_TEL |

Which CAN frame the VUC turns into the FMUX keys isn't known: the VUC's
firmware isn't in the NAC image. On AEE2010 cars `0x122` is the usual
candidate (the VAN/CAN bridge's AEE2010 side sends it as all zeros); this
bench NAC runs on AEE2004 frames. For simulating the keys it doesn't matter:
`vuc_sim` reaches the HMI the same way the real panel does. The manager's
VUC tab (F11) → Keys has a button for each panel and steering-wheel key
(`nac_manager.vuckeys`). AudioSystemAdapter's log strings mention
`KeyEvent received: KeyId:%d PressType:%d` and
`KeyboardReady received: Version:%d`, so there is at least one more message
type on this channel.

## Examples

### Shell (BusyBox `printf`, octal escapes)

One knob notch up. Each `printf` is one write, so one message:

```sh
for s in 000 020 005 011; do              # states 00 10 05 09, in octal
  printf "\005\001\014\\$s" > /dev/vuc_sim  # 05 01 0c <state>
  usleep 20000
done
```

Down: use `\015` (0x0d) instead of `\014`. BusyBox `printf` writes `\000`
correctly. To check the bytes without injecting them, pipe to `hexdump -C`
instead of writing to the device.

To check the result, read the main volume from the AudioManager. In the
`SINK_MAIN_INTERN` entry, the first `int16` after the `{ availability }` pair
is the volume and the next one is the mute state (GENIVI: 1 muted,
2 unmuted):

```sh
dbus-send --system --print-reply --dest=com.contiautomotive.Multimedia.AudioManager \
  /com/contiautomotive/Multimedia/AudioManager \
  org.genivi.audiomanager.CommandInterface.GetListMainSinks | grep -A 6 SINK_MAIN_INTERN
```

Someone using the unit at the same time (knob, swipes) changes the volume as
well, so a reading taken then doesn't prove anything. From the PC, the same command goes through SSH:

```sh
ssh -p 2222 root@192.168.100.29 'for s in 000 020 005 011; do printf "\005\001\015\\$s" > /dev/vuc_sim; usleep 20000; done'
```

### C (as in nac-topswipe)

```c
#include <fcntl.h>
#include <unistd.h>

/* Turn the volume knob: up > 0, down < 0. Returns 0 on success. */
static int knob(int notches)
{
    static const unsigned char states[] = {0x00, 0x10, 0x05, 0x09};
    unsigned char frame[4] = {0x05, 0x01, notches > 0 ? 0x0c : 0x0d, 0};
    int fd = open("/dev/vuc_sim", O_WRONLY), n, i;

    if (fd < 0)
        return -1;
    for (n = 0; n < (notches < 0 ? -notches : notches); n++)
        for (i = 0; i < 4; i++) {
            frame[3] = states[i];
            if (write(fd, frame, sizeof frame) != sizeof frame) {
                close(fd);
                return -1;
            }
            usleep(10000);
        }
    close(fd);
    return 0;
}
```

Build it like the other programs (static, see `BUILD.md`). It must run as
root.

## Capturing real messages

To inject a new kind of message, first capture the real one.

- **Keys:** read `/dev/vuc_key3`. Nobody else has it open, so reading it
  takes nothing away from the HMI or AudioSystemAdapter (verified). One
  `read()` returns one message:

  ```sh
  exec 3</dev/vuc_key3
  while true; do dd bs=1024 count=1 <&3 2>/dev/null | hexdump -C; done
  ```

  Then press the key. Stop the loop afterwards: while `vuc_key3` is open, every
  key message is also queued there.

- **Any channel: `vuc_spy` (0x26), verified.** The driver copies every
  frame it receives from the VUC and every frame it sends to it into this
  channel, while someone has it open. Reading it takes nothing away from the
  other readers. Tested with `nac-vucspy` (`vucspy/`): `vuc_can` frames at
  their full rate (`0x0E6` every 100 ms), the VUC's text log on channel 07,
  and the NAC's acks going the other way. Each copy is an 8-byte header
  followed by the raw link frame, cut at 150 bytes:

  ```
  byte 0     1 = from the VUC, 0 = to the VUC
  byte 1     1 = main link (rtp), 0 = the other link (stl)
  byte 2..3  (not set)
  byte 4..7  time, ms, little-endian
  byte 8..   the frame as on the wire (with the link's own framing)
  ```

  The link frame (verified): `aa aa`, a sequence byte (the NAC's acks echo
  it with 0x20 set), the payload length (0 for an ack), the payload (channel
  byte + that channel's message, exactly as its device delivers it), one
  checksum byte. Example, a CAN frame from the VUC:

  ```
  01 01 00 00 48 3b 2a 00  aa aa 05 11  02 03 00 2a 3f 55 00 e6 08 00 ff ff ff ff 00 00 00  19
  ```

  When the queue is full the oldest copy is dropped. Messages injected through
  `vuc_sim` don't show up here (from the code). This is the way to watch
  other channels' traffic, CAN included. Check first that nothing else has
  `vuc_spy` open.

- **Don't read a channel an app is using** (`vuc_key`, `vuc_key2`, `vuc_can`,
  ...) to capture: that app then misses those messages.

- The app that reads a channel can be decompiled to learn its format (for
  keys, AudioSystemAdapter's `CKeyDeviceReader` / `CInputManager`).

## Safety

- `vuc_sim` is receive-only: nothing reaches the VUC or the car's buses.
  But the NAC's apps act on what's injected exactly as on real VUC
  messages.
- New messages: try them on the bench first, one at a time.
- Leave `vuc_sys`, `vuc_pers`, `vuc_dia` and `vuc_lcevent` alone until
  their formats are known: they carry power, persistence, diagnostic and
  lifecycle messages, and a wrong one could, for example, start a shutdown
  or change stored settings.
- A malformed message can crash the app that parses it. The app is restarted
  or the unit reboots, but test on the bench.
