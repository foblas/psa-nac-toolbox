#include "cluster.h"
#include "navmute.h"
#include "media.h"

#include <ctype.h>
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

/* The NAC's navigation export (libAfwNavExport.so) uses these signal IDs; the
 * values below are those it sends for "no guidance" (ANDROID_AUTO.md). */
enum {
    SIG_ETAT_NAV = 90, SIG_ETAT_CALCUL, SIG_NUM_PICTO_PRECONS, SIG_ALT, SIG_PICTO_DRAP_ARRIVEE,
    SIG_PICTO_HEURE_ARRIVEE, SIG_ARRIVEE, SIG_DISTANCE_PRECONS, SIG_HEURE, SIG_MINUTE,
    SIG_NAV_NOMRUE_TYPE = 943, SIG_NAV_NOMRUE_ZONE = 944, SIG_NAV_NOMRUE_NOM = 945,
    /* ID_EXPORT_NAV_ZOOM (0x229): TYPE_INFONAV, FIN_CONSIGNE, DISTANCE_CONS,
     * SEG_DEC_1-8, SEG_ANGLE_1-15, SEG_MQ_RP, NUM_PICTO_CONS, NOM_RUE */
    SIG_ZOOM_TYPE = 946, SIG_ZOOM_FIN_CONSIGNE, SIG_ZOOM_DISTANCE, SIG_ZOOM_SEG_DEC_1,
    SIG_ZOOM_SEG_ANGLE_1 = SIG_ZOOM_SEG_DEC_1 + 8, SIG_ZOOM_SEG_MQ_RP = SIG_ZOOM_SEG_ANGLE_1 + 15,
    SIG_ZOOM_PICTO, SIG_ZOOM_NOM,
    /* ID_EXPORT_NAV_LANE (0x229): NavLaneMsg's 24 signals, in order */
    SIG_LANE_TYPE = 919, SIG_LANE_GUID_1 = 920, SIG_LANE_CARREFOUR = 928, SIG_LANE_JUNCTION_VIEW,
    SIG_LANE_SEG_DEC_1, SIG_LANE_DISTANCE = SIG_LANE_SEG_DEC_1 + 8, SIG_LANE_PICTO_BIFURCATION,
    SIG_LANE_FIN_CONSIGNE, SIG_LANE_NOM_SORTIE, SIG_LANE_PANNEAU,
    /* 0x328's media layout, as ExportController's tables give it (frame type 2) */
    SIG_AUDIO_MEDIA_TYPE_SOURCE = 1069, SIG_AUDIO_MEDIA_TYPE, SIG_AUDIO_MEDIA_MUTE, SIG_AUDIO_MEDIA_TEXT = 1078,
};

/* Firmware CAN-catalogue shift (SENSOR_INJECT_44.md). The IDs above are the
 * NAC's own export signal IDs on firmware 42.01.72.32. A later catalogue can
 * insert IDs below the street/zoom/media blocks, moving every signal at or
 * above CLUSTER_SIG_SHIFT_MIN up by a fixed amount, while the low nav block
 * (0x169, IDs 90-99) stays put. Confirmed: 44.07.05.22 shifts them by +15
 * (e.g. the media text 1078 -> 1093, the zoom type 946 -> 961). The offset is
 * the CLUSTER_OFFSET setting (cluster_offset()), read again whenever the
 * settings file changes; a wrong one makes media back off, so nav is never
 * affected. How to find a new firmware's offset: SENSOR_INJECT_44.md. */
#define CLUSTER_SIG_SHIFT_MIN 900
static int g_sig_offset = 0;

#define AUDIO_TYPE_MEDIA 2
#define TYPE_INFONAV_ZOOM 0x01    /* "export Z2 combine" */
#define TYPE_INFONAV_STREET 0x02  /* "nom rue en cours" */
#define TYPE_INFONAV_LANE 0x03    /* NavLaneMsg::init's value */
#define DISTANCE_UNKNOWN 0x1FFF
#define ZOOM_DISTANCE_MAX 26      /* DISTANCE_CONS: PSA's table up to 2.4 km, as DISTANCE_PRECONS */
#define ZOOM_DISTANCE_INVALID 0x1B
#define LANE_DISTANCE_INVALID 0x1F  /* what TomTom ends its lanes with (capture 2026-12-11) */
#define SEGMENT_BASIC 0x01
#define SEGMENT_ARROW 0x02       /* SEG_ANGLE_n: 0 off, 1 basic, 2 arrow, 3 one way */
#define PREVIEW_METERS 1000
#define APPROACH_METERS 400
#define PREVIEW_MS 4000u
/* While we guide, the NAC's own navigation is kept off the displays (navmute.h)
 * and only changes are sent, as TomTom does. Where that can't be done (another
 * firmware, QUIET_NAV=0), it writes the same signals as the car moves (ETAT_NAV
 * 0 with a compass heading, and the current street or an empty one), which takes
 * ours off the MATT until we send again (ANDROID_AUTO.md, "The NAC's own
 * navigation writes over ours"): everything shown is then sent again this often.
 * With the pop-up open that is every step of the sender (0.5 s). */
#define QUIET_CHECK_MS 2000u  /* NavigationApp may have been restarted */
#define POPUP_REPEAT_MS 400u
#define GUIDANCE_REPEAT_MS 900u

/* Android Auto's turn events (NavigationNextTurnEvent) and sides */
enum { AA_LEFT = 1, AA_RIGHT = 2 };

int cluster_picto(int event, int side)
{
    switch (event) {
    case 3: case 4: case 5:               /* slight turn, turn, sharp turn */
        return side == AA_LEFT ? 6 : side == AA_RIGHT ? 7 : 0;
    case 6:                               /* U-turn */
        return side == AA_RIGHT ? 4 : 3;
    case 7: case 8: case 9: case 10:      /* on-ramp, off-ramp, fork, merge */
        return side == AA_LEFT ? 1 : side == AA_RIGHT ? 2 : 0;
    case 11: case 12: case 13:            /* roundabout enter, exit, enter and exit */
        return 5;
    case 19:                              /* destination */
        return 24;                        /* arrival flag */
    default:                              /* depart, name change, straight, ferry, unknown */
        return 0;                         /* straight road */
    }
}

int cluster_segment(int event, int side, int angle)
{
    if ((event != 11 && event != 13) || angle <= 0 || angle >= 360)
        return 0;
    int segment = (angle * 2 + 22) / 45;  /* the nearest 22.5 degrees */
    if (segment < 1)
        segment = 1;
    if (segment > 15)
        segment = 15;
    return side == AA_LEFT ? 16 - segment : segment;
}

int cluster_junction(int event, int side)
{
    if (side != AA_LEFT && side != AA_RIGHT)
        return 0;
    int right;
    switch (event) {
    case 3: right = 6; break;                       /* slight turn */
    case 4: right = 4; break;                       /* turn */
    case 5: right = 2; break;                       /* sharp turn */
    case 7: case 8: case 9: right = 6; break;       /* on-ramp, off-ramp, fork */
    case 10: right = 7; break;                      /* merge */
    default: return 0;                              /* U-turn, roundabout, straight, ... */
    }
    return side == AA_LEFT ? 16 - right : right;
}

