/* Android Auto's next turn on the car's displays (ANDROID_AUTO.md, "The NAC's
 * guidance frames for the cluster"). While Android Auto guides, the service
 * gives SensorFramework the signals the NAC's own navigation export uses
 * (ISensorServer.setSignals over a peer-to-peer D-Bus connection), and the NAC
 * builds the CAN frames and the VUC repeats them:
 *
 * (signal IDs of firmware 42.01.72.32; on others sigmap.h says)
 *
 *   0x169 ID_INFO_NAV        signals 90-99: guidance active, pictogram,
 *                            distance to the turn (the rest invalid)
 *   0x229 ID_EXPORT_NAV_NOMRUE   943-945: the street name (UTF-8, at most 72
 *                                bytes with its 0; the VUC sends it as a
 *                                multi-frame message)
 *   0x229 ID_EXPORT_NAV_ZOOM     946-974: the MATT's detailed instruction,
 *                                shown briefly near 1 km and from 400 m until
 *                                the maneuver changes. FIN_CONSIGNE = 0
 *                                ends it and returns the display to its page.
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

#include "../../../common/wire.h"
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

/* The pop-up's exit segment for an ordinary turn, drawn as TomTom draws it
 * (the exit an arrow, straight on plain, no roundabout): the MATT shows the
 * countdown bar only with a pop-up drawn this way, not with the fixed
 * pictogram (bench, 2026-12-09). Right: turn 4, slight 6, sharp 2, ramp and
 * fork 6, merge 7; left mirrored (16 - n). 0 for U-turns, roundabouts,
 * straight on and an unknown side, which keep the fixed pictogram. */
int cluster_junction(int event, int side);

/* DISTANCE_PRECONS (13 bits) for a distance in metres: the nearest value of
 * PSA's table (10 m steps to 100 m, then 150 ... 400, 600, 800 m, 1 ... 3 km in
 * 0.2 km steps, 4 ... 8 km, then 1 km steps); 0x1FFF for "unknown" (< 0) */
unsigned cluster_distance_code(int meters);

/* A street name as NOM_RUE: UTF-8, cut at a character boundary, with its 0,
 * at most 72 bytes. Returns the length written. */
size_t cluster_street(const char *road, unsigned char *out);

/* Lane guidance, 0x229 ID_EXPORT_NAV_LANE (TYPE_INFONAV 3), signals 919-942
 * (ANDROID_AUTO.md, "Lanes on the MATT"): TYPE_INFONAV, LANE_GUID_1-8,
 * CARREFOUR, JUNCTION_VIEW, SEG_DEC_1-8, DISTANCE_CONS, PICTO_BIFURCATION,
 * FIN_CONSIGNE, NOM_SORTIE, PANNEAU. LANE_GUID_n is a 4-bit code; from the
 * NAC's own navigation (NavigationApp's lane type -> code table, matched to
 * its HMI's lane states): 1 no lane; the lane to take 6 straight, 7 left,
 * 8 right, 9 U-turn right, 10 U-turn left; other lanes 11 straight, 12 left,
 * 13 right, 14 U-turn left, 15 U-turn right (the U-turn ones less sure).
 * Like the NAC, the lanes are centred in the 8 slots, the rest 1. */
#define CLUSTER_LANES 8
#define CLUSTER_LANE_NONE 1
/* 1: the sender adds the lane message to the pop-up, as TomTom does (car
 * capture, 2026-12-11). It was held back because the bench MATT drew only a
 * blank picture or a simple junction from it; that MATT is a different unit
 * from the car's (its 0x31C is 3 bytes, the car's 4) and drew the same from a
 * full replay of TomTom's frames (ANDROID_AUTO.md, "Lanes on the MATT"). */
#ifndef CLUSTER_SEND_LANES
#define CLUSTER_SEND_LANES 1
#endif
/* The lane message's CARREFOUR: the junction's picture, with the way to take,
 * from the directions the lanes have and the one to follow; lanes:
 * cluster_lanes()'s codes. An exit has its own picture whatever the lanes say.
 * TomTom sent 3 and then 2 before a motorway exit on the right (car capture,
 * 2026-12-11). The numbers are what the car's MATT draws (the owner's photos of
 * LANE_TEST, 2026-12-16); NavigationApp's own table has others for 4-9.
 *   1 exit left, 2 exit right
 *   straight on and right:  3 right, 9 straight on
 *   left and straight on:   4 left, 8 straight on
 *   all three:              5 straight on, 6 right, 7 left (also for left and
 *                           right only, which has no picture of its own)
 *   0 none: all lanes go the same way, or none is marked to take */
