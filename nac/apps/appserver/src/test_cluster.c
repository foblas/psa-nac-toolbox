/* Unit tests for cluster.c: the encodings and the setSignals body (built natively). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cluster.h"
#include "sigmap.h"

static int failures;
#define CHECK(cond, ...) do { if (!(cond)) { failures++; printf("FAIL %s:%d: ", __FILE__, __LINE__); \
                              printf(__VA_ARGS__); printf("\n"); } } while (0)

/* The body of the bench test that put a right arrow and 100 m on the MATT
 * (ANDROID_AUTO.md, "First own frame"): IDs 90-99, active, picto 7, 100 m. */
static const char *bench_body =
    "9d00000000000000" "5a00000000000000" "0100000001000000" "5b00000000000000" "0100000000000000"
    "5c00000000000000" "0100000007000000" "5d00000000000000" "020000003fff0000" "5e00000000000000"
    "0100000000000000" "5f00000000000000" "0100000000000000" "6000000000000000" "020000003fff0000"
    "6100000000000000" "02000000000a0000" "6200000000000000" "010000001f000000" "6300000000000000"
    "010000003f";

static void hex(const struct dbus_buffer *b, char *out)
{
    for (size_t i = 0; i < b->size; i++)
        sprintf(out + 2 * i, "%02x", b->data[i]);
}

/* The body of the bench test that put "Wake Me Up" on the MATT (ANDROID_AUTO.md,
 * "The track on the MATT: 0x328"): 1069-1078, media, USB, unknown track numbers. */
static const char *media_body =
    "a6000000000000002d0400000000000001000000020000002e040000000000000100000003000000"
    "2f040000000000000100000000000000300400000000000001000000000000003104000000000000"
    "01000000000000003204000000000000010000000000000033040000000000000100000000000000"
    "340400000000000002000000ffff0000350400000000000002000000ffff00003604000000000000"
    "0a00000057616b65204d65205570";

static void write_file(const char *path, const char *text)
{
    FILE *f = fopen(path, "w");
    fputs(text, f);
    fclose(f);
}

/* Every signal number in a setSignals body, as text */
static const char *ids(const struct dbus_buffer *b)
{
    static char out[512];
    size_t i = 8, n = 0;
    out[0] = 0;
    while (i + 12 <= b->size) {
        uint32_t id, len;
        memcpy(&id, b->data + i, 4);
        memcpy(&len, b->data + i + 8, 4);
        n += (size_t)snprintf(out + n, sizeof out - n, "%s%u", n ? " " : "", (unsigned)id);
        i = (i + 12 + len + 7) & ~(size_t)7;
    }
    return out;
}

/* The signal numbers of each firmware (sigmap.h) */
static void signal_number_tests(const char *conf)
{
    const char *os = "test_cluster.os-release";
    char fw[32];
    write_file(os, "NAME=\"NAC\nWAVE_W4_NAC Linux\"\nVERSION=\"NAC\nWAVE_W4_NAC NAC_SOC_SYS_44.07.05.22_NAC\"\n"
                   "VERSION_ID=\"NAC_SOC_SYS_44.07.05.22_NAC\"\n");
    CHECK(sigmap_firmware(os, fw, sizeof fw) && !strcmp(fw, "44.07.05.22"), "firmware: %s", fw);
    CHECK(!sigmap_firmware("/nonexistent", fw, sizeof fw) && !*fw, "no os-release: no firmware");
    CHECK(!sigmap_find("") && !sigmap_find("44.07") && !sigmap_find("99.01.02.03"), "only whole versions");

    struct cluster_state st;
    struct dbus_buffer body;
    memset(&st, 0, sizeof st);
    write_file(conf, "CLUSTER_OFFSET=3\n");  /* a known firmware doesn't need it */
    CHECK(cluster_signals(conf, os) == 1 && cluster_signals(conf, os) == 0, "44.07: changed once");
    cluster_body(&st, CLUSTER_INFO, &body);
    CHECK(!strcmp(ids(&body), "91 92 93 94 95 96 97 98 99 100"), "44.07 turn: %s", ids(&body));
    cluster_body(&st, CLUSTER_STREET, &body);
    CHECK(!strcmp(ids(&body), "958 959 960"), "44.07 street: %s", ids(&body));
    cluster_media_body((const unsigned char *)"x", 1, &body);
    CHECK(!strcmp(ids(&body), "1084 1085 1086 1087 1088 1089 1090 1091 1092 1093"), "44.07 media: %s", ids(&body));
    CHECK(sigmap_id(sigmap_find("44.07.33.32"), 154) == 155 && sigmap_id(sigmap_find("44.02.13.12"), 154) == 155 &&
          sigmap_id(sigmap_find("44.02.16.52"), 154) == 154 && sigmap_id(sigmap_find("42.01.72.32"), 154) == 154,
          "the speed limit's number");
    CHECK(sigmap_id(sigmap_find("44.02.13.12"), 943) == 957, "44.02.13.12 street");

    write_file(os, "VERSION_ID=\"NAC_SOC_SYS_99.01.02.03_NAC\"\n");
    cluster_signals(conf, os);
    cluster_body(&st, CLUSTER_INFO | CLUSTER_STREET, &body);
    CHECK(!strcmp(ids(&body), "91 92 93 94 95 96 97 98 99 100 946 947 948"), "unknown firmware, +3: %s", ids(&body));
    write_file(conf, "CLUSTER_OFFSET=0\n");
    CHECK(cluster_signals(conf, os) == 1, "unknown firmware: the setting changed it");
    cluster_body(&st, CLUSTER_INFO | CLUSTER_STREET, &body);
    CHECK(!strcmp(ids(&body), "90 91 92 93 94 95 96 97 98 99 943 944 945"), "unknown firmware, 0: %s", ids(&body));
    remove(os);
    remove(conf);
}

