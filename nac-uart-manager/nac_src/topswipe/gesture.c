/* nac-topswipe: settings file and gesture logic (no device I/O). */
#include "gesture.h"

#include <ctype.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

void ts_config_defaults(struct ts_config *c)
{
    c->enabled = 1;
    c->zone_x0 = 0;
    c->zone_x1 = 1700; /* the clock at the top right is left alone */
    c->zone_y0 = 0;
    c->zone_y1 = 85;   /* the top bar */
    c->axis = 'x';
    c->invert = 0;
    c->step_px = 80;
    c->deadzone_px = 20;
    c->max_steps = 3;
    c->method = TS_METHOD_KNOB;
    c->sink = 1;
    c->feedback = 1;
}

static char *trim(char *s)
{
    char *e;
    while (isspace((unsigned char)*s))
        s++;
    e = s + strlen(s);
    while (e > s && isspace((unsigned char)e[-1]))
        *--e = '\0';
    /* optional quotes, as a shell would write them */
    if (e - s >= 2 && (*s == '"' || *s == '\'') && e[-1] == *s) {
        e[-1] = '\0';
        s++;
    }
    return s;
}

static int parse_int(const char *v, int lo, int hi, int *out)
{
    char *end;
    long n;
    if (!*v)
        return -1;
    n = strtol(v, &end, 10);
    if (*end || n < lo || n > hi)
        return -1;
    *out = (int)n;
    return 0;
}

struct key_def {
    const char *name;
    int lo, hi;
    size_t offset;
};

#define FIELD(f) offsetof(struct ts_config, f)

static const struct key_def int_keys[] = {
    {"ENABLED", 0, 1, FIELD(enabled)},
    {"ZONE_X0", 0, SCREEN_W - 1, FIELD(zone_x0)},
    {"ZONE_X1", 1, SCREEN_W, FIELD(zone_x1)},
    {"ZONE_Y0", 0, SCREEN_H - 1, FIELD(zone_y0)},
    {"ZONE_Y1", 1, SCREEN_H, FIELD(zone_y1)},
    {"INVERT", 0, 1, FIELD(invert)},
    {"STEP_PX", 5, 1000, FIELD(step_px)},
    {"DEADZONE_PX", 0, 500, FIELD(deadzone_px)},
    {"MAX_STEPS", 1, 20, FIELD(max_steps)},
    {"SINK", 1, 65535, FIELD(sink)},
    {"FEEDBACK", 0, 1, FIELD(feedback)},
};

int ts_config_load(struct ts_config *c, const char *path, ts_warn_fn warn)
{
    FILE *f = fopen(path, "r");
    char line[256];
    int lineno = 0;
    struct ts_config next = *c;

    if (!f)
        return -1;
    while (fgets(line, sizeof line, f)) {
        char *hash, *eq, *key, *val;
        size_t i;
        int done = 0;

        lineno++;
        hash = strchr(line, '#');
        if (hash)
            *hash = '\0';
        key = trim(line);
        if (!*key)
            continue;
        eq = strchr(key, '=');
        if (!eq) {
            warn("%s:%d: not KEY=value, ignored", path, lineno);
            continue;
        }
        *eq = '\0';
        key = trim(key);
        val = trim(eq + 1);

        if (strcmp(key, "AXIS") == 0) {
            if ((val[0] == 'x' || val[0] == 'y') && val[1] == '\0')
                next.axis = val[0];
            else
                warn("%s:%d: AXIS must be x or y, keeping %c", path, lineno, next.axis);
            continue;
        }
        if (strcmp(key, "METHOD") == 0) {
            if (strcmp(val, "knob") == 0)
                next.method = TS_METHOD_KNOB;
            else if (strcmp(val, "dbus") == 0)
                next.method = TS_METHOD_DBUS;
            else
                warn("%s:%d: METHOD must be knob or dbus, keeping %s", path, lineno,
                     next.method == TS_METHOD_DBUS ? "dbus" : "knob");
            continue;
        }
        for (i = 0; i < sizeof int_keys / sizeof int_keys[0]; i++) {
            const struct key_def *k = &int_keys[i];
            int *field = (int *)((char *)&next + k->offset);
            if (strcmp(key, k->name) != 0)
                continue;
            if (parse_int(val, k->lo, k->hi, field) != 0)
                warn("%s:%d: %s must be %d..%d, keeping %d", path, lineno, k->name, k->lo, k->hi, *field);
            done = 1;
            break;
        }
        if (!done)
            warn("%s:%d: unknown setting %s, ignored", path, lineno, key);
    }
    fclose(f);

    /* a zone has to be a real rectangle; otherwise keep the old one */
    if (next.zone_x0 >= next.zone_x1 || next.zone_y0 >= next.zone_y1) {
        warn("%s: zone %d..%d x %d..%d is empty, keeping %d..%d x %d..%d", path,
             next.zone_x0, next.zone_x1, next.zone_y0, next.zone_y1,
             c->zone_x0, c->zone_x1, c->zone_y0, c->zone_y1);
        next.zone_x0 = c->zone_x0;
        next.zone_x1 = c->zone_x1;
        next.zone_y0 = c->zone_y0;
        next.zone_y1 = c->zone_y1;
    }
    *c = next;
    return 0;
}

void ts_config_describe(const struct ts_config *c, char *buf, int len)
{
    snprintf(buf, (size_t)len,
             "enabled=%d zone x %d..%d y %d..%d axis=%c invert=%d step=%dpx deadzone=%dpx max_steps=%d method=%s sink=%d feedback=%d",
             c->enabled, c->zone_x0, c->zone_x1, c->zone_y0, c->zone_y1, c->axis, c->invert,
             c->step_px, c->deadzone_px, c->max_steps,
             c->method == TS_METHOD_DBUS ? "dbus" : "knob", c->sink, c->feedback);
}

int ts_gesture_frame(struct ts_gesture *g, const struct ts_config *c, int down, int sx, int sy)
{
    int pos, delta, steps = 0;

    if (!down) {
        g->was_down = g->active = g->started = 0;
        return 0;
    }
    /* "up" on the axis counts as positive: right for x, up (smaller y) for y */
    pos = c->axis == 'y' ? -sy : sx;
    if (!g->was_down) {
        g->was_down = 1;
        g->active = c->enabled && sx >= c->zone_x0 && sx < c->zone_x1 &&
                    sy >= c->zone_y0 && sy < c->zone_y1;
        g->started = 0;
        g->anchor = pos;
        return 0;
    }
    if (!g->active)
        return 0;
    if (!g->started) {
        if (abs(pos - g->anchor) < c->deadzone_px)
            return 0;
        g->started = 1;
        g->anchor = pos; /* steps are counted from where the drag really began */
    }
    delta = pos - g->anchor;
    while (delta >= c->step_px && steps < c->max_steps) {
        steps++;
        delta -= c->step_px;
        g->anchor += c->step_px;
    }
    while (delta <= -c->step_px && -steps < c->max_steps) {
        steps--;
        delta += c->step_px;
        g->anchor -= c->step_px;
    }
    return c->invert ? -steps : steps;
}