int cluster_lane_crossroad(const unsigned char lanes[CLUSTER_LANES], int event, int side);

/* PICTO_BIFURCATION (PSA: 1 exit by right, 2 exit by left, 3 junction) for
 * Android Auto's turn: off-ramp by its side, fork 3, else 0 (none). TomTom
 * sent 1 at its motorway exit on the right. */
int cluster_lane_picto(int event, int side);

/* The LANE_GUID codes for the hook's lanes text ("4*,1", nav.h), centred;
 * returns the number of lanes shown (at most 8; with more, the 8 around the
 * recommended ones), 0 for none (out all CLUSTER_LANE_NONE). */
int cluster_lanes(const char *lanes, unsigned char out[CLUSTER_LANES]);

/* The lane message's texts, with LANE_TEXT=1 in the settings file (off by
 * default; TomTom sent both empty on 2026-12-11). The car's MATT draws both:
 *   PANNEAU, the road sign, the large box on top: the street and a 0, at most
 *   CLUSTER_SIGN_TEXT bytes
 *   NOM_SORTIE, the exit's name, the narrow bar over the lanes: 16 bytes filled
 *   with 0, so 15 of text: cluster_trip_text()
 * sign's length is returned, with its 0; 1 for no street. */
#define CLUSTER_EXIT_TEXT 16
#define CLUSTER_SIGN_TEXT 72  /* a street (at most 71) and the 0; the NAC's limit is 100 */
size_t cluster_lane_text(const char *street, const char *trip, unsigned char exit_name[CLUSTER_EXIT_TEXT],
                         unsigned char sign[CLUSTER_SIGN_TEXT]);

/* What is left to the destination and the arrival time, "1.5 km 13:55"; the
 * distance alone when eta is empty or doesn't fit; "" when it isn't known (-1) */
void cluster_trip_text(int meters, const char *eta, char out[CLUSTER_EXIT_TEXT]);

/* What the displays should show. Equal states send nothing. */
struct cluster_state {
    int active;
    int picto;
    unsigned distance;
    unsigned char street[72];
    size_t street_len;
    int segment;  /* the zoom's arrow: cluster_segment(), else cluster_junction();
                   * 0 also when the turn is over 2.4 km away */
    unsigned zoom;  /* 0 outside the pop-up, otherwise the maneuver's ID */
    int bar;        /* the pop-up's countdown bar: SEG_DEC segments lit, 0-8; only
                     * with a drawn junction (the MATT shows no fixed pictogram with it) */
    int junction;   /* segment is a junction's exit, not a roundabout's: no SEG_MQ_RP,
                     * segment 8 (straight on) plain, as TomTom draws a turn */
    int lane_count; /* the turn's lanes (Android Auto 1.6), 0 for none; sent as
                     * ID_EXPORT_NAV_LANE while the pop-up is open, with
                     * cluster_lane_crossroad(), cluster_lane_picto() and the
                     * takeover. 0 also when the lanes have no junction picture:
                     * the pop-up then keeps its arrow */
    unsigned char lanes[CLUSTER_LANES];
    /* the lane message's CARREFOUR, JUNCTION_VIEW (NavigationApp's junction
     * type 0-9, its picture) and PICTO_BIFURCATION; 0 = none */
    unsigned char lane_crossroad, lane_view, lane_picto;
    /* as TomTom while its motorway junction view shows (capture 2026-12-11):
     * 0x169 without its arrow and distance (63, 0x1FFF), and the bar only in
     * the lanes, the pop-up's SEG_DEC all 0 */
    unsigned char lane_takeover;
    int lane_text;  /* the lane message with its texts: cluster_lane_text() */
    char trip[CLUSTER_EXIT_TEXT];  /* cluster_trip_text() */
};

