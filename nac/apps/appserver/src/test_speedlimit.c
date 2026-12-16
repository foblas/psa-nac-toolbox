/* speedmap.c and speedlimit.c: a small map written here, positions on it, and
 * which limit is sent. tools/speed_map.py describes the format. */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "cluster.h"
#include "settings.h"
#include "speedlimit.h"

static int failures;
#define CHECK(c, ...) do { if (!(c)) { failures++; printf("FAIL %s:%d: ", __FILE__, __LINE__); \
                           printf(__VA_ARGS__); printf("\n"); } } while (0)

static char dir[] = "/tmp/test_speedlimitXXXXXX";

/* what the thread uses of the service; not started here */
const char *settings_dir(void) { return dir; }
int cluster_send_signal(int id, unsigned char value) { (void)id; (void)value; return 0; }
const char *cluster_last_error(void) { return ""; }

static unsigned char file[4096];
static size_t size;

static void put(const void *data, size_t n) { memcpy(file + size, data, n); size += n; }
static void p32(uint32_t v) { put(&v, 4); }
static void p16(int v) { int16_t s = (int16_t)v; put(&s, 2); }

static void set_crc(void)
{
    uint32_t crc = ~0u;
    for (size_t i = 96; i < size; i++) {
        crc ^= file[i];
        for (int k = 0; k < 8; k++)
            crc = crc & 1 ? 0xedb88320u ^ crc >> 1 : crc >> 1;
    }
    crc = ~crc;
    memcpy(file + 76, &crc, 4);
}

static void run(uint32_t road, int x1, int y1, int x2, int y2)
{
    unsigned char n[2] = {2, 0};
    p32(road); put(n, 2);
    p16(x1); p16(y1); p16(x2); p16(y2);
}

/* Two cells, (19.00..19.02, 47.50..47.51). In the first: Main street northwards
 * at x 500, 50 with the points and 30 against; a crossing one at y 500 without a
 * limit; a service way next to the street. The second: a one-way motorway. */
static void build(void)
{
    static const char names[] = "\0Main street\0Cross street";
    static const unsigned char rest[][4] = {{50, 30, 6, 0}, {0, 0, 6, 0}, {20, 20, 8, 0}, {255, 255, 0, 1}};
    static const uint32_t name_at[] = {1, 13, 0, 0};
    char region[32] = "test-land";
    size = 0;
    put("NACSPEED", 8); p16(1); p16(0); put(region, 32);
    p32(20261216); p32(1900000); p32(4750000); p32(2); p32(1); p32(4); p32(4 * 14); p32(sizeof names); p32(0);
    memset(file + size, 0, 16); size += 16;
    p32(0); p32(3 * 14); p32(4 * 14);
    run(0, 500, -10, 500, 1010);
    run(1, -10, 500, 1010, 500);
    run(2, 510, 0, 510, 400);
    run(3, 300, 0, 300, 1000);
    for (int i = 0; i < 4; i++) {
        p32(name_at[i]);
        put(rest[i], 4);
    }
    put(names, sizeof names);
    set_crc();
}

static char path[128];

static void save(void)
{
    FILE *f = fopen(path, "w");
    if (!f || fwrite(file, 1, size, f) != size || fclose(f))
        exit(2);
}

static double lat(int y) { return 47.5 + y * 1e-5; }
static double lon(int x) { return 19.0 + x * 1e-5; }