/* PSA's DISTANCE_PRECONS table up to 8 km: code -> metres */
static const int distance_table[] = {
    0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 150, 200, 250, 300, 350, 400, 600, 800,
    1000, 1200, 1400, 1600, 1800, 2000, 2200, 2400, 2600, 2800, 3000, 4000, 5000, 6000, 7000, 8000,
};
#define DISTANCE_TABLE_LEN ((int)(sizeof distance_table / sizeof distance_table[0]))

unsigned cluster_distance_code(int meters)
{
    if (meters < 0)
        return DISTANCE_UNKNOWN;
    if (meters > 8000) {
        long code = DISTANCE_TABLE_LEN - 1 + (meters - 8000 + 500) / 1000;  /* 1 km steps */
        return code > 0x1FFE ? 0x1FFE : (unsigned)code;
    }
    int best = 0;
    for (int i = 1; i < DISTANCE_TABLE_LEN; i++)
        if (abs(distance_table[i] - meters) < abs(distance_table[best] - meters))
            best = i;
    return (unsigned)best;
}

size_t cluster_street(const char *road, unsigned char *out)
{
    size_t n = strlen(road);
    if (n > 71) {
        n = 71;
        while (n > 0 && ((unsigned char)road[n] & 0xc0) == 0x80)  /* don't cut a character */
            n--;
    }
    memcpy(out, road, n);
    out[n] = 0;
    return n + 1;
}

size_t cluster_lane_text(const char *street, const char *trip, unsigned char exit_name[CLUSTER_EXIT_TEXT],
                         unsigned char sign[CLUSTER_SIGN_TEXT])
{
    memset(exit_name, 0, CLUSTER_EXIT_TEXT);
    memcpy(exit_name, trip, strnlen(trip, CLUSTER_EXIT_TEXT - 1));
    sign[0] = 0;
    return *street ? cluster_street(street, sign) : 1;
}

void cluster_trip_text(int meters, const char *eta, char out[CLUSTER_EXIT_TEXT])
{
    char left[24];
    out[0] = 0;
    if (meters < 0)
        return;
    if (meters < 995)
        snprintf(left, sizeof left, "%d m", (meters + 5) / 10 * 10);
    else if (meters < 9950)
        snprintf(left, sizeof left, "%d.%d km", (meters + 50) / 1000, (meters + 50) / 100 % 10);
    else
        snprintf(left, sizeof left, "%d km", (meters + 500) / 1000);
    size_t n = strlen(left), e = strlen(eta);
    if (n >= CLUSTER_EXIT_TEXT)
        return;
    memcpy(out, left, n + 1);
    if (e && n + 1 + e < CLUSTER_EXIT_TEXT) {
        out[n] = ' ';
        memcpy(out + n + 1, eta, e + 1);
    }
}

/* LANE_GUID codes for a lane's direction (LaneShape): the lane to take, other lanes */
static unsigned lane_code(int shape, int recommended)
{
    enum { STRAIGHT, LEFT, RIGHT, U_LEFT, U_RIGHT };
    static const unsigned take[] = {6, 7, 8, 10, 9}, other[] = {11, 12, 13, 14, 15};
    int kind = shape == 8 ? U_LEFT : shape == 9 ? U_RIGHT
             : shape == 2 || shape == 4 || shape == 6 ? LEFT
             : shape == 3 || shape == 5 || shape == 7 ? RIGHT : STRAIGHT;  /* 1, 0 unknown */
    return recommended ? take[kind] : other[kind];
}

int cluster_lanes(const char *lanes, unsigned char out[CLUSTER_LANES])
{
    enum { MAX = 32 };
    unsigned char code[MAX];
    int n = 0, first_rec = -1, last_rec = -1;
    memset(out, CLUSTER_LANE_NONE, CLUSTER_LANES);
    for (const char *p = lanes ? lanes : ""; *p && n < MAX;) {
        /* one lane: the first recommended direction, else the first one */
        int shape = -1, recommended = 0;
        for (; *p && *p != ','; p++) {
            if (*p < '0' || *p > '9')
                continue;
            int r = p[1] == '*';
            if (shape < 0 || (r && !recommended)) {
                shape = *p - '0';
                recommended = r;
            }
        }
        if (*p == ',')
            p++;
        if (shape < 0)
            shape = 0;
        code[n] = (unsigned char)lane_code(shape, recommended);
        if (recommended) {
            if (first_rec < 0)
                first_rec = n;
            last_rec = n;
        }
        n++;
    }
    int start = 0, shown = n;
    if (n > CLUSTER_LANES) {  /* the 8 around the lanes to take */
        start = first_rec < 0 ? 0 : (first_rec + last_rec + 1) / 2 - CLUSTER_LANES / 2;
        if (start > n - CLUSTER_LANES)
            start = n - CLUSTER_LANES;
        if (start < 0)
            start = 0;
        shown = CLUSTER_LANES;
    }
    int offset = (CLUSTER_LANES - shown) / 2;  /* centred, as NavigationApp does */
    for (int i = 0; i < shown; i++)
        out[offset + i] = code[start + i];
    return shown;
}

int cluster_lane_crossroad(const unsigned char lanes[CLUSTER_LANES], int event, int side)
{
    enum { LEFT = 1, RIGHT = 2, STRAIGHT = 4 };
    /* LANE_GUID 6-15 (lane_code()) -> direction; 6-10 are lanes to take */
    static const unsigned char way[16] = {[6] = STRAIGHT, [7] = LEFT, [8] = RIGHT, [9] = RIGHT, [10] = LEFT,
                                          [11] = STRAIGHT, [12] = LEFT, [13] = RIGHT, [14] = LEFT, [15] = RIGHT};
    int ways = 0, follow = 0;
    for (int i = 0; i < CLUSTER_LANES; i++) {
        int w = way[lanes[i] & 15];
        ways |= w;
        if (w && lanes[i] <= 10)
            follow = w;
    }
    if (event == 8 && (side == AA_LEFT || side == AA_RIGHT))  /* off-ramp */
        return side == AA_LEFT ? 1 : 2;
    if (!follow || ways == follow)
        return 0;
    if (ways == (LEFT | RIGHT | STRAIGHT))
        return follow == LEFT ? 7 : follow == RIGHT ? 6 : 5;
    if (ways == (LEFT | RIGHT))  /* no picture without the road straight on */
        return follow == LEFT ? 7 : 6;
    return follow == LEFT ? 4 : follow == RIGHT ? 3 : ways & LEFT ? 8 : 9;
}

int cluster_lane_picto(int event, int side)
{
    switch (event) {
    case 8:                               /* off-ramp */
        return side == AA_RIGHT ? 1 : side == AA_LEFT ? 2 : 0;
    case 9:                               /* fork */
        return 3;
    default:
        return 0;
    }
}

