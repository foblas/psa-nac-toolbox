#include "navpb.h"

#include <string.h>

/* ---- a minimal protobuf reader ------------------------------------------ */

struct pb {
    const unsigned char *p, *end;
};

enum { WT_VARINT = 0, WT_I64 = 1, WT_LEN = 2, WT_I32 = 5 };

static int varint(struct pb *b, unsigned long long *v)
{
    *v = 0;
    for (int shift = 0; shift < 64 && b->p < b->end; shift += 7) {
        unsigned char c = *b->p++;
        *v |= (unsigned long long)(c & 0x7f) << shift;
        if (!(c & 0x80))
            return 1;
    }
    return 0;
}

/* The next field: its number and wire type; for WT_LEN, sub holds its bytes,
 * for WT_VARINT, v its value. 0 at the end or on malformed input. */
static int next(struct pb *b, int *field, int *type, unsigned long long *v, struct pb *sub)
{
    unsigned long long key;
    if (b->p >= b->end || !varint(b, &key))
        return 0;
    *field = (int)(key >> 3);
    *type = (int)(key & 7);
    switch (*type) {
    case WT_VARINT:
        return varint(b, v);
    case WT_I64:
        if (b->end - b->p < 8)
            return 0;
        b->p += 8;
        return 1;
    case WT_I32:
        if (b->end - b->p < 4)
            return 0;
        b->p += 4;
        return 1;
    case WT_LEN:
        if (!varint(b, v) || *v > (unsigned long long)(b->end - b->p))
            return 0;
        sub->p = b->p;
        sub->end = b->p + *v;
        b->p += *v;
        return 1;
    default:
        return 0;
    }
}

static void copy_text(const struct pb *s, char *out, int size)
{
    int n = (int)(s->end - s->p);
    if (n > size - 1) {
        n = size - 1;
        while (n > 0 && (s->p[n] & 0xc0) == 0x80)  /* don't cut a UTF-8 character */
            n--;
    }
    memcpy(out, s->p, (size_t)n);
    out[n] = 0;
    for (int i = 0; i < n; i++)  /* no control characters in what goes out as JSON */
        if ((unsigned char)out[i] < 0x20)
            out[i] = ' ';
}

/* The first field number f of type WT_LEN in m */
static int find_len(struct pb m, int f, struct pb *out)
{
    int field, type;
    unsigned long long v;
    struct pb sub;
    while (next(&m, &field, &type, &v, &sub))
        if (field == f && type == WT_LEN) {
            *out = sub;
            return 1;
        }
    return 0;
}

/* ---- 0x8006 --------------------------------------------------------------- */

static void maneuver(struct pb m, struct navpb_step *out)
{
    int field, type;
    unsigned long long v;
    struct pb sub;
    out->maneuver = 0;  /* proto3 leaves out UNKNOWN */
    while (next(&m, &field, &type, &v, &sub)) {
        if (type != WT_VARINT)
            continue;
        if (field == 1)
            out->maneuver = v <= 1000 ? (int)v : -1;
        else if (field == 2)
            out->number = v <= 1000 ? (int)v : 0;
        else if (field == 3)
            out->angle = v <= 3600 ? (int)v : 0;
    }
}

/* One lane as text at out->lanes; 0 when it didn't fit */
static int lane(struct pb m, struct navpb_step *out)
{
    char text[NAVPB_LANES_MAX];
    int n = 0, field, type;
    unsigned long long v;
    struct pb dir;
    while (next(&m, &field, &type, &v, &dir)) {
        if (field != 1 || type != WT_LEN)
            continue;
        int shape = 0, recommended = 0, f2, t2;
        struct pb ignored;
        while (next(&dir, &f2, &t2, &v, &ignored)) {
            if (t2 != WT_VARINT)
                continue;
            if (f2 == 1)
                shape = v <= 9 ? (int)v : 0;
            else if (f2 == 2)
                recommended = v != 0;
        }
        if (n + 4 > (int)sizeof text)
            return 0;
        if (n)
            text[n++] = '+';
        text[n++] = (char)('0' + shape);
        if (recommended)
            text[n++] = '*';
    }
    if (!n)
        text[n++] = '0';  /* a lane without directions: unknown */
    int used = (int)strlen(out->lanes);
    if (used + n + 2 > NAVPB_LANES_MAX)
        return 0;
    if (used)
        out->lanes[used++] = ',';
    memcpy(out->lanes + used, text, (size_t)n);
    out->lanes[used + n] = 0;
    out->lane_count++;
    return 1;
}

