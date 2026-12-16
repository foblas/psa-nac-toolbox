/* Unit tests for navpb.c, with payloads the phone sent on the bench
 * (2026-12-10, Android Auto at 1.6, Google Maps, a Lockito route). */
#include "navpb.h"

#include <stdio.h>
#include <string.h>

static int failures;

#define CHECK(cond)                                                       \
    do {                                                                  \
        if (!(cond)) {                                                    \
            printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond);        \
            failures++;                                                   \
        }                                                                 \
    } while (0)

static int unhex(const char *hex, unsigned char *out)
{
    int n = 0;
    for (; hex[0] && hex[1]; hex += 2) {
        unsigned v;
        sscanf(hex, "%2x", &v);
        out[n++] = (unsigned char)v;
    }
    return n;
}

static void test_notification(void)
{
    unsigned char b[512];
    struct navpb_step s;
    int n;

    /* the start: DEPART, "toward Kelemen u.", no lanes */
    n = unhex("0a2e0a02080112130a11746f77617264204b656c656d656e20752e22130a11746f77617264204b656c656d"
              "656e20752e12020a00", b);
    CHECK(navpb_notification(b, n, &s));
    CHECK(s.maneuver == 1);
    CHECK(!strcmp(s.road, "toward Kelemen u."));
    CHECK(!strcmp(s.lanes, "") && s.lane_count == 0);

    /* right turn into "Vaspálya u" */
    n = unhex("0a220a020808120d0a0b56617370c3a16c79612075220d0a0b56617370c3a16c7961207512020a00", b);
    CHECK(navpb_notification(b, n, &s));
    CHECK(s.maneuver == 8);
    CHECK(!strcmp(s.road, "Vasp\xc3\xa1lya u"));

    /* left turn into "Kőbányai út" with two lanes: left (to take), straight */
    n = unhex("0a380a02080712100a0e4bc59162c3a16e79616920c3ba741a060a04080410011a060a040801100022100a"
              "0e4bc59162c3a16e79616920c3ba7412020a00", b);
    CHECK(navpb_notification(b, n, &s));
    CHECK(s.maneuver == 7);
    CHECK(!strcmp(s.road, "K\xc5\x91" "b\xc3\xa1nyai \xc3\xbat"));
    CHECK(!strcmp(s.lanes, "4*,1"));
    CHECK(s.lane_count == 2);

    /* hand-made: a roundabout with its exit, a lane with two directions, no
     * road info (the instruction stands in) */
    {
        static const unsigned char m[] = {
            0x0a, 0x1d,                                      /* step */
            0x0a, 0x06, 0x08, 0x22, 0x10, 0x02, 0x18, 0x78,  /* maneuver 34, exit 2, angle 120 */
            0x12, 0x05, 0x0a, 0x03, 'R', 'o', 'a',           /* instruction "Roa" */
            0x1a, 0x0c, 0x0a, 0x04, 0x08, 0x01, 0x10, 0x00,  /* lane: straight + right (to take) */
            0x0a, 0x04, 0x08, 0x05, 0x10, 0x01,
        };
        CHECK(navpb_notification(m, (int)sizeof m, &s));
        CHECK(s.maneuver == 34 && s.number == 2 && s.angle == 120);
        CHECK(!strcmp(s.road, "Roa"));
        CHECK(!strcmp(s.lanes, "1+5*"));
    }

    /* truncated or empty: nothing, no crash */
    n = unhex("0a380a020807", b);
    CHECK(!navpb_notification(b, n, &s));  /* the step's length runs past the end */
    CHECK(!navpb_notification(b, 0, &s));
    CHECK(!navpb_notification(NULL, 10, &s));
    {
        static const unsigned char bad[] = {0x0a, 0xff, 0xff, 0xff, 0xff, 0x0f, 0x01};
        CHECK(!navpb_notification(bad, (int)sizeof bad, &s));
    }
    /* more lanes than fit: whole lanes only (40 lanes of 8 bytes: a 2-byte length) */
    {
        unsigned char m[400];
        int j = 0, len = 40 * 8;
        m[j++] = 0x0a;
        m[j++] = (unsigned char)(0x80 | (len & 0x7f));
        m[j++] = (unsigned char)(len >> 7);
        for (int i = 0; i < 40; i++) {
            static const unsigned char lane6[] = {0x1a, 0x06, 0x0a, 0x04, 0x08, 0x06, 0x10, 0x01};
            memcpy(m + j, lane6, sizeof lane6);
            j += (int)sizeof lane6;
        }
        CHECK(navpb_notification(m, j, &s));
        CHECK(s.lane_count > 8 && strlen(s.lanes) < NAVPB_LANES_MAX);
        CHECK(s.lanes[strlen(s.lanes) - 1] == '*');
    }
}