void cluster_state_from(const struct nav_state *nav, struct cluster_state *out)
{
    memset(out, 0, sizeof *out);
    out->active = nav->active;
    memset(out->lanes, CLUSTER_LANE_NONE, sizeof out->lanes);
    if (nav->active) {
        out->lane_count = cluster_lanes(nav->lanes, out->lanes);
        if (out->lane_count)
            out->lane_crossroad = (unsigned char)cluster_lane_crossroad(out->lanes, nav->event, nav->side);
        if (out->lane_crossroad) {
            out->lane_picto = (unsigned char)cluster_lane_picto(nav->event, nav->side);
        } else {  /* no picture: the lanes would only take the pop-up's arrow away */
            out->lane_count = 0;
            memset(out->lanes, CLUSTER_LANE_NONE, sizeof out->lanes);
        }
        out->picto = cluster_picto(nav->event, nav->side);
        out->distance = cluster_distance_code(nav->meters);
        out->street_len = cluster_street(nav->road, out->street);
        if (out->distance <= ZOOM_DISTANCE_MAX) {
            out->segment = cluster_segment(nav->event, nav->side, nav->angle);
            if (!out->segment) {
                out->segment = cluster_junction(nav->event, nav->side);
                out->junction = out->segment != 0;
            }
        }
    } else {
        out->distance = DISTANCE_UNKNOWN;
        out->street_len = 1;  /* "" */
    }
}

int cluster_bar(int meters)
{
    if (meters < 0 || meters >= CLUSTER_BAR_METERS)
        return 8;
    return (meters * 8 + CLUSTER_BAR_METERS / 2) / CLUSTER_BAR_METERS;
}

int cluster_meters_now(const struct cluster_popup *popup, int meters, uint32_t meters_ms, uint32_t now)
{
    uint32_t since = now - meters_ms;
    if (meters < 0 || !popup->speed || (int32_t)since <= 0)
        return meters;
    if (since > CLUSTER_GUESS_MS)
        since = CLUSTER_GUESS_MS;
    int covered = (int)((int64_t)popup->speed * since / 1000000);
    return meters > covered ? meters - covered : 0;
}

/* The speed from two distances to the same turn: only for a plausible pair
 * (at least 0.5 s apart, at most 70 m/s), else unknown */
static void popup_speed(struct cluster_popup *popup, int meters, uint32_t meters_ms)
{
    if (meters_ms == popup->last_ms)
        return;  /* the same datagram */
    uint32_t dt = meters_ms - popup->last_ms;
    if (popup->last_ms && dt < 500)
        return;  /* too close: keep the older one to measure from */
    int dm = popup->last_meters - meters;
    popup->speed = popup->last_ms && dt <= 5000 && dm >= 0 && (int64_t)dm * 1000 <= (int64_t)70 * dt
                   ? (int)((int64_t)dm * 1000000 / dt) : 0;
    popup->last_meters = meters;
    popup->last_ms = meters_ms;
}

void cluster_popup_update(struct cluster_popup *popup, const struct nav_state *nav,
                          uint32_t now, struct cluster_state *state)
{
    state->zoom = 0;
    state->bar = 0;
    /* A roundabout without an exit angle still has its basic 0x169
     * instruction. The fixed ZOOM pictogram 5 would show a U-turn. */
    if (!nav->active || !state->picto || (state->picto == 5 && !state->segment)) {
        popup->turn.active = 0;
        return;
    }

    struct nav_state *turn = &popup->turn;
    int new_distance = nav->distance_for_turn && nav->meters >= 0;
    /* AA exposes no maneuver ID. A distance jump also catches consecutive
     * turns with the same direction and street, or a reroute to that street. */
    int distance_jump = new_distance && turn->meters >= 0 &&
                        nav->meters - turn->meters >= (turn->meters <= 30 ? 50 : 150);
    if (!turn->active || nav->event != turn->event || nav->side != turn->side ||
        nav->number != turn->number || nav->angle != turn->angle ||
        strcmp(nav->road, turn->road) != 0 || distance_jump) {
        *turn = *nav;
        turn->meters = -1;
        if (++popup->maneuver == 0)
            popup->maneuver = 1;
        popup->preview_started = popup->approaching = 0;
        popup->last_ms = 0;
        popup->speed = 0;
        popup->bar = 8;
    }

    if (new_distance && nav->meters_ms)
        popup_speed(popup, nav->meters, nav->meters_ms);
    if (new_distance) {
        if (turn->meters < 0 || nav->meters < turn->meters)
            turn->meters = nav->meters;
        if (nav->meters <= APPROACH_METERS)
            popup->approaching = 1;
        else if (nav->meters <= PREVIEW_METERS && !popup->preview_started && !popup->approaching) {
            popup->preview_started = 1;
            popup->preview_ms = now;
        }
    }

    if (state->distance <= ZOOM_DISTANCE_MAX &&
        (popup->approaching || (popup->preview_started && now - popup->preview_ms < PREVIEW_MS))) {
        state->zoom = popup->maneuver;
        /* Only with a drawn junction: with the fixed pictogram and a lit bar the
         * bench MATT showed no turn at all (2026-12-09) */
        state->bar = !state->junction ? 0
                     : cluster_bar(new_distance ? cluster_meters_now(popup, nav->meters, nav->meters_ms, now)
                                                : turn->meters);
        /* never back up: a distance a little above the estimate keeps the bar */
        if (state->bar > popup->bar)
            state->bar = popup->bar;
        popup->bar = state->bar;
    }
}

const char *cluster_popup_reason(const struct cluster_popup *popup, const struct nav_state *nav,
                                 const struct cluster_state *state, unsigned before)
{
    if (!nav->active)
        return nav->released ? "the phone ended the guidance" : "no turn from the phone for 5 s";
    if (nav->meters < 0)
        return "no distance from the phone for 5 s";
    if (popup->maneuver != before)
        return "the phone's step changed";
    if (!state->picto || (state->picto == 5 && !state->segment))
        return "the step has no pop-up";
    return "the preview is over";
}

/* One line each time the pop-up opens, closes or changes to another maneuver,
 * with the clock of the hook's own logs ("t"), to find out why it came and went */
static void log_popup(const struct cluster_popup *popup, const struct nav_state *nav,
                      const struct cluster_state *state, unsigned before, uint32_t now)
{
    if (before)
        fprintf(stderr, "cluster: t=%u pop-up closed: %s (turn %u ms old, distance %u ms old)\n", (unsigned)now,
                cluster_popup_reason(popup, nav, state, before), (unsigned)nav->turn_age, (unsigned)nav->distance_age);
    if (state->zoom)
        fprintf(stderr, "cluster: t=%u pop-up open at %d m: event %d side %d \"%s\" lanes \"%s\"\n", (unsigned)now,
                nav->meters, nav->event, nav->side, nav->road, nav->lanes);
}

static void put_signal(struct dbus_buffer *b, int id, const unsigned char *value, size_t count)
{
    if (id >= CLUSTER_SIG_SHIFT_MIN)  /* street/zoom/media move with the catalogue */
        id += g_sig_offset;
    dbus_pad(b, 8);  /* a struct */
    dbus_put_u32(b, (uint32_t)id);
    dbus_put_u32(b, 0);
    dbus_put_bytes(b, value, count);
}

static void put1(struct dbus_buffer *b, int id, unsigned value)
{
    unsigned char v = (unsigned char)value;
    put_signal(b, id, &v, 1);
}

static void put2(struct dbus_buffer *b, int id, unsigned value)
{
    unsigned char v[2] = {(unsigned char)(value >> 8), (unsigned char)value};  /* high byte first */
    put_signal(b, id, v, 2);
}