static void media_tests(void)
{
    unsigned char t[CLUSTER_MEDIA_TEXT];
#define TEXT_IS(want, what) CHECK(n == strlen(want) && !memcmp(t, want, n), what ": %.*s", (int)n, t)
    size_t n = cluster_media_text("Wake Me Up", "Avicii", t);
    TEXT_IS("Wake Me Up - Avicii", "title - artist");
    n = cluster_media_text("Wake Me Up", "", t);
    TEXT_IS("Wake Me Up", "no artist: the title");
    n = cluster_media_text("", "Kredenc", t);
    TEXT_IS("Kredenc", "no title: the artist");
    n = cluster_media_text("", "", t);
    TEXT_IS("Android Auto", "nothing known yet");
    /* 46 characters show on the MATT: exactly that fits as it is */
    n = cluster_media_text("Title of thirty-four characters ok", "Artist 9", t);
    TEXT_IS("Title of thirty-four characters ok - Artist 9", "45 characters: as it is");
    n = cluster_media_text("A much longer song title that will not fit at all", "Avicii", t);
    TEXT_IS("A much longer song title that will .. - Avicii", "a long title is shortened, the artist kept");
    CHECK(n == CLUSTER_MEDIA_SHOWN, "the shortened text fills the display: %zu", n);
    n = cluster_media_text("Short", "An artist with a very long name indeed", t);
    TEXT_IS("Short - An artist with a ver", "a long artist is cut to 20 characters");
    n = cluster_media_text("A much longer song title that will not fit at all", "An artist with a very long name", t);
    TEXT_IS("A much longer song ti.. - An artist with a ver", "both long");
    /* characters, not bytes: 46 characters shown, more bytes */
    n = cluster_media_text("\xc3\x81rv\xc3\xadzt\xc5\xb1r\xc5\x91 t\xc3\xbck\xc3\xb6rf\xc3\xbar\xc3\xb3g\xc3\xa9p "
                           "egy nagyon hossz\xc3\xba c\xc3\xadm", "K\xc5\x91\xc3\xa9r", t);
    TEXT_IS("\xc3\x81rv\xc3\xadzt\xc5\xb1r\xc5\x91 t\xc3\xbck\xc3\xb6rf\xc3\xbar\xc3\xb3g\xc3\xa9p "
            "egy nagyon hos.. - K\xc5\x91\xc3\xa9r", "accented: counted in characters, cut between them");

    struct dbus_buffer body;
    char h[2 * sizeof body.data + 1];
    cluster_media_body((const unsigned char *)"Wake Me Up", 10, &body);
    hex(&body, h);
    CHECK(!body.bad && !strcmp(h, media_body), "the bench's media body: %s", h);
}

static unsigned popup_at(struct cluster_popup *popup, struct nav_state *nav, int meters, uint32_t now)
{
    struct cluster_state state;
    nav->meters = meters;
    cluster_state_from(nav, &state);
    cluster_popup_update(popup, nav, now, &state);
    return state.zoom;
}

static const char *reason_after(struct cluster_popup *popup, struct nav_state *nav, int meters, uint32_t now,
                                unsigned before)
{
    struct cluster_state state;
    nav->meters = meters;
    cluster_state_from(nav, &state);
    cluster_popup_update(popup, nav, now, &state);
    return state.zoom == before ? "still open" : cluster_popup_reason(popup, nav, &state, before);
}

static void logging_tests(void)
{
    static const struct { const char *text; int on; } cases[] = {
        {"ENABLED=1\n", 0}, {"LOG=1\n", 1}, {" LOG = 1   # on\n", 1}, {"LOG=1\nLOG=0\n", 0}, {"# LOG=1\n", 0},
        {"LOGS=1\n", 0}, {"LOG=x\n", 0},
    };
    const char *path = "/tmp/nac-test-cluster-log.conf";
    for (size_t i = 0; i < sizeof cases / sizeof *cases; i++) {
        FILE *f = fopen(path, "w");
        if (!f)
            break;
        fputs(cases[i].text, f);
        fclose(f);
        CHECK(cluster_logging(path) == cases[i].on, "LOG in %s", cases[i].text);
    }
    remove(path);
    CHECK(!cluster_logging(path) && !cluster_logging(""), "no settings file: no logging");
}