static void step(struct pb m, struct navpb_step *out)
{
    int field, type, full = 0;
    unsigned long long v;
    struct pb sub, text;
    char instruction[NAVPB_ROAD_MAX] = "";
    while (next(&m, &field, &type, &v, &sub)) {
        if (type != WT_LEN)
            continue;
        if (field == 1)
            maneuver(sub, out);
        else if (field == 2 && find_len(sub, 1, &text))
            copy_text(&text, instruction, sizeof instruction);
        else if (field == 3 && !full)
            full = !lane(sub, out);
        else if (field == 4 && !out->road[0] && find_len(sub, 1, &text))
            copy_text(&text, out->road, sizeof out->road);
    }
    if (!out->road[0])
        strcpy(out->road, instruction);
}

int navpb_notification(const unsigned char *p, int len, struct navpb_step *out)
{
    struct pb m = {p, p + (len > 0 ? len : 0)}, s;
    memset(out, 0, sizeof *out);
    out->maneuver = -1;
    if (!p || !find_len(m, 1, &s))
        return 0;
    step(s, out);
    return 1;
}

/* ---- 0x8007 --------------------------------------------------------------- */

/* "70", "1.5", "0,5" -> x 1000; -1 without a number */
static int display_e3(const char *t)
{
    long whole = 0, frac = 0, scale = 1000;
    int digits = 0, point = 0;
    for (; *t; t++) {
        if (*t >= '0' && *t <= '9') {
            digits++;
            if (!point) {
                if (whole < 10000000)
                    whole = whole * 10 + (*t - '0');
            } else if (scale > 1) {
                scale /= 10;
                frac += (*t - '0') * scale;
            }
        } else if ((*t == '.' || *t == ',') && digits && !point) {
            point = 1;
        } else if (digits) {
            break;
        }
    }
    return digits ? (int)(whole * 1000 + frac) : -1;
}

/* NavigationTurnDistance: value (metres), display text, unit */
static void turn_distance(struct pb m, int *meters, int *display, int *unit)
{
    int field, type;
    unsigned long long v;
    struct pb sub;
    char text[NAVPB_TEXT_MAX];
    *meters = 0;
    if (display)
        *display = -1;
    if (unit)
        *unit = 0;
    while (next(&m, &field, &type, &v, &sub)) {
        if (field == 1 && type == WT_VARINT)
            *meters = v <= 100000000 ? (int)v : 100000000;
        else if (field == 2 && type == WT_LEN && display) {
            copy_text(&sub, text, sizeof text);
            *display = display_e3(text);
        } else if (field == 3 && type == WT_VARINT && unit)
            *unit = v <= 100 ? (int)v : 0;
    }
}

int navpb_distance(const unsigned char *p, int len, struct navpb_distance *out)
{
    struct pb m = {p, p + (len > 0 ? len : 0)}, sub;
    int field, type, have = 0, have_dest = 0;
    unsigned long long v;
    memset(out, 0, sizeof *out);
    out->display_e3 = -1;
    out->dest_meters = out->dest_seconds = -1;
    if (!p)
        return 0;
    while (next(&m, &field, &type, &v, &sub)) {
        if (type != WT_LEN)
            continue;
        if (field == 1 && !have) {
            int f2, t2;
            struct pb s2;
            have = 1;
            while (next(&sub, &f2, &t2, &v, &s2)) {
                if (f2 == 1 && t2 == WT_LEN)
                    turn_distance(s2, &out->meters, &out->display_e3, &out->unit);
                else if (f2 == 2 && t2 == WT_VARINT)
                    out->seconds = v <= 10000000 ? (int)v : 10000000;
            }
        } else if (field == 2 && !have_dest) {
            int f2, t2;
            struct pb s2;
            have_dest = 1;
            while (next(&sub, &f2, &t2, &v, &s2)) {
                if (f2 == 1 && t2 == WT_LEN)
                    turn_distance(s2, &out->dest_meters, NULL, NULL);
                else if (f2 == 2 && t2 == WT_LEN)
                    copy_text(&s2, out->eta, sizeof out->eta);
                else if (f2 == 3 && t2 == WT_VARINT)
                    out->dest_seconds = v <= 10000000 ? (int)v : 10000000;
            }
        }
    }
    return have;
}