/* UTF-8 characters in text */
static size_t chars(const char *text)
{
    size_t n = 0;
    for (; *text; text++)
        n += ((unsigned char)*text & 0xc0) != 0x80;
    return n;
}

/* The bytes of text's first max characters */
static size_t first_chars(const char *text, size_t max)
{
    size_t i = 0;
    for (size_t n = 0; text[i]; i++)
        if (((unsigned char)text[i] & 0xc0) != 0x80 && n++ == max)
            break;
    return i;
}

/* Appends len bytes of text at out[n], within CLUSTER_MEDIA_TEXT, not
 * cutting a character; the new length */
static size_t append(unsigned char *out, size_t n, const char *text, size_t len)
{
    if (len > CLUSTER_MEDIA_TEXT - n) {
        len = CLUSTER_MEDIA_TEXT - n;
        while (len > 0 && ((unsigned char)text[len] & 0xc0) == 0x80)
            len--;
    }
    memcpy(out + n, text, len);
    return n + len;
}

size_t cluster_media_text(const char *song, const char *artist, unsigned char *out)
{
    if (!*song || !*artist) {
        const char *text = *song ? song : *artist ? artist : "Android Auto";
        return append(out, 0, text, strlen(text));
    }
    /* "Title - Artist"; too long for the display, the title is shortened with
     * ".." so the artist (at most CLUSTER_MEDIA_ARTIST characters) still shows */
    size_t artist_len = chars(artist) > CLUSTER_MEDIA_ARTIST ? CLUSTER_MEDIA_ARTIST : chars(artist);
    size_t n;
    if (chars(song) + 3 + artist_len <= CLUSTER_MEDIA_SHOWN && artist_len == chars(artist)) {
        n = append(out, 0, song, strlen(song));
    } else {
        size_t room = CLUSTER_MEDIA_SHOWN - 3 - artist_len;  /* for the title, ".." included */
        if (chars(song) <= room) {
            n = append(out, 0, song, strlen(song));
        } else {
            n = append(out, 0, song, first_chars(song, room - 2));
            n = append(out, n, "..", 2);
        }
    }
    n = append(out, n, " - ", 3);
    return append(out, n, artist, first_chars(artist, artist_len));
}

void cluster_media_body(const unsigned char *text, size_t len, struct dbus_buffer *body)
{
    memset(body, 0, sizeof *body);
    dbus_put_u32(body, 0);  /* the array's length, set below */
    dbus_pad(body, 8);
    size_t start = body->size;
    put1(body, SIG_AUDIO_MEDIA_TYPE_SOURCE, AUDIO_TYPE_MEDIA);
    put1(body, SIG_AUDIO_MEDIA_TYPE, CLUSTER_MEDIA_USB);
    put1(body, SIG_AUDIO_MEDIA_MUTE, 0);
    for (int id = SIG_AUDIO_MEDIA_MUTE + 1; id <= SIG_AUDIO_MEDIA_MUTE + 4; id++)
        put1(body, id, 0);
    put2(body, SIG_AUDIO_MEDIA_MUTE + 5, 0xFFFF);  /* track number: unknown */
    put2(body, SIG_AUDIO_MEDIA_MUTE + 6, 0xFFFF);  /* track count */
    put_signal(body, SIG_AUDIO_MEDIA_TEXT, text, len);
    dbus_set_u32(body, 0, (uint32_t)(body->size - start));
}

static void put_zoom(struct dbus_buffer *b, const struct cluster_state *s, int end)
{
    put1(b, SIG_ZOOM_TYPE, TYPE_INFONAV_ZOOM);
    put1(b, SIG_ZOOM_FIN_CONSIGNE, end ? 0 : 1);  /* 0: end of instruction, 1: ongoing */
    put1(b, SIG_ZOOM_DISTANCE, end ? ZOOM_DISTANCE_INVALID : s->distance);
    for (int i = 0; i < 8; i++)  /* the countdown bar goes out from SEG_DEC_1 */
        put1(b, SIG_ZOOM_SEG_DEC_1 + i, !end && !s->lane_takeover && i >= 8 - s->bar);
    for (int i = 1; i <= 15; i++)  /* a junction: the road straight on as a plain segment */
        put1(b, SIG_ZOOM_SEG_ANGLE_1 + i - 1,
             end ? 0 : i == s->segment ? SEGMENT_ARROW : s->junction && i == 8 ? SEGMENT_BASIC : 0);
    put1(b, SIG_ZOOM_SEG_MQ_RP, !end && s->segment != 0 && !s->junction);
    /* A fixed pictogram for an ordinary turn, or an exit drawn from the
     * segments for a roundabout. */
    put1(b, SIG_ZOOM_PICTO, end || s->segment ? 0 : s->picto);
    if (end) {
        unsigned char none = 0;
        put_signal(b, SIG_ZOOM_NOM, &none, 1);
    } else {
        put_signal(b, SIG_ZOOM_NOM, s->street, s->street_len);
    }
}

/* NavLaneMsg's signals: the lanes with the pop-up's distance and bar; the
 * exit and sign texts only with lane_text. end: no lanes, FIN_CONSIGNE 0. */
static void put_lane(struct dbus_buffer *b, const struct cluster_state *s, int end)
{
    put1(b, SIG_LANE_TYPE, TYPE_INFONAV_LANE);
    for (int i = 0; i < CLUSTER_LANES; i++)
        put1(b, SIG_LANE_GUID_1 + i, end ? CLUSTER_LANE_NONE : s->lanes[i]);
    put1(b, SIG_LANE_CARREFOUR, end ? 0 : s->lane_crossroad);
    put1(b, SIG_LANE_JUNCTION_VIEW, end ? 0 : s->lane_view);
    for (int i = 0; i < 8; i++)  /* as the zoom's bar */
        put1(b, SIG_LANE_SEG_DEC_1 + i, !end && i >= 8 - s->bar);
    put1(b, SIG_LANE_DISTANCE, end ? LANE_DISTANCE_INVALID : s->distance);
    put1(b, SIG_LANE_PICTO_BIFURCATION, end ? 0 : s->lane_picto);
    put1(b, SIG_LANE_FIN_CONSIGNE, end ? 0 : 1);
    /* TomTom's frame is 25 bytes: NOM_SORTIE is a fixed 16 (zeros when
     * there's no exit name). Sent as 1 byte, the frame was 10 bytes and the
     * MATT showed only a blank picture (bench, 2026-12-10/11). */
    unsigned char exit_name[CLUSTER_EXIT_TEXT], sign[CLUSTER_SIGN_TEXT];
    size_t sign_len = cluster_lane_text(!end && s->lane_text && s->street_len ? (const char *)s->street : "",
                                        !end && s->lane_text ? s->trip : "", exit_name, sign);
    put_signal(b, SIG_LANE_NOM_SORTIE, exit_name, sizeof exit_name);
    put_signal(b, SIG_LANE_PANNEAU, sign, sign_len);
}