static void popup_reason_tests(void)
{
    logging_tests();
    struct cluster_popup popup = {0};
    struct nav_state nav = {.active = 1, .event = 4, .side = 2, .distance_for_turn = 1, .road = "Green Lane"};
    unsigned open = popup_at(&popup, &nav, 900, 0);
    CHECK(open && !strcmp(reason_after(&popup, &nav, 800, 4000, open), "the preview is over"), "preview");
    open = popup_at(&popup, &nav, 300, 5000);
    CHECK(!strcmp(reason_after(&popup, &nav, 290, 5500, open), "still open"), "no reason while open");
    nav.distance_for_turn = 0;
    CHECK(!strcmp(reason_after(&popup, &nav, -1, 11000, open), "no distance from the phone for 5 s"), "distance");
    nav.distance_for_turn = 1;
    open = popup_at(&popup, &nav, 280, 12000);
    strcpy(nav.road, "Other Street");
    CHECK(open && !strcmp(reason_after(&popup, &nav, 270, 12500, open), "the phone's step changed"), "step");
    open = popup_at(&popup, &nav, 260, 13000);
    nav.active = 0;
    CHECK(!strcmp(reason_after(&popup, &nav, 260, 19000, open), "no turn from the phone for 5 s"), "turn");
    nav.active = 1;
    open = popup_at(&popup, &nav, 250, 20000);
    nav.active = 0;
    nav.released = 1;
    CHECK(!strcmp(reason_after(&popup, &nav, 250, 21000, open), "the phone ended the guidance"), "released");
}

static void popup_tests(void)
{
    popup_reason_tests();
    struct cluster_popup popup = {0};
    struct nav_state nav = {.active = 1, .event = 4, .side = 2, .distance_for_turn = 1, .road = "Green Lane"};
    CHECK(!popup_at(&popup, &nav, 1001, 0), "the rounded CAN distance does not start the preview early");
    unsigned maneuver = popup_at(&popup, &nav, 1000, 100);
    CHECK(maneuver && popup_at(&popup, &nav, 900, 4099) == maneuver, "the preview lasts four seconds");
    CHECK(!popup_at(&popup, &nav, 850, 4100) && !popup_at(&popup, &nav, 401, 6000),
          "the preview closes once and stays closed until 400 m");
    CHECK(popup_at(&popup, &nav, 400, 7000) == maneuver && popup_at(&popup, &nav, 415, 7500) == maneuver,
          "the approach stays open through a small distance change");
    CHECK(popup_at(&popup, &nav, 0, 20000) == maneuver, "the approach has no timer");
    unsigned next = popup_at(&popup, &nav, 700, 20500);
    CHECK(next && next != maneuver && popup_at(&popup, &nav, 690, 21000) == next,
          "a distance jump gives the next same-looking maneuver its own preview");
    strcpy(nav.road, "New Street");
    nav.distance_for_turn = 0;
    CHECK(!popup_at(&popup, &nav, 20, 22000), "a new road waits for its own distance");
    nav.distance_for_turn = 1;
    CHECK(popup_at(&popup, &nav, 200, 22500), "the new turn enters the approach directly");
    nav.active = 0;
    CHECK(!popup_at(&popup, &nav, 0, 23000), "guidance end clears the prompt");

    /* the countdown bar, as TomTom's: FF at 50 m, 7F/3F at 40, 1F at 30, 07 at 20, 03/01 at 10, 00 at 0 */
    CHECK(cluster_bar(400) == 8 && cluster_bar(50) == 8 && cluster_bar(-1) == 8, "full above 50 m");
    CHECK(cluster_bar(40) == 6 && cluster_bar(30) == 5 && cluster_bar(20) == 3 && cluster_bar(10) == 2 &&
          cluster_bar(3) == 0 && cluster_bar(0) == 0, "then in proportion: %d %d %d %d", cluster_bar(40),
          cluster_bar(30), cluster_bar(20), cluster_bar(10));
    struct cluster_popup p2 = {0};
    struct nav_state n2 = {.active = 1, .event = 4, .side = 2, .distance_for_turn = 1, .road = "Bar Street"};
    struct cluster_state s2;
    n2.meters = 300;
    cluster_state_from(&n2, &s2);
    cluster_popup_update(&p2, &n2, 0, &s2);
    CHECK(s2.zoom && s2.bar == 8, "the pop-up opens with a full bar: %d", s2.bar);
    n2.meters = 20;
    cluster_state_from(&n2, &s2);
    cluster_popup_update(&p2, &n2, 1000, &s2);
    CHECK(s2.zoom && s2.bar == 3, "and counts down near the turn: %d", s2.bar);
    {
        /* between the phone's distances (every 1-2 s) the bar counts down at the speed
         * of the last two: 64 m, then 50 m a second later, 14 m/s */
        struct cluster_popup p3 = {0};
        struct cluster_state s3;
        struct nav_state n3 = {.active = 1, .event = 4, .side = 2, .distance_for_turn = 1,
                               .road = "Speed Street", .meters = 64, .meters_ms = 10000};
        cluster_state_from(&n3, &s3);
        cluster_popup_update(&p3, &n3, 10000, &s3);
        n3.meters = 50;
        n3.meters_ms = 11000;
        cluster_state_from(&n3, &s3);
        cluster_popup_update(&p3, &n3, 11000, &s3);
        CHECK(p3.speed == 14000 && s3.zoom && s3.bar == 8, "speed %d mm/s, bar %d", p3.speed, s3.bar);
        cluster_popup_update(&p3, &n3, 12000, &s3);
        CHECK(s3.bar == 6, "1 s later, 36 m: bar 6, not 8: %d", s3.bar);
        cluster_popup_update(&p3, &n3, 13500, &s3);
        CHECK(s3.bar == 2, "2.5 s later, 15 m: bar 2: %d", s3.bar);
        CHECK(cluster_meters_now(&p3, 50, 11000, 20000) == 8 && cluster_meters_now(&p3, 20, 11000, 20000) == 0,
              "the guess covers at most 3 s, never below 0");
        n3.meters = 30;  /* the phone's next distance, above the guess, 10 s later */
        n3.meters_ms = 21000;
        cluster_state_from(&n3, &s3);
        cluster_popup_update(&p3, &n3, 21000, &s3);
        CHECK(p3.speed == 0 && s3.bar == 2, "a gap over 5 s: speed unknown; the bar doesn't grow back: %d",
              s3.bar);
    }
    cluster_state_from(&n2, &s2);
    s2.segment = s2.junction = 0;  /* as a U-turn or an unknown side: the fixed pictogram */
    cluster_popup_update(&p2, &n2, 1500, &s2);
    CHECK(s2.zoom && s2.bar == 0, "the fixed pictogram gets no bar: %d", s2.bar);
    n2.meters = 1500;
    cluster_state_from(&n2, &s2);
    cluster_popup_update(&p2, &n2, 2000, &s2);
    CHECK(!s2.zoom && !s2.bar, "no pop-up, no bar");
}

