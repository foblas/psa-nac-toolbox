/* Reader and road matcher for the speed limit maps (nac-speedmap-*.dat, made by
 * tools/make_speed_map.py). The format and the matcher are described in
 * tools/speed_map.py; this must match the same roads. Reads from the file as it
 * needs it, one cell at a time: a map can be larger than the NAC should keep in
 * memory, and a bad flash page is an error here, not a crash. */
#ifndef APPSERVER_SPEEDMAP_H
#define APPSERVER_SPEEDMAP_H

#include <stddef.h>
#include <stdint.h>

#define SPEEDMAP_UNKNOWN 0
#define SPEEDMAP_NO_LIMIT 255
#define SPEEDMAP_REACH 35.0     /* metres */

struct speedmap {
    int fd;                     /* -1: not open */
    char region[32];
    unsigned date;              /* yyyymmdd */
    int32_t west, south;
    uint32_t ncols, nrows, nroads, runs_size, names_size, crc;
    uint64_t cells, runs, roads, names;     /* offsets in the file */
    unsigned char *cell;        /* the runs of the cell read last */
    uint32_t cell_size;
    int64_t cell_index;         /* -1: none */
};

struct speedmap_match {
    uint32_t road;
    char name[128];             /* "" when it has none */
    int limit;                  /* km/h in the direction driven, or one of the two above */
    double distance, cost;      /* metres; cost: what the matcher compared */
};

/* 0, or -1 with the reason in *why. Checks the header and the sizes. */
int speedmap_open(struct speedmap *m, const char *path, const char **why);
void speedmap_close(struct speedmap *m);
/* Reads the whole file and checks its checksum: 0, or -1 */
int speedmap_verify(struct speedmap *m, const char **why);
/* The road the car is most likely on: 1 found, 0 none, -1 the file can't be
 * read. heading in degrees, negative when not known; previous: the name
 * matched last ("" for none), which is preferred. */
int speedmap_find(struct speedmap *m, double lat, double lon, double heading, const char *previous,
                  struct speedmap_match *match);
/* Metres between two positions close to each other */
double speedmap_distance(double lat1, double lon1, double lat2, double lon2);

#endif