void cluster_body(const struct cluster_state *s, int parts, struct dbus_buffer *body)
{
    memset(body, 0, sizeof *body);
    dbus_put_u32(body, 0);  /* the array's length, set at the end */
    dbus_pad(body, 8);
    size_t start = body->size;
    if (parts & CLUSTER_INFO) {
        put1(body, SIG_ETAT_NAV, s->active ? 1 : 0);
        put1(body, SIG_ETAT_CALCUL, 0);
        put1(body, SIG_NUM_PICTO_PRECONS, s->lane_takeover ? 63u : (unsigned)s->picto);
        put2(body, SIG_ALT, 0x3FFF);               /* invalid */
        put1(body, SIG_PICTO_DRAP_ARRIVEE, 0);
        put1(body, SIG_PICTO_HEURE_ARRIVEE, 0);
        put2(body, SIG_ARRIVEE, 0x3FFF);           /* invalid: Android Auto 1.5 doesn't say */
        put2(body, SIG_DISTANCE_PRECONS, s->lane_takeover ? 0x1FFFu : s->distance);
        put1(body, SIG_HEURE, 0x1F);               /* invalid */
        put1(body, SIG_MINUTE, 0x3F);              /* invalid */
    }
    if (parts & CLUSTER_STREET) {
        put1(body, SIG_NAV_NOMRUE_TYPE, TYPE_INFONAV_STREET);
        put1(body, SIG_NAV_NOMRUE_ZONE, s->active ? 1 : 0);
        put_signal(body, SIG_NAV_NOMRUE_NOM, s->street, s->street_len);
        /* Not ID_EXPORT_NAV2_NOMRUE (0x0A9, 999-1001): SensorFramework rejects the
         * whole call with them on this NAC ("One or more signals are not supported"). */
    }
    if (parts & (CLUSTER_ZOOM | CLUSTER_ZOOM_END))
        put_zoom(body, s, !(parts & CLUSTER_ZOOM));
    if (parts & (CLUSTER_LANE | CLUSTER_LANE_END))
        put_lane(body, s, !(parts & CLUSTER_LANE));
    dbus_set_u32(body, 0, (uint32_t)(body->size - start));
}

int cluster_enabled(const char *conf_path)
{
    FILE *f = conf_path && *conf_path ? fopen(conf_path, "r") : NULL;
    int on = 0;
    char line[256];
    if (!f)
        return 0;
    while (fgets(line, sizeof line, f)) {
        const char *p = line;
        while (*p == ' ' || *p == '\t')
            p++;
        if (strncmp(p, "CLUSTER", 7))
            continue;
        p += 7;
        while (*p == ' ' || *p == '\t')
            p++;
        if (*p++ != '=')
            continue;
        while (*p == ' ' || *p == '\t')
            p++;
        if (*p == '0' || *p == '1')
            on = *p == '1';
    }
    fclose(f);
    return on;
}

/* "KEY = value" of one settings line, or NULL: the value without its comment
 * (" #" or "\t#") and surrounding blanks, copied to value */
static const char *setting_value(const char *line, const char *key, char *value, size_t size)
{
    const char *p = line;
    size_t keylen = strlen(key);
    while (*p == ' ' || *p == '\t')
        p++;
    if (strncmp(p, key, keylen))
        return NULL;
    p += keylen;
    while (*p == ' ' || *p == '\t')
        p++;
    if (*p++ != '=')
        return NULL;
    while (*p == ' ' || *p == '\t')
        p++;
    size_t n = 0;
    while (p[n] && p[n] != '\n' && p[n] != '\r' &&
           !(p[n] == '#' && n > 0 && (p[n - 1] == ' ' || p[n - 1] == '\t')))
        n++;
    while (n > 0 && (p[n - 1] == ' ' || p[n - 1] == '\t'))
        n--;
    if (n >= size)
        n = size - 1;
    memcpy(value, p, n);
    value[n] = 0;
    return value;
}

/* KEY=0|1 (the last one wins; missing: 0) */
static int read_switch(const char *conf_path, const char *key, int missing)
{
    FILE *f = conf_path && *conf_path ? fopen(conf_path, "r") : NULL;
    char line[256], value[32];
    int on = missing;
    while (f && fgets(line, sizeof line, f))
        if (setting_value(line, key, value, sizeof value) && (value[0] == '0' || value[0] == '1'))
            on = value[0] == '1';
    if (f)
        fclose(f);
    return on;
}

int cluster_logging(const char *conf_path)
{
    return read_switch(conf_path, "LOG", 0);
}

int cluster_lane_texts(const char *conf_path)
{
    return read_switch(conf_path, "LANE_TEXT", 0);
}

int cluster_quiet_nav(const char *conf_path)
{
    return read_switch(conf_path, "QUIET_NAV", 1);
}

int cluster_lane_test(const char *conf_path)
{
    return read_switch(conf_path, "LANE_TEST", 0);
}

int cluster_picture_test(uint32_t elapsed, struct cluster_state *state)
{
    /* lanes that cluster_lane_crossroad() picks each picture for (1 and 2: exits) */
    static const char *const lanes[9] = {"4*,1,1", "1,1,5*", "1,5*", "4*,1", "4,1*,5", "4,1,5*", "4*,1,5", "4,1*", "1*,5"};
    unsigned step = elapsed / CLUSTER_PICTURE_MS;
    char name[16];
    if (step >= 18)
        return 0;
    memset(state, 0, sizeof *state);
    state->active = 1;
    state->distance = cluster_distance_code(300);
    state->lane_crossroad = (unsigned char)(step % 9 + 1);
    state->lane_count = cluster_lanes(lanes[step % 9], state->lanes);
    state->lane_picto = state->lane_crossroad == 1 ? 2 : state->lane_crossroad == 2 ? 1 : 0;
    state->zoom = ~0u;  /* one pop-up for all, no maneuver's */
    state->bar = 8;
    snprintf(name, sizeof name, "Picture %u", step % 9 + 1);
    state->street_len = cluster_street(name, state->street);
    strcpy(state->trip, name);
    return 1;
}

int cluster_offset(const char *conf_path)
{
    FILE *f = conf_path && *conf_path ? fopen(conf_path, "r") : NULL;
    char line[256], value[32];
    int offset = 0;
    while (f && fgets(line, sizeof line, f)) {
        if (!setting_value(line, "CLUSTER_OFFSET", value, sizeof value) || !value[0])
            continue;
        char *end;
        long v = strtol(value, &end, 10);
        if (*end == 0 && v >= 0 && v <= CLUSTER_OFFSET_MAX)
            offset = (int)v;
    }
    if (f)
        fclose(f);
    return offset;
}

void cluster_read_map(const char *conf_path, struct cluster_map *map)
{
    static const struct { const char *from, *to; } defaults[] = CLUSTER_DEFAULT_MAP;
    FILE *f = conf_path && *conf_path ? fopen(conf_path, "r") : NULL;
    char line[256], value[128];
    int seen_map = 0;
    memset(map, 0, sizeof *map);
    map->enabled = 1;
    while (f && fgets(line, sizeof line, f)) {
        if (setting_value(line, "STREET_MAP", value, sizeof value)) {
            if (value[0] == '0' || value[0] == '1')
                map->enabled = value[0] == '1';
        } else if (setting_value(line, "MAP", value, sizeof value)) {
            seen_map = 1;
            char *gt = strchr(value, '>');
            if (!gt || gt == value || map->count >= CLUSTER_MAP_MAX)
                continue;
            *gt = 0;
            if (strlen(value) >= CLUSTER_MAP_TEXT || strlen(gt + 1) >= CLUSTER_MAP_TEXT)
                continue;
            strcpy(map->entry[map->count].from, value);
            strcpy(map->entry[map->count].to, gt + 1);
            map->count++;
        }
    }
    if (f)
        fclose(f);
    if (!seen_map)
        for (size_t i = 0; i < sizeof defaults / sizeof defaults[0]; i++) {
            strcpy(map->entry[i].from, defaults[i].from);
            strcpy(map->entry[i].to, defaults[i].to);
            map->count++;
        }
}