static void test_map(void)
{
    struct speedmap m;
    struct speedmap_match r;
    const char *why = "";
    build();
    save();
    CHECK(speedmap_open(&m, path, &why) == 0, "open: %s", why);
    CHECK(!strcmp(m.region, "test-land") && m.date == 20261216, "header");
    CHECK(speedmap_verify(&m, &why) == 0, "verify: %s", why);
    CHECK(speedmap_find(&m, lat(200), lon(503), 2, "", &r) == 1 && r.limit == 50 && !strcmp(r.name, "Main street") &&
              r.distance > 2 && r.distance < 2.6, "northwards: %d %s %.1f", r.limit, r.name, r.distance);
    CHECK(speedmap_find(&m, lat(200), lon(500), 182, "", &r) == 1 && r.limit == 30, "southwards: %d", r.limit);
    CHECK(speedmap_find(&m, lat(500), lon(500), 90, "", &r) == 1 && r.limit == 0 && !strcmp(r.name, "Cross street"),
          "the crossing, eastwards");
    CHECK(speedmap_find(&m, lat(499), lon(505), -1, "Main street", &r) == 1 && !strcmp(r.name, "Main street"),
          "the same street goes on");
    CHECK(speedmap_find(&m, lat(200), lon(507), 0, "", &r) == 1 && r.road == 0, "not the service way beside it");
    CHECK(speedmap_find(&m, lat(200), lon(800), 0, "", &r) == 0, "no road near");
    CHECK(speedmap_find(&m, lat(200), lon(1300), 0, "", &r) == 1 && r.limit == SPEEDMAP_NO_LIMIT && !r.name[0],
          "the other cell");
    CHECK(speedmap_find(&m, lat(200), lon(1300), 180, "", &r) == 0, "one-way");
    CHECK(speedmap_find(&m, lat(200), lon(2001), 0, "", &r) == 0 && speedmap_find(&m, 0, 0, 0, "", &r) == 0 &&
              speedmap_find(&m, lat(-1), lon(500), 0, "", &r) == 0, "outside");
    speedmap_close(&m);
}

static void refused(const char *what, const char *reason)
{
    struct speedmap m;
    struct speedmap_match r;
    const char *why = "";
    save();
    int bad = speedmap_open(&m, path, &why) < 0 || speedmap_verify(&m, &why) < 0;
    CHECK(bad && strstr(why, reason), "%s: %s", what, why);
    if (m.fd >= 0)                          /* read all the same, it must not crash */
        for (int x = 0; x < 2000; x += 50)
            speedmap_find(&m, lat(500), lon(x), 0, "", &r);
    speedmap_close(&m);
}

static void test_damaged(void)
{
    build(); file[0] = 'X'; refused("magic", "not a speed");
    build(); file[8] = 2; refused("format", "another version");
    build(); memcpy(file + 12, "../../etc", 9); refused("region", "header");
    build(); size--; refused("short", "size");
    build(); size = 50; refused("very short", "not a speed");
    build(); file[size - 3] ^= 1; refused("a letter", "checksum");
    build(); memset(file + 96, 0xff, 12); refused("the cells", "checksum");
    build(); memset(file + 108, 0xff, 4 * 14); refused("the runs", "checksum");
    build(); memset(file + 108 + 56, 0xff, 32); refused("the roads", "checksum");
}

static void test_message(void)
{
    unsigned char m[64];
    struct speedlimit_fix f = {0};
    uint32_t id = 0x2001, valid = 7;
    uint16_t len = 32;
    double at[2] = {47.5, 19.1};
    memset(m, 0, sizeof m);
    memcpy(m, &id, 4); memcpy(m + 8, &len, 2); memcpy(m + 18, at, 16); memcpy(m + 38, &valid, 4);
    CHECK(speedlimit_message(m, 42, &f) == 1 && f.lat == 47.5 && f.lon == 19.1 && f.position_valid == 7, "position");
    CHECK(speedlimit_message(m, 41, &f) == 0, "cut");
    at[0] = 1e300; memcpy(m + 18, at, 8);
    CHECK(speedlimit_message(m, 42, &f) == 1 && !f.position_valid, "no latitude");
    float speed = 13.9f, heading = 271;
    id = 0x2002; len = 24; valid = 5;
    memcpy(m, &id, 4); memcpy(m + 8, &len, 2); memcpy(m + 18, &speed, 4); memcpy(m + 26, &heading, 4);
    memcpy(m + 30, &valid, 4);
    CHECK(speedlimit_message(m, 34, &f) == 2 && f.speed == speed && f.heading == heading && f.course_valid == 5, "course");
    id = 0x2003; memcpy(m, &id, 4);
    CHECK(speedlimit_message(m, 34, &f) == 0 && speedlimit_message(m, 3, &f) == 0, "others");
}

