/* The speed limit in 0x1E9 from OpenStreetMap (docs/development/SPEED_LIMIT_PLAN.md).
 * With ENABLED=1 in CUSTOM/etc/speedlimit.conf this follows the satellite
 * position on the maps in CUSTOM/speedmap/ and sends the limit in
 * VITESSE_CONSEIL, where the NAC's own navigation puts TomTom's. Which limit:
 *   1. the map's, for the road and the direction driven;
 *   2. TomTom's, where the map has none, and only while TomTom's own position
 *      is close to the satellites' (it can run off by kilometres);
 *   3. none (0xFF, "unknown").
 * It doesn't need Android Auto. Switched off, NavigationApp sends its own limit
 * again (navmute.h). */
#ifndef APPSERVER_SPEEDLIMIT_H
#define APPSERVER_SPEEDLIMIT_H

#include <stddef.h>
#include <stdint.h>

#include "speedmap.h"

#define SPEEDLIMIT_CONF "etc/speedlimit.conf"   /* under settings_dir() */
#define SPEEDLIMIT_MAPS "speedmap"
#define SPEEDLIMIT_LOG "/tmp/nac-speedlimit.log"
#define SPEEDLIMIT_SIGNAL 154                   /* VITESSE_CONSEIL on 42.01.72.32 (sigmap.h) */
#define SPEEDLIMIT_NONE 0xff

#define SPEEDLIMIT_MOVING 1.5f          /* m/s: below, the heading says nothing */
#define SPEEDLIMIT_HOLD_MS 5000         /* the last road, when none matches */
#define SPEEDLIMIT_GPS_MS 10000         /* the last road, without a position */
#define SPEEDLIMIT_TUNNEL_MS 120000     /* TomTom's limit, without a position */
#define SPEEDLIMIT_AGREE 75.0           /* metres between TomTom's position and ours */

struct speedlimit_input {
    int fix;                            /* a new position */
    float speed;                        /* m/s */
    const struct speedmap_match *match; /* the road there; NULL: none */
    int tomtom;                         /* its limit in km/h; 0: none or not known */
    double tomtom_distance;             /* metres from the position; negative: not known */
};

enum { SPEEDLIMIT_FROM_NONE, SPEEDLIMIT_FROM_MAP, SPEEDLIMIT_FROM_TOMTOM };

struct speedlimit_state {               /* starts as zeros */
    int have_fix, have_road, tomtom_agrees;
    uint32_t fix_at, road_at;
    int limit;                          /* the road's, as in the map */
    char name[128];
    int from;                           /* where the value is from */
};

/* The value to send, 0-255. Called with each position and about once a second
 * without one. */
int speedlimit_step(struct speedlimit_state *s, const struct speedlimit_input *in, uint32_t now_ms);

/* Reads a GNSS queue message: 1 position, 2 course, 0 neither */
struct speedlimit_fix { double lat, lon; float speed, heading; unsigned position_valid, course_valid; };
int speedlimit_message(const unsigned char *data, size_t size, struct speedlimit_fix *fix);

void speedlimit_start(void);

/* For the settings page: the installed maps, "Hungary (2026-12-15)", and what
 * it does now. */
void speedlimit_maps_text(char *out, size_t size);
void speedlimit_state_text(char *out, size_t size);

/* nac-appserver -m FILE, for the updater: checks a map file and prints
 * "<region> <yyyymmdd>" on one line. 0 when it is good. */
int speedlimit_check_file(const char *path);

#endif