/* The pop-up's countdown bar for the metres to the turn: all 8 segments lit
 * down to CLUSTER_BAR_METERS, then going out from SEG_DEC_1 in proportion, 0
 * at the turn. As TomTom's frames (bench capture 2026-12-04: FF at 50 m, 7F/3F
 * at 40, 1F at 30, 07 at 20, 03/01 at 10, 00 at 0). 8 when unknown (< 0). */
#define CLUSTER_BAR_METERS 50
int cluster_bar(int meters);
void cluster_state_from(const struct nav_state *nav, struct cluster_state *out);

struct cluster_popup {
    struct nav_state turn;
    unsigned maneuver;
    int preview_started;
    int approaching;
    uint32_t preview_ms;
    /* The speed from the phone's last two distances (it sends one every 1-2 s),
     * to count the bar down between them: mm/s, 0 while unknown */
    int last_meters;
    uint32_t last_ms;
    int speed;
    int bar;  /* the bar last sent for this maneuver */
};

/* The distance to the turn now: the phone's last one, less what the car has
 * covered since at the estimated speed (at most CLUSTER_GUESS_MS of it, and
 * not below 0) */
#define CLUSTER_GUESS_MS 3000
int cluster_meters_now(const struct cluster_popup *popup, int meters, uint32_t meters_ms, uint32_t now);
void cluster_popup_update(struct cluster_popup *popup, const struct nav_state *nav,
                          uint32_t now, struct cluster_state *state);

/* LOG=1 in the settings file (the last one wins; missing: 0): log each time the
 * pop-up opens and closes, with the street */
int cluster_logging(const char *conf_path);

/* LANE_TEXT=1, read the same way */
int cluster_lane_texts(const char *conf_path);

/* QUIET_NAV=0, read the same way: let the NAC's own navigation write to the
 * displays while Android Auto guides (navmute.h). Missing: 1. */
int cluster_quiet_nav(const char *conf_path);

/* LANE_TEST=1, read the same way: switched on while nothing guides, the sender
 * shows the MATT's junction pictures 1-9 one after the other, twice, each with
 * its number in the texts, to find out what the car's MATT draws for each.
 * Fills state for elapsed ms after the start; 0 when the test is over. */
#define CLUSTER_PICTURE_MS 5000u
int cluster_lane_test(const char *conf_path);
int cluster_picture_test(uint32_t elapsed, struct cluster_state *state);

/* Why the pop-up that was open for maneuver before is gone in state (or gave
 * way to another one's), for the log */
const char *cluster_popup_reason(const struct cluster_popup *popup, const struct nav_state *nav,
                                 const struct cluster_state *state, unsigned before);

/* The setSignals body, a(iiay), with the parts asked for: the 0x169 signals,
 * the street name (NOMRUE), the detailed instruction (ZOOM), or its end, the
 * lanes (LANE, with the pop-up's distance and bar), or their end (no lanes,
 * FIN_CONSIGNE 0). */
enum { CLUSTER_INFO = 1, CLUSTER_STREET = 2, CLUSTER_ZOOM = 4, CLUSTER_ZOOM_END = 8,
       CLUSTER_LANE = 16, CLUSTER_LANE_END = 32 };
void cluster_body(const struct cluster_state *s, int parts, struct dbus_buffer *body);

/* CLUSTER=0|1 from a settings file (the last one wins; missing: 0) */
int cluster_enabled(const char *conf_path);

/* CLUSTER_OFFSET=N from the settings file, only for a firmware that isn't in
 * sigmap.c: added to every signal ID from 900 up (street, zoom, media).
 * The last valid one wins; missing or outside 0..CLUSTER_OFFSET_MAX: 0. */
#define CLUSTER_OFFSET_MAX 200
int cluster_offset(const char *conf_path);

/* Chooses the signal numbers for this NAC (sigmap.h), by the firmware that
 * os_release names, else by CLUSTER_OFFSET. Called before the threads start
 * and by the sender when the settings change. 1 when they are other than
 * before (or the first), which is also logged. */
int cluster_signals(const char *conf_path, const char *os_release);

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

