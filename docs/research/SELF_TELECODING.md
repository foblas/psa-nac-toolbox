# Self-telecoding: the NAC changing its own coding zones

A future idea, written up on 2026-11-22 for a later session. Goal: a NAC
(rooted, or through the NAC service from `WEBAPP_ROADMAP.md`) that changes
its own coding/calibration zones, the ones a diagnostic tool or the bridge's
Telecoding page writes over CAN today. Other ECUs (BSI and the rest) are out
of scope here: NAC software can't put arbitrary frames on the car's bus, so
those stay with the bridge, which is on the bus and already has a Telecoding
page.

Nothing below has been written to the NAC yet. Everything comes from the
firmware extract (42.01.72.32) and the URL_PSA read test.

## What is known

### Zones map to persistence keys

Two files in `/etc/SysCfg` (also in the firmware extract):

- `CodingCstCodingFile.xml`: 93 coding datagroups (zones), all of class
  `USER`, each with an address, a size (`units`) and its functions as byte
  ranges. Example: zone `0x110` "Calibration_Fct_INTERNET", 300 bytes
  (`12Ch`); its function `URL_PSA` is bytes `0x64–0xC7` (100 bytes).
- `SysCfgMapCodingFile.xml`: maps each function to the persistence key that
  holds it, with offset, size and store. Example: `URL_PSA` →
  `ERG_OVIP_URL_PSA`, offset 0, size `64h`, `ldbid="0h"` (public),
  `User="SYS"`, seat 0.

So a zone written over CAN is split into PCL (GENIVI persistence) keys, and
the NAC's apps read those keys.

### Reading keys works (tested)

From `WEBAPP_ROADMAP.md`, Phase 0 item 5:

- `ERG_OVIP_URL_PSA` is owned by `ovip-core-ssw-diag-calibration`, storage
  type `secure` (custom ID `0x0100b281`). The resource tables are SQLite
  files (`LocalDB`), for example
  `/Data/mnt-wt/shared/public/resource-table-cfg.itz`. `secure` keys go
  through `/usr/lib/pcl-plugin-secured.so` to the daemon
  `ssw_pers_pccl_secured_svc` (message queues `/ssw_pccl_secured_*`).
- A small reader linked against the NAC's `libc-2.18.so` and
  `libpersistence_client_library.so.7` read it with
  `pclInitLibrary("ovip-sys-brw-webbrowser", 0)` and
  `pclKeyReadData(0, "ERG_OVIP_URL_PSA", 0, 0, buf, …)`. The value followed
  the bridge's writes at once, without a restart.