int main(void)
{
    media_tests();
    popup_tests();
    /* pictograms */
    CHECK(cluster_picto(4, 2) == 7 && cluster_picto(4, 1) == 6, "turn right/left");
    CHECK(cluster_picto(3, 2) == 7 && cluster_picto(5, 1) == 6, "slight and sharp turns");
    CHECK(cluster_picto(6, 1) == 3 && cluster_picto(6, 2) == 4, "U-turns");
    CHECK(cluster_picto(9, 1) == 1 && cluster_picto(8, 2) == 2 && cluster_picto(10, 3) == 0, "forks, ramps, merge");
    CHECK(cluster_picto(11, 3) == 5 && cluster_picto(13, 1) == 5, "roundabouts");
    CHECK(cluster_picto(19, 3) == 24, "destination: the flag");
    CHECK(cluster_picto(1, 3) == 0 && cluster_picto(14, 3) == 0 && cluster_picto(-1, -1) == 0, "straight on");

    /* distances */
    struct { int m; unsigned code; } d[] = {
        {-1, 0x1FFF}, {0, 0}, {93, 9}, {100, 10}, {120, 10}, {130, 11}, {400, 16}, {700, 17}, {950, 19},
        {1290, 20}, {2950, 29}, {3400, 29}, {3600, 30}, {8000, 34}, {9000, 35}, {9499, 35}, {10000000, 0x1FFE},
    };
    for (size_t i = 0; i < sizeof d / sizeof d[0]; i++)
        CHECK(cluster_distance_code(d[i].m) == d[i].code, "%d m -> 0x%x, not 0x%x", d[i].m, d[i].code,
              cluster_distance_code(d[i].m));

    /* street names: UTF-8 as it is, cut at a character boundary, 72 bytes with the 0 */
    unsigned char s[72];
    CHECK(cluster_street("Ihász u.", s) == 10 && !memcmp(s, "Ih\xc3\xa1sz u.\0", 10), "UTF-8 kept, 0 added");
    char longname[100];
    memset(longname, 'a', 70);
    strcpy(longname + 70, "\xc3\xa1\xc3\xa1");  /* a 2-byte character across byte 71 */
    size_t n = cluster_street(longname, s);
    CHECK(n == 71 && s[70] == 0, "cut before the character that doesn't fit (%zu)", n);
    CHECK(cluster_street("", s) == 1 && s[0] == 0, "empty name");

    /* the body: exactly the one the bench test sent */
    struct nav_state nav = {.active = 1, .event = 4, .side = 2, .meters = 100};
    strcpy(nav.road, "Green Lane");
    struct cluster_state st;
    cluster_state_from(&nav, &st);
    struct dbus_buffer body;
    char got[sizeof body.data * 2 + 1];
    cluster_body(&st, CLUSTER_INFO, &body);
    hex(&body, got);
    CHECK(!strcmp(got, bench_body), "0x169 body\n got  %s\n want %s", got, bench_body);

    cluster_body(&st, CLUSTER_ZOOM, &body);
    hex(&body, got);
    /* drawn as TomTom's: SEG_ANGLE_4 arrow, SEG_ANGLE_8 plain, no roundabout, no fixed pictogram */
    CHECK(strstr(got, "b3030000000000000100000001") && strstr(got, "c0030000000000000100000002") &&
          strstr(got, "c4030000000000000100000001") && strstr(got, "cc030000000000000100000000") &&
          strstr(got, "cd030000000000000100000000"), "a right-turn zoom drawn as a junction: %s", got);
    CHECK(cluster_junction(4, 2) == 4 && cluster_junction(4, 1) == 12, "turn right/left: 4/12");
    CHECK(cluster_junction(3, 2) == 6 && cluster_junction(5, 1) == 14 && cluster_junction(8, 2) == 6 &&
          cluster_junction(9, 1) == 10 && cluster_junction(10, 2) == 7, "slight, sharp, ramp, fork, merge");
    CHECK(cluster_junction(6, 2) == 0 && cluster_junction(13, 2) == 0 && cluster_junction(14, 3) == 0 &&
          cluster_junction(4, 3) == 0, "U-turn, roundabout, straight, no side: the fixed pictogram");
    struct nav_state uturn = {.active = 1, .event = 6, .side = 2, .meters = 100};
    struct cluster_state ust;
    cluster_state_from(&uturn, &ust);
    cluster_body(&ust, CLUSTER_ZOOM, &body);
    hex(&body, got);
    CHECK(!ust.junction && strstr(got, "cd030000000000000100000004") && strstr(got, "c0030000000000000100000000"),
          "a U-turn keeps its pictogram: %s", got);

    /* the street name signals, after the 0x169 ones */
    cluster_body(&st, CLUSTER_INFO | CLUSTER_STREET, &body);
    hex(&body, got);
    CHECK(strstr(got, "af030000000000000100000002") && strstr(got, "b1030000000000000b000000477265656e204c616e6500") &&
          !strstr(got, "e7030000"), "street name in 945 (0x229), not 999-1001 (0x0A9): %s", got);

    /* inactive: what the NAC's navigation sends itself */
    struct nav_state none = {.active = 0};
    cluster_state_from(&none, &st);
    cluster_body(&st, CLUSTER_INFO, &body);
    hex(&body, got);
    CHECK(strstr(got, "5a000000000000000100000000") && strstr(got, "6100000000000000020000001fff"),
          "inactive: ETAT_NAV 0, distance 1FFF");

    /* roundabouts: the exit's segment, 22.5 degrees each, counter-clockwise from the entry */
    CHECK(cluster_segment(13, 2, 90) == 4 && cluster_segment(13, 2, 180) == 8 && cluster_segment(13, 2, 270) == 12,
          "1st-3rd exits as on the bench: right, straight on, left");
    CHECK(cluster_segment(11, 2, 112) == 5 && cluster_segment(11, 2, 10) == 1 && cluster_segment(11, 2, 359) == 15,
          "nearest segment, 1-15");
    CHECK(cluster_segment(13, 1, 90) == 12 && cluster_segment(13, 1, 270) == 4, "side 1: mirrored");
    CHECK(cluster_segment(12, 2, 90) == 0 && cluster_segment(13, 2, 0) == 0 && cluster_segment(4, 2, 90) == 0,
          "roundabout exit event, no angle, not a roundabout: none");

    struct nav_state rb = {.active = 1, .event = 13, .side = 2, .angle = 180, .number = 2, .meters = 100};
    strcpy(rb.road, "Route 21");
    cluster_state_from(&rb, &st);
    CHECK(st.segment == 8 && st.picto == 5, "2nd exit: segment 8, 0x169 roundabout");
    rb.meters = 3000;
    cluster_state_from(&rb, &st);
    CHECK(st.segment == 0, "over 2.4 km: no zoom (DISTANCE_CONS ends there)");
    rb.meters = 100;
    cluster_state_from(&rb, &st);

    /* the zoom body: the one the bench MATT drew as a roundabout with the arrow on segment 4,
     * here with segment 8 */
    unsigned char want_zoom[29] = {1, 1, 10};
    want_zoom[3 + 8 + 8 - 1] = 2;  /* SEG_ANGLE_8: arrow */
    want_zoom[3 + 8 + 15] = 1;     /* SEG_MQ_RP */
    cluster_body(&st, CLUSTER_ZOOM, &body);
    hex(&body, got);
    for (int i = 0; i < 28; i++) {
        char sig[40];
        sprintf(sig, "%02x%02x00000000000001000000%02x", (946 + i) & 0xff, (946 + i) >> 8, want_zoom[i]);
        CHECK(strstr(got, sig), "zoom signal %d = %d", 946 + i, want_zoom[i]);
    }
    CHECK(strstr(got, "ce030000000000000900000052") && !strstr(got, "af030000"), "NOM_RUE in 974, no NOMRUE");
    st.bar = 6;  /* SEG_DEC_1-2 out, 3-8 lit: 3F on the bus */
    cluster_body(&st, CLUSTER_ZOOM, &body);
    hex(&body, got);
    for (int i = 0; i < 8; i++) {
        char sig[40];
        sprintf(sig, "%02x%02x00000000000001000000%02x", (949 + i) & 0xff, (949 + i) >> 8, i >= 2);
        CHECK(strstr(got, sig), "SEG_DEC_%d with 6 segments lit", i + 1);
    }
    st.bar = 0;
    cluster_body(&st, CLUSTER_ZOOM_END, &body);
    hex(&body, got);
    CHECK(strstr(got, "b303000000000000010000000000") && strstr(got, "b403000000000000010000001b") &&
          strstr(got, "cc030000000000000100000000") && strstr(got, "ce030000000000000100000000"),
          "the end: FIN_CONSIGNE 0, distance invalid, no roundabout, no name: %s", got);

    /* lanes (Android Auto 1.6): codes, centred in the 8 slots */
    unsigned char ln[CLUSTER_LANES];
    CHECK(cluster_lanes("", ln) == 0 && !memcmp(ln, "\1\1\1\1\1\1\1\1", 8), "no lanes: all 1");
    CHECK(cluster_lanes(NULL, ln) == 0, "NULL: none");
    CHECK(cluster_lanes("4*,1", ln) == 2 && !memcmp(ln, "\1\1\1\7\x0b\1\1\1", 8),
          "the bench's left turn: take left (7), straight (11), in slots 4-5: %u %u %u %u", ln[2], ln[3], ln[4], ln[5]);
    CHECK(cluster_lanes("1,1,5*", ln) == 3 && !memcmp(ln, "\1\1\x0b\x0b\x08\1\1\1", 8), "3 lanes from slot 3");
    CHECK(cluster_lanes("1+5*,1", ln) == 2 && ln[3] == 8 && ln[4] == 11, "a lane's recommended direction wins");
    CHECK(cluster_lanes("2,3,6*,7,8,9*,0", ln) == 7 && ln[0] == 12 && ln[1] == 13 && ln[2] == 7 &&
          ln[3] == 13 && ln[4] == 14 && ln[5] == 9 && ln[6] == 11 && ln[7] == 1,
          "slight/sharp as left/right, U-turns, unknown as straight");
    CHECK(cluster_lanes("1,1,1,1,1,1,1,1", ln) == 8 && !memcmp(ln, "\x0b\x0b\x0b\x0b\x0b\x0b\x0b\x0b", 8), "8 lanes");
    CHECK(cluster_lanes("4,4,4,4,4,1,1,1,1,5*,5", ln) == 8 && ln[6] == 8 && ln[0] == 12,
          "11 lanes: the 8 around the one to take (%u..%u)", ln[0], ln[7]);

    struct nav_state ln_nav = {.active = 1, .event = 4, .side = 1, .meters = 100};
    strcpy(ln_nav.lanes, "4*,1");
    cluster_state_from(&ln_nav, &st);
    CHECK(st.lane_count == 2 && st.lane_crossroad == 4 && st.lanes[3] == 7, "left of two ways is CARREFOUR 4");
    strcpy(ln_nav.lanes, "1,5*");
    cluster_state_from(&ln_nav, &st);
    CHECK(st.lane_count == 2 && st.lanes[4] == 8, "the state carries the lanes");
    CHECK(st.lane_crossroad == 3 && st.lane_picto == 0, "lanes: right of two ways is CARREFOUR 3, a turn no fork picture");
    for (unsigned i = 0; i < 18; i++) {
        struct cluster_state t;
        char want_name[16];
        snprintf(want_name, sizeof want_name, "Picture %u", i % 9 + 1);
        CHECK(cluster_picture_test(i * CLUSTER_PICTURE_MS, &t) == 1 && t.active && t.zoom && t.lane_count &&
                  t.lane_crossroad == i % 9 + 1 && !strcmp((char *)t.street, want_name), "picture test, step %u", i);
        if (i % 9 >= 2)
            CHECK(cluster_lane_crossroad(t.lanes, 4, 1) == t.lane_crossroad, "its lanes belong to picture %u", i % 9 + 1);
    }
    CHECK(cluster_picture_test(18 * CLUSTER_PICTURE_MS, &st) == 0, "the picture test ends after two rounds");
    static const struct { const char *lanes; int event, side, crossroad; } pictures[] = {
        {"4,4*,5", 4, 1, 7}, {"1,1,5*", 4, 2, 3}, {"4*+1,1", 4, 1, 4},  /* the car's log, 2026-12-16 */
        {"1*,5", 14, 3, 9}, {"4,1*", 14, 3, 8}, {"4,1*,5", 14, 3, 5}, {"4,1,5*", 4, 2, 6}, {"4*,1,5", 4, 1, 7},
        {"4,5*", 4, 2, 6}, {"3*,1", 3, 2, 3}, {"8*,1", 6, 1, 4},
        {"1,1,5*", 8, 2, 2}, {"4*,1", 8, 1, 1}, {"5,5*", 4, 2, 0}, {"4,1,5", 4, 2, 0}, {"", 4, 2, 0},
    };
    for (size_t i = 0; i < sizeof pictures / sizeof *pictures; i++) {
        cluster_lanes(pictures[i].lanes, ln);
        int got_picture = cluster_lane_crossroad(ln, pictures[i].event, pictures[i].side);
        CHECK(got_picture == pictures[i].crossroad, "lanes %s, event %d: picture %d, not %d", pictures[i].lanes,
              pictures[i].event, pictures[i].crossroad, got_picture);
    }
    {
        struct nav_state same = ln_nav;
        struct cluster_state s;
        strcpy(same.lanes, "5,5*");
        cluster_state_from(&same, &s);
        CHECK(s.lane_count == 0 && s.lane_crossroad == 0 && s.lanes[3] == CLUSTER_LANE_NONE,
              "lanes without a picture aren't shown: the pop-up keeps its arrow");
    }
    CHECK(cluster_lane_picto(8, 2) == 1 && cluster_lane_picto(8, 1) == 2 && cluster_lane_picto(9, 2) == 3 &&
              cluster_lane_picto(4, 2) == 0 && cluster_lane_picto(8, 0) == 0,
          "PICTO_BIFURCATION: off-ramp right 1, left 2, fork 3, else 0");
    {
        /* TomTom's motorway exit (car capture 2026-12-11): C0 11 BB 8D 11 20 .. .. */
        struct nav_state exit_nav = {.active = 1, .event = 8, .side = 2, .meters = 300};
        struct cluster_state ex;
        strcpy(exit_nav.lanes, "1,1,5*,5");
        cluster_state_from(&exit_nav, &ex);
        CHECK(ex.lane_count == 4 && !memcmp(ex.lanes, "\1\1\x0b\x0b\x08\x0d\1\1", 8) &&
                  ex.lane_crossroad == 2 && ex.lane_picto == 1 && ex.lane_view == 0,
              "a right exit with 4 lanes: TomTom's lanes 1 1 11 11 8 13 1 1, CARREFOUR 2, PICTO_BIFURCATION 1");
        struct cluster_state none_st;
        struct nav_state plain = {.active = 1, .event = 8, .side = 2, .meters = 300};
        cluster_state_from(&plain, &none_st);
        CHECK(none_st.lane_crossroad == 0 && none_st.lane_picto == 0, "no lanes: no crossroad or fork picture");
    }
    st.bar = 6;
    cluster_body(&st, CLUSTER_LANE, &body);
    hex(&body, got);
    {
        /* 919 type 3, 920-927 lanes, 928 CARREFOUR 3, 929 0, 930-937 bar, 938 distance, 939 0, 940 FIN_CONSIGNE 1 */
        unsigned char want_lane[22] = {3, 1, 1, 1, 11, 8, 1, 1, 1, 3, 0, 0, 0, 1, 1, 1, 1, 1, 1, 10, 0, 1};
        for (int i = 0; i < 22; i++) {
            char sig[40];
            sprintf(sig, "%02x%02x00000000000001000000%02x", (919 + i) & 0xff, (919 + i) >> 8, want_lane[i]);
            CHECK(strstr(got, sig), "lane signal %d = %d", 919 + i, want_lane[i]);
        }
        CHECK(strstr(got, "ad03000000000000100000000000000000000000000000000000000000") &&
                  strstr(got, "ae030000000000000100000000"),
              "NOM_SORTIE 16 zero bytes (a 25-byte frame, as TomTom's), PANNEAU empty: %s", got);
        CHECK(!strstr(got, "b2030000") && !strstr(got, "5a000000"), "the lanes alone");
    }
    {
        /* LANE_TEXT: the street in PANNEAU, the rest of the way in NOM_SORTIE (16 bytes) */
        unsigned char exit_name[CLUSTER_EXIT_TEXT], sign[CLUSTER_SIGN_TEXT];
        size_t n = cluster_lane_text("Petőfi u.", "1.5 km 13:55", exit_name, sign);
        CHECK(!memcmp(exit_name, "1.5 km 13:55\0\0\0\0", 16) && n == 11 && !memcmp(sign, "Petőfi u.", 11),
              "street and way: %s, %s", exit_name, sign);
        char longest[200];
        memset(longest, 'x', sizeof longest - 1);
        longest[sizeof longest - 1] = 0;
        CHECK(cluster_lane_text(longest, longest, exit_name, sign) == CLUSTER_SIGN_TEXT &&
                  sign[CLUSTER_SIGN_TEXT - 1] == 0 && exit_name[14] == 'x' && exit_name[15] == 0, "the longest");
        CHECK(cluster_lane_text("", "", exit_name, sign) == 1 && !exit_name[0] && !sign[0], "nothing known");
        static const struct { int meters; const char *eta, *text; } trips[] = {
            {1500, "13:55", "1.5 km 13:55"}, {184497, "3:09", "184 km 3:09"}, {0, "13:55", "0 m 13:55"},
            {847, "13:55", "850 m 13:55"}, {994, "", "990 m"}, {995, "", "1.0 km"}, {9949, "", "9.9 km"},
            {9950, "", "10 km"}, {1234567, "11:09 PM", "1235 km"}, {123456, "1:09 PM", "123 km 1:09 PM"}, {-1, "13:55", ""},
        };
        for (size_t i = 0; i < sizeof trips / sizeof *trips; i++) {
            char trip[CLUSTER_EXIT_TEXT];
            cluster_trip_text(trips[i].meters, trips[i].eta, trip);
            CHECK(!strcmp(trip, trips[i].text), "%d m, %s: %s", trips[i].meters, trips[i].eta, trip);
        }

        struct cluster_state text = st;
        text.lane_text = 1;
        strcpy(text.trip, "5 m");
        text.street_len = cluster_street("M0", text.street);
        cluster_body(&text, CLUSTER_LANE, &body);
        hex(&body, got);
        CHECK(strstr(got, "ad03000000000000" "10000000" "35206d00000000000000000000000000") &&
                  strstr(got, "ae03000000000000" "03000000" "4d3000"), "the texts in the message: %s", got);
        cluster_body(&text, CLUSTER_LANE_END, &body);
        hex(&body, got);
        CHECK(!strstr(got, "35206d00") && !strstr(got, "4d3000"), "no texts at the lanes' end");
    }
    cluster_body(&st, CLUSTER_LANE_END, &body);
    hex(&body, got);
    CHECK(strstr(got, "9b030000000000000100000001") && strstr(got, "ac030000000000000100000000") &&
          strstr(got, "aa03000000000000010000001f") && strstr(got, "a2030000000000000100000000"),
          "the lanes' end: no lanes, FIN_CONSIGNE 0, distance invalid, bar off: %s", got);

    /* the setting */
    const char *conf = "/tmp/test_cluster.conf";
    FILE *f = fopen(conf, "w");
    fputs("ENABLED=1\nCLUSTER=1   # on\n", f);
    fclose(f);
    CHECK(cluster_enabled(conf) == 1, "CLUSTER=1");
    f = fopen(conf, "w");
    fputs("CLUSTER=1\nCLUSTER = 0\nCLUSTERX=1\n", f);
    fclose(f);
    CHECK(cluster_enabled(conf) == 0, "the last one wins, other keys ignored");
    remove(conf);
    CHECK(cluster_enabled(conf) == 0 && cluster_enabled("") == 0 && cluster_enabled(NULL) == 0, "no file: off");

    /* the street name replacements */
    struct cluster_map map;
    char out[256];
    f = fopen(conf, "w");
    fputs("CLUSTER=1\nSTREET_MAP=1   # on\nMAP=ő>ö  # Hungarian\nMAP=ű>ü\nMAP=ß>ss\nMAP=bad\nMAP=>x\n", f);
    fclose(f);
    cluster_read_map(conf, &map);
    CHECK(map.enabled && map.count == 3, "three valid MAP lines (%d)", map.count);
    cluster_apply_map(&map, "Kőér u. Fűzfa Straße", out, sizeof out);
    CHECK(!strcmp(out, "Köér u. Füzfa Strasse"), "replaced: %s", out);
    f = fopen(conf, "w");
    fputs("STREET_MAP=0\nMAP=ő>ö\n", f);
    fclose(f);
    cluster_read_map(conf, &map);
    cluster_apply_map(&map, "Kőér u.", out, sizeof out);
    CHECK(!map.enabled && !strcmp(out, "Kőér u."), "STREET_MAP=0: as it is (%s)", out);
    f = fopen(conf, "w");
    fputs("CLUSTER=1\n", f);
    fclose(f);
    cluster_read_map(conf, &map);
    cluster_apply_map(&map, "Őrház köz, Ű", out, sizeof out);
    CHECK(map.enabled && map.count == 4 && !strcmp(out, "Örház köz, Ü"), "no MAP line: defaults, on (%s)", out);
    f = fopen(conf, "w");
    fputs("MAP=\n", f);
    fclose(f);
    cluster_read_map(conf, &map);
    cluster_apply_map(&map, "Kőér", out, sizeof out);
    CHECK(map.count == 0 && !strcmp(out, "Kőér"), "MAP= alone: no replacements");
    cluster_apply_map(&map, "abc", out, 3);
    CHECK(!strcmp(out, "ab"), "output cut to its size");
    remove(conf);
    cluster_read_map("/nonexistent", &map);
    CHECK(map.enabled && map.count == 4, "no file: the defaults");

    /* the signal ID offset */
    CHECK(cluster_offset("/nonexistent") == 0 && cluster_offset(NULL) == 0, "offset: no file: 0");
    f = fopen(conf, "w");
    fputs("CLUSTER=1\nCLUSTER_OFFSET=15   # 44.07\n", f);
    fclose(f);
    CHECK(cluster_offset(conf) == 15 && cluster_enabled(conf) == 1, "CLUSTER_OFFSET=15, CLUSTER still 1");
    f = fopen(conf, "w");
    fputs("CLUSTER_OFFSET=15\nCLUSTER_OFFSET=x\nCLUSTER_OFFSET=-1\nCLUSTER_OFFSET=201\nCLUSTER_OFFSET=\n", f);
    fclose(f);
    CHECK(cluster_offset(conf) == 15, "invalid values ignored, the last valid one wins");
    f = fopen(conf, "w");
    fputs("CLUSTER=1\n", f);
    fclose(f);
    CHECK(cluster_offset(conf) == 0, "no CLUSTER_OFFSET line: 0");
    remove(conf);
    signal_number_tests(conf);

    if (failures) {
        printf("%d cluster test(s) failed\n", failures);
        return 1;
    }
    printf("cluster tests passed\n");
    return 0;
}