/* Android Auto's track on the MATT (ANDROID_AUTO.md, "The track on the MATT:
 * 0x328"). The NAC exports Android Auto in 0x328's projection layout with the
 * app's name, which the MATT ignores (it keeps showing the radio), so while
 * Android Auto is the source the sender gives SensorFramework 0x328's media
 * layout, as the NAC's ExportController does for USB:
 *   1069 type 2 (media), 1070 media type 3 (USB), 1071 mute 0, 1072-1075 0,
 *   1076 track number and 1077 track count 0xFFFF (unknown), 1078 the text.
 * The text is "Title - Artist" (just the one known, "Android Auto" before the
 * first track), with the street name table applied, UTF-8, no 0. The MATT
 * shows only the text up to a first 0 (the NAC's own USB frame adds
 * 0 "artist" 0 "album", which it ignores), and only CLUSTER_MEDIA_SHOWN
 * characters of it, then "..", without scrolling (bench, 2026-12-09). So
 * when "Title - Artist" is longer, the title is shortened with ".." and the
 * artist, cut to CLUSTER_MEDIA_ARTIST characters, still shows. At most
 * CLUSTER_MEDIA_TEXT bytes, cut at a character boundary. Sent when it
 * changes; the NAC's own export takes the MATT back with the next source.
 * Under the same CLUSTER=1 switch. */
#define CLUSTER_MEDIA_TEXT 90
#define CLUSTER_MEDIA_SHOWN 46
#define CLUSTER_MEDIA_ARTIST 20
#define CLUSTER_MEDIA_USB 3
size_t cluster_media_text(const char *song, const char *artist, unsigned char *out);
void cluster_media_body(const unsigned char *text, size_t len, struct dbus_buffer *body);

/* Testing (nac-clustertest): send one 0x328 media frame at a chosen signal-ID
 * offset (the media base 1069 + offset, the text at 1078 + offset),
 * (negative: the numbers cluster_signals chose), with the text cluster_media_text builds from
 * song and artist ("" for none). Lets a new firmware's offset be found by
 * trial without a rebuild. Returns 0 when setSignals accepted the frame. See
 * SENSOR_INJECT_44.md. */
int cluster_test_inject(int offset, const char *song, const char *artist);

/* Testing (nac-clustertest --picto): the 0x169 guidance signals with this
 * NUM_PICTO_PRECONS and the distance coded from meters, then the street name,
 * as the sender sends them; with bar >= 0 the zoom pop-up instead of the
 * street, with that many countdown segments lit, and with junction 1-15 drawn
 * as TomTom draws a turn (that segment an arrow, straight on plain) instead of
 * the fixed pictogram. lanes (the hook's text, e.g. "4*,1"; NULL or "" for
 * none) adds the lane message after the pop-up. picto < 0 sends the "guidance
 * ended" values, the end of the pop-up and of the lanes, and an empty name.
 * Returns 0 when setSignals accepted every call. */
int cluster_test_nav(int offset, int picto, int meters, const char *street, int bar, int junction,
                     const char *lanes);
/* For nac-clustertest: the lane message's CARREFOUR, JUNCTION_VIEW and
 * PICTO_BIFURCATION in the next cluster_test_nav (0 = none) */
void cluster_test_lane_view(int crossroad, int view, int picto, int takeover);
/* For nac-clustertest --lane-text: the street in the lane message's texts too */
void cluster_test_lane_text(int on);
/* For nac-clustertest --sig: one setSignals call with the given signals,
 * "ID=HEX[,ID=HEX...]" (decimal IDs, no offset), e.g. "21=000000,28=02" */
int cluster_test_raw(const char *spec);

/* Why the last connection to SensorFramework or setSignals call failed: the
 * step (system bus, getSockAddress, the peer socket, setSignals) and the
 * reason (no reply within 3 s, connection closed, or the error reply's name
 * and message); "" after a success. */
const char *cluster_last_error(void);

/* One setSignals call with one signal of one byte, by its 42.01.72.32 ID
 * (sigmap.h); from any thread. 0 when it was accepted. */
int cluster_send_signal(int id, unsigned char value);

/* Starts the sender thread. sink_path: write each setSignals as a text line
 * there instead of sending it (tests); NULL to send. */
void cluster_start(const char *conf_path, const char *sink_path);

#endif
