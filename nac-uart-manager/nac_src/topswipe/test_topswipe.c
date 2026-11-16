/* Unit tests for nac-topswipe's settings and gesture logic.
 * Built and run natively on the build machine by `make test`. */
#include "gesture.h"

#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int failures = 0, warnings = 0;

#define CHECK(cond)                                                                    \
    do {                                                                               \
        if (!(cond)) {                                                                 \
            fprintf(stderr, "%s:%d: CHECK failed: %s\n", __FILE__, __LINE__, #cond);  \
            failures++;                                                                \
        }                                                                              \
    } while (0)

static void count_warning(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    fprintf(stderr, "  (warning) ");
    vfprintf(stderr, fmt, ap);
    fputc('\n', stderr);
    va_end(ap);
    warnings++;
}

static const char *write_tmp(const char *text)
{
    static char path[] = "/tmp/topswipe_test.conf";
    FILE *f = fopen(path, "w");
    fputs(text, f);
    fclose(f);
    return path;
}

/* Feed a drag along x at y, from x0 to x1 in steps of 10 px; total volume change. */
static int drag_x(struct ts_gesture *g, const struct ts_config *c, int x0, int x1, int y)
{
    int x, total = 0, dir = x1 > x0 ? 10 : -10;
    total += ts_gesture_frame(g, c, 1, x0, y);
    for (x = x0 + dir; dir > 0 ? x <= x1 : x >= x1; x += dir)
        total += ts_gesture_frame(g, c, 1, x, y);
    total += ts_gesture_frame(g, c, 0, x1, y);
    return total;
}

static void test_defaults_and_missing_file(void)
{
    struct ts_config c;
    ts_config_defaults(&c);
    CHECK(c.enabled == 1 && c.zone_x1 == 1700 && c.zone_y1 == 85 && c.axis == 'x' && c.step_px == 80);
    CHECK(c.feedback == 1 && c.method == TS_METHOD_KNOB);
    CHECK(ts_config_load(&c, "/nonexistent/topswipe.conf", count_warning) == -1);
    CHECK(c.step_px == 80);
}

static void test_load_valid_and_invalid_values(void)
{
    struct ts_config c;
    ts_config_defaults(&c);
    warnings = 0;
    CHECK(ts_config_load(&c, write_tmp(
        "# comment\n"
        "STEP_PX = 120   # trailing comment\n"
        "AXIS=\"y\"\n"
        "INVERT=1\n"
        "FEEDBACK=0\n"
        "METHOD=dbus\n"
        "MAX_STEPS=0\n"          /* out of range: kept at 3 */
        "SINK=abc\n"             /* not a number: kept at 1 */
        "COLOUR=blue\n"          /* unknown */
        "no equals sign\n"),
        count_warning) == 0);
    CHECK(c.step_px == 120 && c.axis == 'y' && c.invert == 1 && c.feedback == 0);
    CHECK(c.method == TS_METHOD_DBUS);
    CHECK(c.max_steps == 3 && c.sink == 1);
    CHECK(warnings == 4);
}

static void test_method_values(void)
{
    struct ts_config c;
    ts_config_defaults(&c);
    warnings = 0;
    ts_config_load(&c, write_tmp("METHOD=dbus\n"), count_warning);
    CHECK(c.method == TS_METHOD_DBUS && warnings == 0);
    ts_config_load(&c, write_tmp("METHOD=knob\n"), count_warning);
    CHECK(c.method == TS_METHOD_KNOB && warnings == 0);
    ts_config_load(&c, write_tmp("METHOD=magic\n"), count_warning);
    CHECK(c.method == TS_METHOD_KNOB && warnings == 1);
}

static void test_empty_zone_is_rejected(void)
{
    struct ts_config c;
    ts_config_defaults(&c);
    warnings = 0;
    ts_config_load(&c, write_tmp("ZONE_X0=500\nZONE_X1=400\n"), count_warning);
    CHECK(c.zone_x0 == 0 && c.zone_x1 == 1700 && warnings == 1);
}

static void test_drag_in_zone_steps(void)
{
    struct ts_config c;
    struct ts_gesture g;
    ts_config_defaults(&c);
    memset(&g, 0, sizeof g);
    /* 20 px dead zone, then 80 px per step: 300 px right -> 3 steps */
    CHECK(drag_x(&g, &c, 600, 900, 40) == 3);
    CHECK(drag_x(&g, &c, 900, 600, 40) == -3);
    c.invert = 1;
    CHECK(drag_x(&g, &c, 600, 900, 40) == -3);
}

static void test_dead_zone_and_taps(void)
{
    struct ts_config c;
    struct ts_gesture g;
    ts_config_defaults(&c);
    memset(&g, 0, sizeof g);
    CHECK(drag_x(&g, &c, 600, 600, 40) == 0);   /* tap */
    CHECK(drag_x(&g, &c, 600, 690, 40) == 0);   /* 90 px: 20 dead zone + 70 < one step */
    CHECK(drag_x(&g, &c, 600, 700, 40) == 1);   /* 100 px: one step */
}

static void test_start_outside_zone_is_ignored(void)
{
    struct ts_config c;
    struct ts_gesture g;
    ts_config_defaults(&c);
    memset(&g, 0, sizeof g);
    CHECK(drag_x(&g, &c, 600, 900, 300) == 0);   /* below the bar */
    CHECK(drag_x(&g, &c, 1750, 1900, 40) == 0);  /* over the clock */
    /* starting below and moving up into the bar does not count either */
    CHECK(ts_gesture_frame(&g, &c, 1, 600, 300) == 0);
    CHECK(ts_gesture_frame(&g, &c, 1, 600, 40) == 0);
    CHECK(ts_gesture_frame(&g, &c, 1, 900, 40) == 0);
    CHECK(ts_gesture_frame(&g, &c, 0, 900, 40) == 0);
    c.enabled = 0;
    CHECK(drag_x(&g, &c, 600, 900, 40) == 0);
}

static void test_max_steps_per_report(void)
{
    struct ts_config c;
    struct ts_gesture g;
    ts_config_defaults(&c);
    memset(&g, 0, sizeof g);
    CHECK(ts_gesture_frame(&g, &c, 1, 100, 40) == 0);
    CHECK(ts_gesture_frame(&g, &c, 1, 130, 40) == 0);   /* past the dead zone */
    CHECK(ts_gesture_frame(&g, &c, 1, 930, 40) == 3);   /* 800 px in one report: capped */
    CHECK(ts_gesture_frame(&g, &c, 1, 930, 40) == 3);   /* the rest follows */
}

static void test_vertical_axis(void)
{
    struct ts_config c;
    struct ts_gesture g;
    ts_config_defaults(&c);
    c.axis = 'y';
    c.zone_x0 = 0; c.zone_x1 = 320; c.zone_y0 = 200; c.zone_y1 = 620;  /* left panel */
    memset(&g, 0, sizeof g);
    CHECK(ts_gesture_frame(&g, &c, 1, 100, 500) == 0);
    CHECK(ts_gesture_frame(&g, &c, 1, 100, 470) == 0);  /* 30 px up: dead zone passed */
    CHECK(ts_gesture_frame(&g, &c, 1, 100, 390) == 1);  /* up = louder */
    CHECK(ts_gesture_frame(&g, &c, 1, 100, 550) == -2);
}

int main(void)
{
    test_defaults_and_missing_file();
    test_load_valid_and_invalid_values();
    test_method_values();
    test_empty_zone_is_rejected();
    test_drag_in_zone_steps();
    test_dead_zone_and_taps();
    test_start_outside_zone_is_ignored();
    test_max_steps_per_report();
    test_vertical_axis();
    remove("/tmp/topswipe_test.conf");
    if (failures) {
        fprintf(stderr, "test_topswipe: %d check(s) failed\n", failures);
        return 1;
    }
    printf("test_topswipe: all checks passed\n");
    return 0;
}
