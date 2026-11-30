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
};
void cluster_state_from(const struct nav_state *nav, struct cluster_state *out);

/* The setSignals body, a(iiay): the 0x169 signals if with_info, the street
 * name signals if with_street. */
void cluster_body(const struct cluster_state *s, int with_info, int with_street, struct dbus_buffer *body);

/* CLUSTER=0|1 from a settings file (the last one wins; missing: 0) */
int cluster_enabled(const char *conf_path);

/* Starts the sender thread. sink_path: write each setSignals as a text line
 * there instead of sending it (tests); NULL to send. */
void cluster_start(const char *conf_path, const char *sink_path);

#endif
