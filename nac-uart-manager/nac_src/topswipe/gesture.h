/* nac-topswipe: settings and gesture logic, without any device I/O
 * (so they can be unit-tested on the build machine). */
#ifndef TOPSWIPE_GESTURE_H
#define TOPSWIPE_GESTURE_H

#define SCREEN_W 1920
#define SCREEN_H 720

/* How a volume step is made (METHOD=knob / METHOD=dbus) */
#define TS_METHOD_KNOB 0 /* inject volume-knob key frames through /dev/vuc_sim */
#define TS_METHOD_DBUS 1 /* AudioManager VolumeStep over D-Bus */

struct ts_config {
    int enabled;      /* 0: ignore all gestures */
    int zone_x0, zone_x1, zone_y0, zone_y1; /* where a drag must start, screen px, x1/y1 exclusive */
    char axis;        /* 'x': drag left/right, 'y': drag up/down */
    int invert;       /* 1: swap the directions */
    int step_px;      /* movement per volume step */
    int deadzone_px;  /* movement ignored before the first step */
    int max_steps;    /* cap per touch report */
    int method;       /* TS_METHOD_KNOB or TS_METHOD_DBUS */
    int sink;         /* METHOD=dbus: AudioManager sink id (1 = main volume) */
    int feedback;     /* METHOD=dbus: 1 = show the head unit's own volume pop-up */
};

typedef void (*ts_warn_fn)(const char *fmt, ...);

void ts_config_defaults(struct ts_config *c);

/* Read KEY=value lines from *path* into *c* (which should hold defaults).
 * Unknown keys and invalid values are reported through *warn* and leave the
 * current value in place. Returns 0 if the file was read, -1 if it could not
 * be opened (then *c* is unchanged). */
int ts_config_load(struct ts_config *c, const char *path, ts_warn_fn warn);

/* One line describing the settings in use, for the log. */
void ts_config_describe(const struct ts_config *c, char *buf, int len);

struct ts_gesture {
    int was_down;  /* a finger was down in the previous report */
    int active;    /* the current touch started in the zone */
    int started;   /* moved past the dead zone */
    int anchor;    /* position (on the axis) the next step is counted from */
};

/* Feed one touch report: *down* = a finger is on the screen, *sx*, *sy* its
 * position in screen pixels. Returns the volume change to apply: +n, -n or 0.
 * A drag counts only if it starts inside the zone; taps never change
 * anything. */
int ts_gesture_frame(struct ts_gesture *g, const struct ts_config *c, int down, int sx, int sy);

#endif