void cluster_apply_map(const struct cluster_map *map, const char *in, char *out, size_t size)
{
    size_t n = 0;
    while (*in && n + 1 < size) {
        int hit = -1;
        if (map && map->enabled)
            for (int i = 0; i < map->count; i++)
                if (!strncmp(in, map->entry[i].from, strlen(map->entry[i].from))) {
                    hit = i;
                    break;
                }
        if (hit >= 0) {
            const char *to = map->entry[hit].to;
            size_t len = strlen(to);
            if (n + len >= size)
                break;
            memcpy(out + n, to, len);
            n += len;
            in += strlen(map->entry[hit].from);
        } else {
            out[n++] = *in++;
        }
    }
    out[n] = 0;
}

/* --- the sender ------------------------------------------------------------------ */

static const char *conf_file;
static const char *sink_file;
static struct dbus_bus peer = {.fd = -1};
static struct cluster_map map;

static uint32_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint32_t)(ts.tv_sec * 1000u + ts.tv_nsec / 1000000u);
}

/* Why the last connect or setSignals failed ("" after a success) */
static char last_error[320];

const char *cluster_last_error(void)
{
    return last_error;
}

static int connect_sensor(void)
{
    struct dbus_bus bus;
    struct dbus_message reply;
    char address[128], why[256];
    if (dbus_open(&bus) < 0) {
        snprintf(last_error, sizeof last_error, "can't connect to the system bus");
        return -1;
    }
    int rc = dbus_call_why(&bus, "com.contiautomotive.sensor", "/com/contiautomotive/sensor",
                           "com.contiautomotive.sensor.ISensorConnection", "getSockAddress", NULL, NULL,
                           &reply, why, sizeof why);
    dbus_close(&bus);
    if (rc < 0) {
        snprintf(last_error, sizeof last_error, "getSockAddress: %s", why);
        return -1;
    }
    const char *a = dbus_string(&reply.body);
    snprintf(address, sizeof address, "%s", a && !reply.body.bad ? a : "");
    dbus_free(&reply);
    if (dbus_open_peer(&peer, address) < 0) {
        snprintf(last_error, sizeof last_error, "can't connect to SensorFramework at \"%s\"", address);
        return -1;
    }
    return 0;
}

/* One setSignals call; on a failed connection, connects again once */
static int send_signals(const struct dbus_buffer *body)
{
    char why[256], first[320] = "";
    for (int attempt = 0; attempt < 2; attempt++) {
        if (peer.fd < 0 && connect_sensor() < 0) {
            if (!attempt)
                snprintf(first, sizeof first, "%s", last_error);
            continue;
        }
        if (dbus_call_why(&peer, NULL, "/com/contiautomotive/sensorserver",
                          "com.contiautomotive.sensor.ISensorServer", "setSignals", "a(iiay)", body, NULL,
                          why, sizeof why) == 0) {
            last_error[0] = 0;
            return 0;
        }
        snprintf(last_error, sizeof last_error, "setSignals: %s", why);
        if (!attempt)
            snprintf(first, sizeof first, "%s", last_error);
        dbus_close(&peer);
    }
    if (first[0] && strcmp(first, last_error)) {  /* both attempts, when they differ */
        char both[sizeof last_error];
        snprintf(both, sizeof both, "%.150s; again: %.150s", first, last_error);
        snprintf(last_error, sizeof last_error, "%s", both);
    }
    return -1;
}

/* Testing (nac-clustertest): one media frame at the offset given (not the
 * CLUSTER_OFFSET setting), with the title and artist given. */
int cluster_test_raw(const char *spec)
{
    g_sig_offset = 0;
    struct dbus_buffer body;
    memset(&body, 0, sizeof body);
    dbus_put_u32(&body, 0);
    dbus_pad(&body, 8);
    size_t start = body.size;
    const char *p = spec;
    while (*p) {
        char *end;
        long id = strtol(p, &end, 10);
        if (end == p || *end != '=' || id < 0 || id > 65535) {
            snprintf(last_error, sizeof last_error, "bad --sig \"%s\": want ID=HEX[,ID=HEX...]", spec);
            return -1;
        }
        p = end + 1;
        unsigned char v[64];
        size_t n = 0;
        while (isxdigit((unsigned char)p[0]) && isxdigit((unsigned char)p[1]) && n < sizeof v) {
            char h[3] = {p[0], p[1], 0};
            v[n++] = (unsigned char)strtoul(h, NULL, 16);
            p += 2;
        }
        if (!n || (*p && *p != ',')) {
            snprintf(last_error, sizeof last_error, "bad value in --sig \"%s\"", spec);
            return -1;
        }
        put_signal(&body, (int)id, v, n);
        if (*p == ',')
            p++;
    }
    dbus_set_u32(&body, 0, (uint32_t)(body.size - start));
    if (body.bad) {
        snprintf(last_error, sizeof last_error, "the frame doesn't fit in a request");
        return -1;
    }
    return send_signals(&body);
}

int cluster_test_inject(int offset, const char *song, const char *artist)
{
    g_sig_offset = offset;
    unsigned char text[CLUSTER_MEDIA_TEXT];
    size_t len = cluster_media_text(song, artist, text);
    struct dbus_buffer body;
    cluster_media_body(text, len, &body);
    if (body.bad) {
        snprintf(last_error, sizeof last_error, "the frame doesn't fit in a request");
        return -1;
    }
    return send_signals(&body);  /* connects first */
}

static int g_test_crossroad, g_test_view, g_test_picto, g_test_takeover, g_test_lane_text;

void cluster_test_lane_text(int on)
{
    g_test_lane_text = on;
}

void cluster_test_lane_view(int crossroad, int view, int picto, int takeover)
{
    g_test_takeover = takeover;
    g_test_crossroad = crossroad;
    g_test_view = view;
    g_test_picto = picto;
}