- Conditions: `DBUS_SYSTEM_BUS_ADDRESS=unix:path=/run/dbus/system_bus_socket`
  must be set (else -36), and the application name must have a resource
  table (our own name gives -6; the browser's name works).
- The reader's source and build command are in the appendix below. A proper
  program for URL_PSA alone now exists: `nac/apps/appserver/src/urlpsa/` (`nac-urlpsa`), which
  needs nothing from the firmware to build (no libc, a stub library with the
  same soname); its approach suits other keys too.

### The diagnostic side on the NAC

- D-Bus services: `com.contiautomotive.diagnostic.router`,
  `com.contiautomotive.diagnostic.service.calibration` (object
  `/com/contiautomotive/DiagService`, interface
  `com.contiautomotive.diagnostic.service`, one method
  `DiagsvcFunction(v InBuf) -> v OutBuf`), `...service.plfcoding`,
  `com.contiautomotive.ssw.diag`, and `org.ovip.diag.service.*` (audio,
  bluetooth, telecoding, wifi, navigation, ...). Their buffer formats are
  unknown.
- Diagnostic requests from the car reach the NAC through the VUC on channel
  `0x10` `vuc_dia` (`docs/research/VUC_SIM.md`). On the bench, `diagMgrProcess`
  holds `/dev/vuc_dia` open (checked 2026-11-22), so it is the parser to look
  at.

## Three ways to write

1. **Write the keys directly** with `pclKeyWriteData`, the mirror of the
   working read.
   - The two XML files give the full zone-to-key table.
   - It skips everything the diagnostic stack does: session and security
     access, zone checksums or consistency rules, and telling apps that coding
     changed. Many apps probably read coding only at start, so a restart may
     be needed.
   - The calibration service may keep its own copy of each zone image, which
     would then disagree. `secure` keys may refuse writes from a name that
     isn't the owner.
2. **Send UDS requests through `vuc_dia`** (the user's preferred direction,
   2026-11-22). Inject the same diagnostic requests the car would send, with
   `vuc_sim`, so the NAC's own diagnostic stack does the work: sessions,
   security access, checks, side effects, exactly as with a real tester.
   - The rule in `VUC_SIM.md` and `IDEAS.md` ("leave `vuc_dia` alone") says
     *until the format is known*. Learning the format is the first step below;
     after that the rule can be relaxed for `vuc_dia` with known messages
     only.
   - `vuc_sim` is receive-only: nothing reaches the VUC or the car's buses.
     But the NAC's replies to injected requests go out towards the VUC like
     real ones; find out what the VUC does with a reply nobody asked for.
   - Write access needs security access (seed/key). The bridge's Telecoding
     already computes keys for the NAC, so the algorithm is available.
3. **Call the diagnostic services over D-Bus** (`DiagsvcFunction(v)` and
   the router). This would also keep the stack's logic, but the buffer format
   has to be reverse engineered from the binaries. Route 2 may reveal it, if
   the router passes `vuc_dia` messages on to these services over D-Bus.

## Steps for the session that picks this up

Read-only first; every write to coding needs the user's explicit OK on the
bench, with a backup of the affected keys.

1. **Capture real telecoding.** The user offered to change things through a
   diagnostic interface (the bridge's Telecoding page or a tester) while we
   listen. Listen with:
   - `vuc_spy` (channel `0x26`, copies all link traffic without taking it
     from anyone; frame layout in `VUC_SIM.md`), filtered to channel `0x10`,
     both directions: the requests from the VUC and the NAC's replies. Use
     `nac-vucspy -t 0 -k` or the VUC tab (F11); check nobody else has
     `vuc_spy` open.
   - `dbus-monitor --system` (or `nac-dbusmon`) at the same time, to see
     whether the router hands requests to the diagnostic services over D-Bus,
     and in what form.
   - A PCL read of the affected keys before and after, to tie each zone write
     to the keys it changes.
   Capture at least: a zone read (`22`), a session change (`10`), security
   access (`27`), a zone write (`2E`) and any reset/commit that follows.
2. **Look at `diagMgrProcess`**, which reads `vuc_dia` on the bench: its
   parser in the firmware extract.
3. **Build the zone table** from the two XML files: zone, function, byte
   range, key, store, owner. Then read every key with the PCL reader, rebuild
   each zone image, and compare it with what the bridge reads for the same
   zone over UDS. If they match byte for byte, the mapping is proven.
4. **First write test (bench, with the user's OK).** Pick one harmless value
   (URL_PSA is a good one: the bridge can always restore it). Try route 2 by
   replaying a captured write through `vuc_sim`, and compare with route 1
   (`pclKeyWriteData` on a backed-up key). Check: does the value stick after
   a restart, does the bridge's UDS read show it, does anything undo it.
5. **Only then** decide the route and design an API for the NAC service
   (which zones, value checks, backups, an undo).

## Cautions

- Coding switches features on and off; a wrong value can disable a function
  or confuse other apps. Back up every key before writing, one change at a
  time, bench only.
- Keep `vuc_sys`, `vuc_pers` and `vuc_lcevent` off limits; this work only
  concerns `vuc_dia`, and only with messages seen in a capture.
- Don't read `vuc_dia` itself to capture (that takes messages from its
  reader); use `vuc_spy`.

## Appendix: the PCL reader

Built on the build VM against libraries copied from the firmware extract into
`lib/`: `lib/libc-2.18.so` as `libc.so.6`,
`usr/lib/libpersistence_client_library.so.7.3.10` as
`libpersistence_client_library.so.7`, and `usr/lib/libdlt.so.2.11.0` as
`libdlt.so.2`. The VM's own start files need a newer glibc than the NAC's
2.18, so the program brings its own `_start` and links only against the NAC's
libraries (the result needs only `GLIBC_2.4` symbols):

```sh
arm-linux-gnueabihf-gcc -std=gnu11 -U_FORTIFY_SOURCE -O1 -fno-stack-protector \
  -nostartfiles -nostdlib -o pclread pclread.c -Llib \
  -l:libc.so.6 -l:libpersistence_client_library.so.7 -l:libdlt.so.2 -lgcc \
  -Wl,--dynamic-linker=/lib/ld-linux-armhf.so.3 \
  -Wl,--allow-shlib-undefined -Wl,--hash-style=sysv
```

Run on the NAC (from `/tmp`, removed afterwards):

```sh
export DBUS_SYSTEM_BUS_ADDRESS=unix:path=/run/dbus/system_bus_socket
./pclread ovip-sys-brw-webbrowser 0 ERG_OVIP_URL_PSA
# library log on the console:
PCLREAD_DLT=1 DLT_LOCAL_PRINT_MODE=FORCE_ON DLT_INITIAL_LOG_LEVEL=::4 ./pclread ...
```

```c
/* Read one key through the NAC's persistence client library (read-only).
 *
 *   pclread APPNAME LDBID KEY [USER SEAT]
 *   e.g. pclread ovip-sys-brw-webbrowser 0 ERG_OVIP_URL_PSA
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int pclInitLibrary(const char *appname, int shutdownMode);
int dlt_register_app(const char *appid, const char *description);
int pclDeinitLibrary(void);
int pclKeyGetSize(unsigned int ldbid, const char *resource_id, unsigned int user_no, unsigned int seat_no);
int pclKeyReadData(unsigned int ldbid, const char *resource_id, unsigned int user_no, unsigned int seat_no,
                   unsigned char *buffer, int buffer_size);

__asm__(".text\n.global _start\n.type _start,%function\n_start:\n"
        "  mov fp, #0\n  mov lr, #0\n  ldr r0, [sp]\n  add r1, sp, #4\n"
        "  bic sp, sp, #7\n  bl cmain\n  bl exit\n");

int cmain(int argc, char **argv)
{
    if (argc < 4) {
        fprintf(stderr, "usage: pclread APPNAME LDBID KEY [USER SEAT]\n");
        return 2;
    }
    unsigned ldbid = (unsigned)strtoul(argv[2], NULL, 0);
    unsigned user = argc > 4 ? (unsigned)strtoul(argv[4], NULL, 0) : 0;
    unsigned seat = argc > 5 ? (unsigned)strtoul(argv[5], NULL, 0) : 0;
    if (getenv("PCLREAD_DLT")) { printf("dlt = %d\n", dlt_register_app("PCLR", "pclread")); }
    int r = pclInitLibrary(argv[1], 0 /* PCL_SHUTDOWN_TYPE_NONE */);
    printf("init(%s) = %d\n", argv[1], r);
    int size = pclKeyGetSize(ldbid, argv[3], user, seat);
    printf("size(%u, %s) = %d\n", ldbid, argv[3], size);
    unsigned char buf[4096];
    memset(buf, 0, sizeof buf);
    int n = pclKeyReadData(ldbid, argv[3], user, seat, buf, sizeof buf - 1);
    printf("read = %d\n", n);
    if (n > 0) {
        printf("text: ");
        for (int i = 0; i < n && buf[i]; i++) {
            putchar(buf[i] >= 32 && buf[i] < 127 ? buf[i] : '.');
        }
        printf("\nhex:");
        for (int i = 0; i < n && i < 128; i++) {
            printf(" %02x", buf[i]);
        }
        printf("\n");
    }
    printf("deinit = %d\n", pclDeinitLibrary());
    return n > 0 ? 0 : 1;
}
```
