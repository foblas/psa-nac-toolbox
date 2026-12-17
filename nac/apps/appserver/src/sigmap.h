/* SensorFramework's signal numbers on each firmware.
 *
 * Our code names the display signals by their numbers on firmware 42.01.72.32
 * (cluster.c, speedlimit.h). Some other firmwares have more signals, which
 * moves the ones after them up. The table in sigmap.c says by how much.
 *
 * A new firmware needs one line in that table. tools/firmware_tables.py reads
 * it from the firmware's files:
 *
 *   python tools/firmware_tables.py <folder of the unpacked firmware>
 *
 * See docs/research/FIRMWARE_FILES.md, "Display signal numbers". */
#ifndef APPSERVER_SIGMAP_H
#define APPSERVER_SIGMAP_H

#include <stddef.h>

struct sigmap {
    const char *firmware;  /* "44.07.05.22" */
    int info;              /* added to 90-99, the turn (0x169) */
    int limit;             /* added to 153-159, the speed limit's frame (0x1E9) */
    int high;              /* added from 900 up: street, pop-up, lanes (0x229), media (0x328) */
};

#define SIGMAP_OS_RELEASE "/etc/os-release"

/* The firmware's version, "42.01.72.32", from its os-release file. 1, or 0
 * with out empty when the file doesn't say. */
int sigmap_firmware(const char *path, char *out, size_t size);

/* The table's line for a firmware; NULL when it isn't in it */
const struct sigmap *sigmap_find(const char *firmware);

/* For a firmware that isn't in the table: from the offset of the signals from
 * 900 up alone. Every firmware seen so far that moves those also moves the
 * lower ones by one. */
struct sigmap sigmap_guess(int high);

/* A 42.01.72.32 signal number on the map's firmware */
int sigmap_id(const struct sigmap *map, int id);

#endif