int cluster_test_nav(int offset, int picto, int meters, const char *street, int bar, int junction,
                     const char *lanes)
{
    g_sig_offset = offset;
    struct cluster_state s;
    memset(&s, 0, sizeof s);
    s.active = picto >= 0;
    s.picto = picto >= 0 ? picto : 0;
    s.distance = s.active ? cluster_distance_code(meters) : DISTANCE_UNKNOWN;
    s.street_len = cluster_street(s.active ? street : "", s.street);
    s.lane_count = cluster_lanes(lanes, s.lanes);
    s.lane_text = g_test_lane_text;
    if (g_test_lane_text)
        cluster_trip_text(1500, "13:55", s.trip);
    s.lane_crossroad = (unsigned char)(g_test_crossroad & 15);
    s.lane_view = (unsigned char)(g_test_view & 15);
    s.lane_picto = (unsigned char)(g_test_picto & 3);
    if (!s.lane_count && (s.lane_view || s.lane_crossroad || s.lane_picto))
        s.lane_count = 1;  /* the junction view without lanes */
    s.lane_takeover = s.active && s.lane_count && g_test_takeover;
    /* separate calls, as the sender makes them: the street, zoom or lanes go out only alone */
    int parts[4] = {CLUSTER_INFO, CLUSTER_STREET, 0, 0}, n = 2;
    if (!s.active) {
        parts[1] = CLUSTER_ZOOM_END;
        parts[2] = CLUSTER_LANE_END;
        parts[3] = CLUSTER_STREET;
        n = 4;
    } else if (bar >= 0) {
        s.zoom = 1;
        s.bar = bar > 8 ? 8 : bar;
        if (junction > 0 && junction <= 15) {
            s.segment = junction;
            s.junction = 1;
        }
        parts[1] = CLUSTER_ZOOM;
    }
    if (s.active && s.lane_count)
        parts[n++] = CLUSTER_LANE;
    for (int i = 0; i < n; i++) {
        struct dbus_buffer body;
        cluster_body(&s, parts[i], &body);
        if (body.bad) {
            snprintf(last_error, sizeof last_error, "the frame doesn't fit in a request");
            return -1;
        }
        if (send_signals(&body) != 0)
            return -1;
    }
    return 0;
}

/* Tests: the call as a text line, "setSignals <id>:<hex>,<hex> ..." */
static int write_sink(const struct dbus_buffer *body)
{
    FILE *f = fopen(sink_file, "a");
    if (!f)
        return -1;
    fprintf(f, "setSignals");
    struct rd r = {.d = body->data, .n = body->size};
    struct rd array = dbus_array(&r, 8);
    while (!array.bad && array.i < array.n) {
        dbus_align(&array, 8);
        uint32_t id = dbus_u32(&array);
        dbus_u32(&array);
        size_t count = 0;
        const unsigned char *v = dbus_bytes(&array, &count);
        if (array.bad)
            break;
        fprintf(f, " %u:", (unsigned)id);
        for (size_t i = 0; i < count; i++)
            fprintf(f, "%s%02x", i ? "," : "", v[i]);
    }
    fprintf(f, "\n");
    fclose(f);
    return 0;
}

static int same_street(const struct cluster_state *a, const struct cluster_state *b)
{
    return a->street_len == b->street_len && !memcmp(a->street, b->street, a->street_len);
}

/* One setSignals call, or the sink line; 0 when it went */
static int send_body(const struct cluster_state *s, int parts)
{
    struct dbus_buffer body;
    cluster_body(s, parts, &body);
    return body.bad ? -1 : sink_file ? write_sink(&body) : send_signals(&body);
}

/* Android Auto's track on the MATT: the media layout of 0x328 while Android
 * Auto is the source, each time the text changes. Away from Android Auto the
 * NAC's own export has the MATT, and the next time back is sent again. */
static void media_step(int enabled, int resend, uint32_t now)
{
    static int shown, failing, fails;
    static unsigned char last[CLUSTER_MEDIA_TEXT];
    static size_t last_len;
    static uint32_t retry_at;
    struct media_now m;
    if (resend) {  /* the offset changed: send again now, at the new IDs */
        shown = fails = 0;
        retry_at = now;
    }
    media_now(&m);
    if (!enabled || !m.android_auto) {
        if (shown)
            fprintf(stderr, "cluster: track no longer sent (%s)\n", enabled ? "another source" : "off");
        shown = failing = 0;
        return;
    }
    char song[MEDIA_TEXT], artist[MEDIA_TEXT];
    cluster_apply_map(&map, m.song, song, sizeof song);
    cluster_apply_map(&map, m.artist, artist, sizeof artist);
    unsigned char text[CLUSTER_MEDIA_TEXT];
    size_t n = cluster_media_text(song, artist, text);
    if ((shown && n == last_len && !memcmp(text, last, n)) || (int32_t)(now - retry_at) < 0)
        return;
    struct dbus_buffer body;
    cluster_media_body(text, n, &body);
    if (body.bad || (sink_file ? write_sink(&body) : send_signals(&body)) < 0) {
        if (!failing)
            fprintf(stderr, "cluster: setSignals failed for the track (%s)\n", last_error);
        failing = 1;
        if (++fails >= 5) {  /* unknown catalogue: stop churning sockets, keep nav working */
            if (fails == 5)
                fprintf(stderr, "cluster: the track is not accepted on this firmware's CAN "
                                "catalogue; backing off (nav is unaffected). See SENSOR_INJECT_44.md\n");
            retry_at = now + 60000;
            return;
        }
        retry_at = now + 2000;
        return;
    }
    if (!shown || failing)
        fprintf(stderr, "cluster: Android Auto's track on the MATT\n");
    memcpy(last, text, n);
    last_len = n;
    shown = 1;
    failing = 0;
    fails = 0;
}

/* navmute_set(); with the tests' sink only a line in it */
static int quiet_nav(int on, const char **why)
{
    static int sink_state;
    if (!sink_file)
        return navmute_set(on, why);
    *why = "";
    if (sink_state == on)
        return 1;
    sink_state = on;
    FILE *f = fopen(sink_file, "a");
    if (f) {
        fprintf(f, "navmute %d\n", on);
        fclose(f);
    }
    return 2;
}

