/* Android Auto turn-by-turn, from libnac-aanav.so (aanav/, ANDROID_AUTO.md):
 * the hook in the NAC's Android Auto service sends one JSON object per
 * datagram to NAV_SOCKET; the service is that socket's one reader. It keeps
 * the latest turn, distance and focus for GET navigation.json, always answered
 * by the NAC, and passes every datagram on to NAV_SOCKET ".mon" (where
 * nac-aanavmon listens while the service runs).
 *
 * Reply data (the hook's own objects, unchanged; the web app decodes the
 * enums, as it does the CAN frames):
 *   {"source":"android-auto","active":B,"messages":N,
 *    "turn":{...}|null,"turnAgeMs":A|null,
 *    "distance":{...}|null,"distanceAgeMs":A|null,
 *    "focus":M|null,"focusAgeMs":A|null}
 * active: a turn arrived in the last NAV_STALE_MS (the phone sends one every
 * 1-2 s while a route runs) and no focus release (mode 1) came after it. */
#ifndef APPSERVER_NAV_H
#define APPSERVER_NAV_H

#include <stdint.h>

#define NAV_SOCKET "/tmp/nac-aanav.sock"
#define NAV_IMAGE "/tmp/nac-aanav-turn.img"  /* the hook's latest turn picture (TURN_IMAGE=1) */
#define NAV_IMAGE_MAX (256 * 1024)
#define NAV_MON_SUFFIX ".mon"
#define NAV_STALE_MS 5000
#define NAV_MAX_MESSAGE 1024

/* Binds socket_path (world-writable: the Android Auto service runs as user
 * conaap) and starts the reader. Nothing when socket_path is NULL or "". */
void nav_start(const char *socket_path);

/* One datagram from the hook; also used by the tests. 1 when it was taken. */
int nav_feed(const char *msg, int len, uint32_t now_ms);

/* The reply to GET navigation.json, {"ok":true,"data":{...}}; malloc'd. */
char *nav_reply(uint32_t now_ms);

/* The reply to GET navturn.json: the phone's picture of the next turn, as the
 * hook keeps it in image_path (NULL: NAV_IMAGE), base64:
 *   {"ok":true,"data":{"seq":N,"type":"image/png","width":W,"height":H,
 *    "bytes":B,"png":"<base64>"}}
 * seq is the latest turn's "imageSeq": it changes with the picture, so the web
 * app asks for this only when navigation.json's turn has a new one. Without a
 * picture (TURN_IMAGE=0, none yet): "data":{"seq":null,"png":null}. Malloc'd. */
char *nav_image_reply(const char *image_path);

/* The latest turn and distance, decoded (for the cluster sender, cluster.c).
 * -1 where nothing has arrived. road is UTF-8. */
struct nav_state {
    int active;          /* as "active" in navigation.json */
    int event, side;     /* Android Auto's turn event and side */
    int number, angle;   /* roundabout: the exit number (1...) and its angle, degrees */
    int meters;          /* distance to the turn */
    int distance_for_turn; /* a fresh distance received with or after this turn */
    uint32_t meters_ms;  /* when that distance came (nav_snapshot's clock) */
    uint32_t turn_age, distance_age;  /* ms since the last of each, for the log */
    int released;        /* the phone ended the guidance (focus mode 1) after the turn */
    char road[256];      /* the road of the next turn */
    int dest_meters;     /* to the destination, and the arrival time as the phone writes it */
    char eta[16];        /* ("13:55"); both only at Android Auto 1.6: -1 and "" */
    /* The turn's lanes, as the hook sends them at Android Auto 1.6
     * (aanav/navpb.h): left to right, ','-separated, each lane its
     * directions (LaneShape 0-9, '*' when recommended) '+'-separated, e.g.
     * "4*,1". "" without lanes (always at 1.5). */
    char lanes[64];
};
void nav_snapshot(struct nav_state *s, uint32_t now_ms);

#endif