static void test_distance(void)
{
    unsigned char b[256];
    struct navpb_distance d;
    int n;

    /* 72 m (shown "70" m), 15 s; the destination 184497 m, "3:09", 6592 s */
    n = unhex("0a0c0a080848120237301801100f12160a0b08b1a10b120331383418021204333a303918c033", b);
    CHECK(navpb_distance(b, n, &d));
    CHECK(d.meters == 72 && d.seconds == 15 && d.display_e3 == 70000 && d.unit == 1);
    CHECK(d.dest_meters == 184497 && d.dest_seconds == 6592 && !strcmp(d.eta, "3:09"));

    /* at the turn: 0 m left out, "0" shown, no seconds */
    n = unhex("0a070a05120130180112160a0b08d4a20b120331383518021204333a303918de33", b);
    CHECK(navpb_distance(b, n, &d));
    CHECK(d.meters == 0 && d.seconds == 0 && d.display_e3 == 0 && d.unit == 1);
    CHECK(d.dest_meters == 184660);

    /* 174 m, "170" */
    n = unhex("0a0e0a0a08ae0112033137301801102112160a0b0897a20b120331383518021204333a303918d233", b);
    CHECK(navpb_distance(b, n, &d));
    CHECK(d.meters == 174 && d.display_e3 == 170000 && d.seconds == 33);

    /* a decimal, both separators */
    {
        static const unsigned char m1[] = {0x0a, 0x0c, 0x0a, 0x0a, 0x08, 0xdc, 0x0b, 0x12, 0x03, '1', '.', '5', 0x18, 0x03};
        static const unsigned char m2[] = {0x0a, 0x0c, 0x0a, 0x0a, 0x08, 0xf4, 0x03, 0x12, 0x03, '0', ',', '5', 0x18, 0x03};
        CHECK(navpb_distance(m1, (int)sizeof m1, &d) && d.meters == 1500 && d.display_e3 == 1500 && d.unit == 3);
        CHECK(d.dest_meters == -1 && d.dest_seconds == -1 && !d.eta[0]);
        CHECK(navpb_distance(m2, (int)sizeof m2, &d) && d.meters == 500 && d.display_e3 == 500);
    }
    CHECK(!navpb_distance(b, 0, &d));
}

static void test_old_event(void)
{
    int e, s;
    navpb_old_event(1, &e, &s);  CHECK(e == 1 && s == 3);   /* depart */
    navpb_old_event(7, &e, &s);  CHECK(e == 4 && s == 1);   /* turn left */
    navpb_old_event(8, &e, &s);  CHECK(e == 4 && s == 2);   /* turn right */
    navpb_old_event(5, &e, &s);  CHECK(e == 3 && s == 1);   /* slight left */
    navpb_old_event(10, &e, &s); CHECK(e == 5 && s == 2);   /* sharp right */
    navpb_old_event(11, &e, &s); CHECK(e == 6 && s == 1);   /* U-turn left */
    navpb_old_event(4, &e, &s);  CHECK(e == 9 && s == 2);   /* keep right: as a fork */
    navpb_old_event(16, &e, &s); CHECK(e == 7 && s == 2);   /* on-ramp right */
    navpb_old_event(23, &e, &s); CHECK(e == 8 && s == 1);   /* off-ramp left */
    navpb_old_event(26, &e, &s); CHECK(e == 9 && s == 2);   /* fork right */
    navpb_old_event(27, &e, &s); CHECK(e == 10 && s == 1);  /* merge left */
    navpb_old_event(29, &e, &s); CHECK(e == 10 && s == 3);
    navpb_old_event(34, &e, &s); CHECK(e == 13 && s == 2);  /* roundabout, counter-clockwise */
    navpb_old_event(33, &e, &s); CHECK(e == 13 && s == 1);  /* clockwise, with angle */
    navpb_old_event(36, &e, &s); CHECK(e == 14 && s == 3);  /* straight */
    navpb_old_event(39, &e, &s); CHECK(e == 19 && s == 3);  /* destination */
    navpb_old_event(42, &e, &s); CHECK(e == 19 && s == 2);
    navpb_old_event(45, &e, &s); CHECK(e == 11 && s == 2);
    navpb_old_event(0, &e, &s);  CHECK(e == 0 && s == 3);
    navpb_old_event(-1, &e, &s); CHECK(e == 0 && s == 3);
    navpb_old_event(99, &e, &s); CHECK(e == 0 && s == 3);
}

static void test_status(void)
{
    CHECK(navpb_status((const unsigned char *)"\x08\x01", 2) == 1);
    CHECK(navpb_status((const unsigned char *)"\x08\x03", 2) == 3);  /* rerouting (car log) */
    CHECK(navpb_status((const unsigned char *)"\x08\x00", 2) == 0);
    CHECK(navpb_status((const unsigned char *)"\x08", 1) == -1);     /* cut */
    CHECK(navpb_status((const unsigned char *)"", 0) == -1);
    CHECK(navpb_status(NULL, -1) == -1);
}

int main(void)
{
    test_status();
    test_notification();
    test_distance();
    test_old_event();
    if (failures) {
        printf("test_navpb: %d failures\n", failures);
        return 1;
    }
    printf("test_navpb: ok\n");
    return 0;
}