static void *sender_thread(void *arg)
{
    (void)arg;
    struct cluster_state last_info = {0}, last_detail = {0}, last_lane = {0}, want;
    struct cluster_popup popup = {0};
    unsigned logged_zoom = 0;
    int logging = 0, lane_text = 0, lane_test = 0, testing = 0;
    int info_valid = 0, detail_valid = 0, lane_shown = 0, enabled = -1, failing = 0;
    uint32_t retry_at = 0, repeat_at = 0, test_at = 0, quiet_at = 0;
    int quiet_wanted = 1, quiet = -1;  /* quiet: -1 not tried in this guidance, 0 it can't be done, 1 muted */
    int confirm = 0;
    const char *why = "";
    struct stat seen = {0};
    if (!sink_file && navmute_set(0, NULL) == 2)
        fprintf(stderr, "cluster: the NAC's own navigation was still muted, unmuted\n");
    for (;;) {
        /* faster while the bar counts down: at 50 km/h a segment is 0.45 s */
        usleep(last_detail.zoom && (lane_shown ? last_lane.bar : last_detail.bar) < 8 ? 150 * 1000 : 500 * 1000);
        uint32_t now = now_ms();

        struct stat st;
        int resend = 0;
        if (stat(conf_file, &st) != 0)
            memset(&st, 0, sizeof st);
        if (enabled < 0 || st.st_mtime != seen.st_mtime || st.st_size != seen.st_size || st.st_ino != seen.st_ino) {
            int on = cluster_enabled(conf_file);
            if (on != enabled)
                fprintf(stderr, "cluster: %s (%s)\n", on ? "on" : "off", conf_file);
            int offset = cluster_offset(conf_file);
            if (enabled < 0 || offset != g_sig_offset) {
                fprintf(stderr, "cluster: signal ID offset +%d (CLUSTER_OFFSET)\n", offset);
                g_sig_offset = offset;
                resend = enabled >= 0;
                info_valid = detail_valid = failing = 0;  /* the frames again, at the new IDs */
                if (lane_shown)
                    last_lane.distance = ~0u;  /* the lanes too */
            }
            int test = cluster_lane_test(conf_file);
            if (test != lane_test) {
                testing = test && enabled >= 0;  /* switched on now, not found on at the start */
                test_at = now;
                lane_test = test;
            }
            enabled = on;
            cluster_read_map(conf_file, &map);
            logging = cluster_logging(conf_file);
            lane_text = cluster_lane_texts(conf_file);
            quiet_wanted = cluster_quiet_nav(conf_file);
            seen = st;
        }
        media_step(enabled, resend, now);

        struct nav_state nav;
        char road[sizeof nav.road];
        nav_snapshot(&nav, now);
        if (!enabled)
            nav.active = 0;
        cluster_state_from(&nav, &want);
        cluster_popup_update(&popup, &nav, now, &want);
        if (want.zoom != logged_zoom) {
            if (logging)
                log_popup(&popup, &nav, &want, logged_zoom, now);
            logged_zoom = want.zoom;
        }
        if (want.active) {
            cluster_apply_map(&map, nav.road, road, sizeof road);
            want.street_len = cluster_street(road, want.street);
            cluster_trip_text(nav.dest_meters, nav.eta, want.trip);
            testing = 0;  /* real directions come first */
        }
        if (testing && (!enabled || !cluster_picture_test(now - test_at, &want)))
            testing = 0;
        int over = !want.active && !last_info.active && !last_detail.active && !lane_shown;
        if (quiet == 1 && (over || !quiet_wanted)) {
            quiet_nav(0, &why);
            fprintf(stderr, "cluster: the NAC's own navigation may write to the displays again\n");
        }
        if (over || !quiet_wanted)
            quiet = -1;
        if (over)
            continue;  /* not ours: leave the frames to the NAC's own navigation */
        if (want.active && quiet_wanted && (quiet < 0 || now - quiet_at >= QUIET_CHECK_MS)) {
            int got = quiet_nav(1, &why);
            if (got == 2) {
                fprintf(stderr, "cluster: the NAC's own navigation is kept off the displays\n");
                confirm = 1;  /* it may have been sending just then: ours once more */
                repeat_at = now;
            } else if (!got && quiet) {
                fprintf(stderr, "cluster: the NAC's own navigation can't be kept off the displays: %s\n", why);
            }
            quiet = got > 0;
            quiet_at = now;
        }

        /* The lanes (Android Auto 1.6) go with the pop-up, in a call of their
         * own. While they show, as TomTom: 0x169 without arrow and distance,
         * the bar only in the lanes (ANDROID_AUTO.md, "Lanes on the MATT") */
        int want_lane = CLUSTER_SEND_LANES && want.zoom && want.lane_count > 0;
        want.lane_takeover = (unsigned char)want_lane;
        want.lane_text = lane_text || testing;
        int lane = want_lane ? !lane_shown || memcmp(want.lanes, last_lane.lanes, sizeof want.lanes) ||
                                   want.distance != last_lane.distance || want.bar != last_lane.bar ||
                                   want.zoom != last_lane.zoom || want.lane_crossroad != last_lane.lane_crossroad ||
                                   want.lane_picto != last_lane.lane_picto ||
                                   want.lane_text != last_lane.lane_text ||
                                   (want.lane_text && (!same_street(&want, &last_lane) ||
                                                       strcmp(want.trip, last_lane.trip)))
                             : lane_shown;

        int info = !info_valid || want.active != last_info.active || want.picto != last_info.picto ||
                   want.distance != last_info.distance || want.lane_takeover != last_info.lane_takeover;
        int detail = !detail_valid || want.active != last_detail.active || want.zoom != last_detail.zoom ||
                     !same_street(&want, &last_detail) ||
                     (want.zoom && (want.distance != last_detail.distance ||
                                    want.picto != last_detail.picto || want.segment != last_detail.segment ||
                                    want.bar != last_detail.bar ||
                                    want.lane_takeover != last_detail.lane_takeover));
        /* While the lanes show, only their frame, as TomTom: a zoom takes their
         * place on the MATT until the next lane frame (Kobanyai ut, 2026-12-16) */
        if (want_lane && lane_shown && detail_valid && want.zoom == last_detail.zoom)
            detail = 0;
        if (want.active && (quiet != 1 || confirm) && now - repeat_at >= (want.zoom ? POPUP_REPEAT_MS : GUIDANCE_REPEAT_MS)) {
            info = 1;
            *(want_lane ? &lane : &detail) = 1;
        }
        if ((!info && !detail && !lane) || (failing && (int32_t)(now - retry_at) < 0))
            continue;

        /* Two calls, never one: with the 0x169 signals in the same call, SensorFramework
         * accepts the street name but never sends the multi-frame 0x229 (bench,
         * 2026-11-30); on its own it goes out. */
        /* NOMRUE carries the street between prompts. A ZOOM with FIN_CONSIGNE
         * = 0 dismisses the detailed instruction before returning to NOMRUE
         * or showing a different maneuver. */
        int ok = 1, was_guiding = last_info.active;
        if (info && (detail || lane)) {
            confirm = confirm && now == repeat_at;
            repeat_at = now;
        }
        if (info) {
            if (send_body(&want, CLUSTER_INFO) < 0) {
                ok = 0;
            } else {
                last_info = want;
                info_valid = 1;
            }
        }
        if (ok && last_detail.zoom && want.zoom != last_detail.zoom) {
            if (send_body(&want, CLUSTER_ZOOM_END) < 0) {
                ok = 0;
            } else {
                last_detail.zoom = 0;
                detail_valid = 0;
            }
        }
        if (detail && ok) {
            if (send_body(&want, want.zoom ? CLUSTER_ZOOM : CLUSTER_STREET) < 0) {
                ok = 0;
            } else {
                last_detail = want;
                detail_valid = 1;
            }
        }
        if (lane && ok) {
            if (send_body(&want, want_lane ? CLUSTER_LANE : CLUSTER_LANE_END) < 0) {
                ok = 0;
            } else {
                if (want_lane != lane_shown)
                    fprintf(stderr, "cluster: t=%u lanes %s\n", (unsigned)now, want_lane ? "shown" : "ended");
                last_lane = want;
                lane_shown = want_lane;
            }
        }
        if (!ok) {
            if (!failing)
                fprintf(stderr, "cluster: setSignals failed, retrying every 2 s (%s)\n", last_error);
            failing = 1;
            retry_at = now + 2000;
            continue;
        }
        if (failing || last_info.active != was_guiding)
            fprintf(stderr, "cluster: guidance %s\n", last_info.active ? "shown" : "ended");
        failing = 0;
    }
    return NULL;
}

void cluster_start(const char *conf_path, const char *sink_path)
{
    if (!conf_path || !*conf_path)
        return;
    conf_file = conf_path;
    sink_file = sink_path && *sink_path ? sink_path : NULL;
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    pthread_attr_setstacksize(&attr, 64 * 1024);
    pthread_t t;
    if (pthread_create(&t, &attr, sender_thread, NULL) != 0)
        fprintf(stderr, "cluster: no thread\n");
    pthread_attr_destroy(&attr);
}
