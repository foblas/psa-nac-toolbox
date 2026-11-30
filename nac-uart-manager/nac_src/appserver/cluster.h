/* Android Auto's next turn on the car's displays (ANDROID_AUTO.md, "The NAC's
 * guidance frames for the cluster"). While Android Auto guides, the service
 * gives SensorFramework the signals the NAC's own navigation export uses
 * (ISensorServer.setSignals over a peer-to-peer D-Bus connection), and the NAC
 * builds the CAN frames and the VUC repeats them:
 *
 *   0x169 ID_INFO_NAV        signals 90-99: guidance active, pictogram,
 *                            distance to the turn (the rest invalid)
 *   0x229 ID_EXPORT_NAV_NOMRUE   943-945: the street name (UTF-8, at most 72
 *                                bytes with its 0; the VUC sends it as a
 *                                multi-frame message)
 *   0x229 ID_EXPORT_NAV_ZOOM     946-974: instead of NOMRUE within 2.4 km of a
 *                                roundabout: the roundabout with an arrow on
 *                                the exit, the distance and the street name;
 *                                one with FIN_CONSIGNE = 0 after it, else the
 *                                MATT keeps the roundabout on the screen
 * (Not 0x0A9 ID_EXPORT_NAV2_NOMRUE: SensorFramework rejects its signals here.)
 *
 * Only changes are sent; when guidance ends, once the "inactive" values the
 * NAC's navigation sends itself. Switched by CLUSTER=1 in the settings file
 * (aanav.conf), re-read when it changes; off by default, since this puts
 * frames on the car's bus. Android Auto's and the NAC's own guidance don't run
 * at the same time, so the two don't send over each other. */
#ifndef APPSERVER_CLUSTER_H
#define APPSERVER_CLUSTER_H

#include <stddef.h>
#include <stdint.h>

#include "../dbusmon/wire.h"
#include "nav.h"

#define CLUSTER_CONF "/Data/mnt-wt/custom/etc/aanav.conf"

/* NUM_PICTO_PRECONS for Android Auto's turn event and side */
int cluster_picto(int event, int side);

/* SEG_ANGLE_n of the exit for a roundabout (Android Auto's event 11 or 13),
 * 0 for anything else. The MATT draws 15 segments 22.5 degrees apart,
 * counter-clockwise from the entry at the bottom (segment 4 right, 8 straight
 * on, 12 left); Android Auto's angle counts the same way for right-hand
 * traffic (side 2: exits 1-3 came as 90, 180, 270). For side 1 (clockwise
 * roundabouts) the angle is taken as counted clockwise: mirrored. */
int cluster_segment(int event, int side, int angle);

/* DISTANCE_PRECONS (13 bits) for a distance in metres: the nearest value of
 * PSA's table (10 m steps to 100 m, then 150 ... 400, 600, 800 m, 1 ... 3 km in
 * 0.2 km steps, 4 ... 8 km, then 1 km steps); 0x1FFF for "unknown" (< 0) */
unsigned cluster_distance_code(int meters);

/* A street name as NOM_RUE: UTF-8, cut at a character boundary, with its 0,
 * at most 72 bytes. Returns the length written. */
size_t cluster_street(const char *road, unsigned char *out);

/* What the displays should show. Equal states send nothing. */
struct cluster_state {
    int active;
    int picto;
    unsigned distance;
    unsigned char street[72];
    size_t street_len;
    int segment;  /* cluster_segment(); 0 also when the turn is over 2.4 km away */
};
void cluster_state_from(const struct nav_state *nav, struct cluster_state *out);

/* The setSignals body, a(iiay), with the parts asked for: the 0x169 signals,
 * the street name (NOMRUE), the roundabout (ZOOM), or the ZOOM that ends it. */
enum { CLUSTER_INFO = 1, CLUSTER_STREET = 2, CLUSTER_ZOOM = 4, CLUSTER_ZOOM_END = 8 };
void cluster_body(const struct cluster_state *s, int parts, struct dbus_buffer *body);

/* CLUSTER=0|1 from a settings file (the last one wins; missing: 0) */
int cluster_enabled(const char *conf_path);

/* The street name replacements, for letters a display can't draw (the bench
 * MATT shows "ő" as "_"). From the settings file:
 *   STREET_MAP=1|0     apply the table (missing: 1)
 *   MAP=from>to        one replacement per line, UTF-8, each side at most
 *                      CLUSTER_MAP_TEXT - 1 bytes, "from" not empty; no MAP
 *                      line at all: the default table (CLUSTER_DEFAULT_MAP)
 * A "#" after a space starts a comment, as everywhere in the file. */
#define CLUSTER_MAP_MAX 64
#define CLUSTER_MAP_TEXT 16
#define CLUSTER_DEFAULT_MAP {{"ő", "ö"}, {"Ő", "Ö"}, {"ű", "ü"}, {"Ű", "Ü"}}
struct cluster_map {
    int enabled;
    int count;
    struct { char from[CLUSTER_MAP_TEXT], to[CLUSTER_MAP_TEXT]; } entry[CLUSTER_MAP_MAX];
};
void cluster_read_map(const char *conf_path, struct cluster_map *map);

/* Applies the table (when enabled) to a street name: each "from" found, left
 * to right, is replaced by its "to"; out gets at most size - 1 bytes and a 0. */
void cluster_apply_map(const struct cluster_map *map, const char *in, char *out, size_t size);

/* Starts the sender thread. sink_path: write each setSignals as a text line
 * there instead of sending it (tests); NULL to send. */
void cluster_start(const char *conf_path, const char *sink_path);

#endif