static void test_choice(void)
{
    struct speedlimit_state s = {0};
    struct speedmap_match fifty = {.limit = 50, .name = "A"}, none = {.limit = 0, .name = "B"},
                          free_road = {.limit = SPEEDMAP_NO_LIMIT};
    struct speedlimit_input in = {.tomtom = 90, .tomtom_distance = -1};
    uint32_t t = 0xfffff000;                /* the clock wraps in between */
    CHECK(speedlimit_step(&s, &in, t) == 0xff && !s.have_fix, "no position yet: not TomTom's either");
    in = (struct speedlimit_input){.fix = 1, .speed = 10, .match = &fifty, .tomtom = 90, .tomtom_distance = 5};
    CHECK(speedlimit_step(&s, &in, t += 1000) == 50 && s.from == SPEEDLIMIT_FROM_MAP, "the map's");
    in.match = &none;
    CHECK(speedlimit_step(&s, &in, t += 1000) == 90 && s.from == SPEEDLIMIT_FROM_TOMTOM, "TomTom's");
    in.tomtom_distance = 400;
    CHECK(speedlimit_step(&s, &in, t += 1000) == 0xff, "TomTom is somewhere else");
    in.tomtom_distance = 5; in.tomtom = 0;
    CHECK(speedlimit_step(&s, &in, t += 1000) == 0xff, "nobody knows it");
    in.tomtom = 90; in.match = &free_road;
    CHECK(speedlimit_step(&s, &in, t += 1000) == 0xff && s.from == SPEEDLIMIT_FROM_MAP, "no limit: not TomTom's");
    in.match = &fifty;
    speedlimit_step(&s, &in, t += 1000);
    in.match = NULL;
    CHECK(speedlimit_step(&s, &in, t += 4000) == 50, "a gap in the map");
    CHECK(speedlimit_step(&s, &in, t += 4000) == 90, "off the map's roads");
    in.match = &fifty;
    speedlimit_step(&s, &in, t += 1000);
    in.match = &none; in.speed = 0.2f;
    CHECK(speedlimit_step(&s, &in, t += 60000) == 50, "standing: the same road");
    in.fix = 0;
    CHECK(speedlimit_step(&s, &in, t += 9000) == 50, "a tunnel");
    CHECK(speedlimit_step(&s, &in, t += 9000) == 90, "a longer one: TomTom's");
    CHECK(speedlimit_step(&s, &in, t += 120000) == 0xff && !s.have_fix, "no position for minutes");
}

static void test_texts(void)
{
    char text[512], old[128];
    speedlimit_state_text(text, sizeof text);
    CHECK(!strcmp(text, "Off"), "state: %s", text);
    unlink(path);
    speedlimit_maps_text(text, sizeof text);
    CHECK(strstr(text, "None"), "no maps: %s", text);
    build();
    save();
    strcpy(old, path);
    snprintf(path, sizeof path, "%s/speedmap/z.dat", dir);
    file[0] = 'X';
    save();
    speedlimit_maps_text(text, sizeof text);
    CHECK(!strcmp(text, "Test-land (2026-12-16), z.dat: not a speed limit map"), "maps: %s", text);
    char small[16];
    speedlimit_maps_text(small, sizeof small);
    CHECK(!strcmp(small, "Test-land (2026"), "cut: %s", small);
    unlink(path);
    unlink(old);
}

int main(void)
{
    if (!mkdtemp(dir))
        return 2;
    snprintf(path, sizeof path, "%s/speedmap", dir);
    mkdir(path, 0755);
    snprintf(path, sizeof path, "%s/speedmap/test-land.dat", dir);
    test_map();
    test_damaged();
    test_message();
    test_choice();
    test_texts();
    snprintf(path, sizeof path, "%s/speedmap", dir);
    rmdir(path);
    rmdir(dir);
    printf(failures ? "%d speedlimit test(s) failed\n" : "speedlimit tests passed\n", failures);
    return failures != 0;
}