int navpb_status(const unsigned char *p, int len)
{
    struct pb m = {p, p && len > 0 ? p + len : p}, s;
    int field, type, status = -1;
    unsigned long long v;
    while (next(&m, &field, &type, &v, &s))
        if (field == 1 && type == WT_VARINT)
            status = v <= 1000 ? (int)v : 1000;
    return status;
}

/* ---- 1.6 maneuver -> 1.5 event and side ------------------------------------ */

enum { LEFT = 1, RIGHT = 2, UNSPECIFIED = 3 };
/* 0x8004 NextTurnEnum */
enum {
    EV_UNKNOWN = 0, EV_DEPART = 1, EV_NAME_CHANGE = 2, EV_SLIGHT_TURN = 3, EV_TURN = 4,
    EV_SHARP_TURN = 5, EV_U_TURN = 6, EV_ON_RAMP = 7, EV_OFF_RAMP = 8, EV_FORK = 9, EV_MERGE = 10,
    EV_ROUNDABOUT_ENTER = 11, EV_ROUNDABOUT_EXIT = 12, EV_ROUNDABOUT_ENTER_AND_EXIT = 13,
    EV_STRAIGHT = 14, EV_FERRY_BOAT = 16, EV_FERRY_TRAIN = 17, EV_DESTINATION = 19,
};

void navpb_old_event(int m, int *event, int *side)
{
    int e = EV_UNKNOWN, s = UNSPECIFIED;
    if (m >= 3 && m <= 28) {
        /* left/right pairs, odd = left; 3/4 keep (as a fork), 5-12 turns,
         * 13-20 on-ramps, 21-24 off-ramps, 25/26 forks, 27/28 merges */
        s = m % 2 ? LEFT : RIGHT;
        e = m <= 4 ? EV_FORK : m <= 6 ? EV_SLIGHT_TURN : m <= 8 ? EV_TURN : m <= 10 ? EV_SHARP_TURN
            : m <= 12 ? EV_U_TURN : m <= 20 ? EV_ON_RAMP : m <= 24 ? EV_OFF_RAMP : m <= 26 ? EV_FORK : EV_MERGE;
    } else {
        /* Roundabouts: clockwise (left-hand traffic) is side 1, as 1.5 sent it */
        switch (m) {
        case 1: e = EV_DEPART; break;
        case 2: e = EV_NAME_CHANGE; break;
        case 29: e = EV_MERGE; break;
        case 32: case 33: e = EV_ROUNDABOUT_ENTER_AND_EXIT; s = LEFT; break;
        case 34: case 35: e = EV_ROUNDABOUT_ENTER_AND_EXIT; s = RIGHT; break;
        case 36: e = EV_STRAIGHT; break;
        case 37: case 47: case 48: e = EV_FERRY_BOAT; s = m == 47 ? LEFT : m == 48 ? RIGHT : UNSPECIFIED; break;
        case 38: case 49: case 50: e = EV_FERRY_TRAIN; s = m == 49 ? LEFT : m == 50 ? RIGHT : UNSPECIFIED; break;
        case 39: case 40: case 41: case 42:
            e = EV_DESTINATION; s = m == 41 ? LEFT : m == 42 ? RIGHT : UNSPECIFIED; break;
        case 43: e = EV_ROUNDABOUT_ENTER; s = LEFT; break;
        case 44: e = EV_ROUNDABOUT_EXIT; s = LEFT; break;
        case 45: e = EV_ROUNDABOUT_ENTER; s = RIGHT; break;
        case 46: e = EV_ROUNDABOUT_EXIT; s = RIGHT; break;
        default: break;
        }
    }
    *event = e;
    *side = s;
}
