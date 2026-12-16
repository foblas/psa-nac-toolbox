/* The speed limit in 0x1E9 from OpenStreetMap: see speedlimit.h */
#define _GNU_SOURCE
#include "speedlimit.h"

#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <mqueue.h>
#include <poll.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "../../../common/wire.h"
#include "cluster.h"
#include "navmute.h"
#include "sensor.h"
#include "settings.h"

#define MAX_MAPS 16
#define RETRY_MS 5000
#define SETTLE_US 50000         /* a position's course comes right after it */
#define ASK_MS 10000            /* TomTom's position again, after it didn't answer */
#define GIVE_UP_MS 30000        /* no receiver: the limit back to the NAC's navigation */
#define SILENT_MS 30000         /* no message at all: connect again */
#define MAPS_MS 5000            /* looking for changed maps */
#define PATCH_MS 5000           /* a restarted NavigationApp */
#define REPEAT_MS 10000         /* the value again, e.g. after SensorFramework restarted */
#define REPEAT_OVER_MS 1000     /* where NavigationApp goes on sending its own */
#define LOG_MAX (3 * 1024 * 1024)

#define TOMTOM_MATCH "type='signal',interface='com.tomtom.mapdataaccess.MapDataAccessControl',member='SpeedLimitChanged'"
#define TOMTOM_POSITION "org.genivi.navigationcore.MapMatchedPosition"

static uint32_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint32_t)(ts.tv_sec * 1000u + ts.tv_nsec / 1000000u);
}

/* ---- which limit ------------------------------------------------------------ */

int speedlimit_step(struct speedlimit_state *s, const struct speedlimit_input *in, uint32_t now)
{
    if (in->fix) {
        s->have_fix = 1;
        s->fix_at = now;
        s->tomtom_agrees = in->tomtom_distance >= 0 && in->tomtom_distance <= SPEEDLIMIT_AGREE;
        if (in->speed < SPEEDLIMIT_MOVING && s->have_road) {
            s->road_at = now;           /* standing: still the same road */
        } else if (in->match) {
            s->have_road = 1;
            s->road_at = now;
            s->limit = in->match->limit;
            snprintf(s->name, sizeof s->name, "%s", in->match->name);
        } else if (s->have_road && now - s->road_at > SPEEDLIMIT_HOLD_MS) {
            s->have_road = 0;
        }
    }
    uint32_t age = s->have_fix ? now - s->fix_at : 0;
    if (age > SPEEDLIMIT_GPS_MS)
        s->have_road = 0;
    if (age > SPEEDLIMIT_TUNNEL_MS)
        s->have_fix = s->tomtom_agrees = 0;

    s->from = SPEEDLIMIT_FROM_NONE;
    if (s->have_road && s->limit != SPEEDMAP_UNKNOWN) {
        s->from = SPEEDLIMIT_FROM_MAP;
        return s->limit == SPEEDMAP_NO_LIMIT ? SPEEDLIMIT_NONE : s->limit;
    }
    if (s->tomtom_agrees && in->tomtom > 0 && in->tomtom < SPEEDLIMIT_NONE) {
        s->from = SPEEDLIMIT_FROM_TOMTOM;
        return in->tomtom;
    }
    return SPEEDLIMIT_NONE;
}

/* u32 id, u32 ms, u16 length, then the data, nothing aligned */
int speedlimit_message(const unsigned char *d, size_t size, struct speedlimit_fix *fix)
{
    uint32_t id;
    uint16_t len;
    if (size < 10)
        return 0;
    memcpy(&id, d, 4);
    memcpy(&len, d + 8, 2);
    if (len > size - 10)
        return 0;
    d += 10 + 8;                        /* after the time, u64 ms */
    if (id == 0x2001 && len == 32) {
        memcpy(&fix->lat, d, 8);
        memcpy(&fix->lon, d + 8, 8);
        memcpy(&fix->position_valid, d + 20, 4);
        if (!isfinite(fix->lat) || !isfinite(fix->lon) || fabs(fix->lat) > 90 || fabs(fix->lon) > 180)
            fix->position_valid = 0;
        return 1;
    }
    if (id == 0x2002 && len == 24) {
        memcpy(&fix->speed, d, 4);
        memcpy(&fix->heading, d + 8, 4);
        memcpy(&fix->course_valid, d + 12, 4);
        if (!isfinite(fix->speed) || !isfinite(fix->heading) || fix->heading < 0 || fix->heading > 360)
            fix->course_valid = 0;
        return 2;
    }
    return 0;
}

/* ---- what the settings page shows --------------------------------------------- */

static pthread_mutex_t text_lock = PTHREAD_MUTEX_INITIALIZER;
static char state_text[256] = "Off";

static void set_state(const char *format, ...)
{
    va_list args;
    va_start(args, format);
    pthread_mutex_lock(&text_lock);
    vsnprintf(state_text, sizeof state_text, format, args);
    pthread_mutex_unlock(&text_lock);
    va_end(args);
}

void speedlimit_state_text(char *out, size_t size)
{
    pthread_mutex_lock(&text_lock);
    snprintf(out, size, "%s", state_text);
    pthread_mutex_unlock(&text_lock);
}

static int map_name(const char *name)
{
    size_t n = strlen(name);
    return n > 4 && name[0] != '.' && !strcmp(name + n - 4, ".dat");
}

static int by_name(const struct dirent **a, const struct dirent **b)
{
    return strcmp((*a)->d_name, (*b)->d_name);
}

static int is_map(const struct dirent *e)
{
    return map_name(e->d_name);
}

void speedlimit_maps_text(char *out, size_t size)
{
    char dir[512], path[800];
    struct dirent **list;
    size_t used = 0;
    out[0] = '\0';
    snprintf(dir, sizeof dir, "%s/" SPEEDLIMIT_MAPS, settings_dir());
    int n = scandir(dir, &list, is_map, by_name);
    for (int i = 0; i < n; i++) {
        struct speedmap m;
        const char *why;
        snprintf(path, sizeof path, "%s/%s", dir, list[i]->d_name);
        const char *sep = used ? ", " : "";
        int k;
        if (speedmap_open(&m, path, &why) == 0) {
            m.region[0] = (char)toupper((unsigned char)m.region[0]);
            k = snprintf(out + used, size - used, "%s%s (%04u-%02u-%02u)", sep, m.region, m.date / 10000,
                         m.date / 100 % 100, m.date % 100);
            speedmap_close(&m);
        } else {
            k = snprintf(out + used, size - used, "%s%s: %s", sep, list[i]->d_name, why);
        }
        used = k > 0 && (size_t)k < size - used ? used + (size_t)k : size - 1;
        free(list[i]);
        if (used == size - 1) {
            while (++i < n)
                free(list[i]);
            break;
        }
    }
    if (n >= 0)
        free(list);
    if (!used)
        snprintf(out, size, "None. Copy a nac-speedmap file to a USB drive");
}

int speedlimit_check_file(const char *path)
{
    struct speedmap m;
    const char *why;
    if (speedmap_open(&m, path, &why) < 0 || speedmap_verify(&m, &why) < 0) {
        printf("%s\n", why);
        speedmap_close(&m);
        return 1;
    }
    printf("%s %08u\n", m.region, m.date);
    speedmap_close(&m);
    return 0;
}

/* ---- the maps ------------------------------------------------------------------ */

static struct speedmap maps[MAX_MAPS];
static int nmaps;

static void close_maps(void)
{
    while (nmaps)
        speedmap_close(&maps[--nmaps]);
}

/* Opens the maps when the folder changed (the updater renames a new one into it) */
static void look_for_maps(struct timespec *seen)
{
    char dir[512], path[800];
    struct dirent **list;
    struct stat st;
    snprintf(dir, sizeof dir, "%s/" SPEEDLIMIT_MAPS, settings_dir());
    if (stat(dir, &st) != 0)
        memset(&st, 0, sizeof st);
    if (!memcmp(&st.st_mtim, seen, sizeof *seen))
        return;
    *seen = st.st_mtim;
    close_maps();
    int n = scandir(dir, &list, is_map, by_name);
    for (int i = 0; i < n; i++) {
        const char *why;
        snprintf(path, sizeof path, "%s/%s", dir, list[i]->d_name);
        free(list[i]);
        if (nmaps == MAX_MAPS)
            continue;
        if (speedmap_open(&maps[nmaps], path, &why) < 0) {
            fprintf(stderr, "speedlimit: %s: %s\n", path, why);
            continue;
        }
        fprintf(stderr, "speedlimit: map %s, %u\n", maps[nmaps].region, maps[nmaps].date);
        nmaps++;
    }
    if (n >= 0)
        free(list);
}

/* The best road of all maps: countries overlap a little at their borders */
static int find_road(double lat, double lon, double heading, const char *previous, struct speedmap_match *best)
{
    int found = 0;
    for (int i = 0; i < nmaps; i++) {
        struct speedmap_match m;
        if (speedmap_find(&maps[i], lat, lon, heading, previous, &m) == 1 &&
            (!found || m.cost < best->cost || (m.cost == best->cost && !best->limit))) {
            *best = m;
            found = 1;
        }
    }
    return found;
}

/* ---- the positions ------------------------------------------------------------- */

static struct dbus_bus sensor = {.fd = -1};     /* the queue lives as long as this */
static struct dbus_bus signals = {.fd = -1};    /* TomTom's limit */
static struct dbus_bus calls = {.fd = -1};      /* TomTom's position */
static mqd_t queue = (mqd_t)-1;

static void disconnect_sensor(void)
{
    if (queue != (mqd_t)-1)
        mq_close(queue);
    queue = (mqd_t)-1;
    dbus_close(&sensor);
}

static int connect_gnss(char *why, size_t size)
{
    char name[64];
    struct dbus_buffer body;
    if (sensor_connect("getGNSSSockAddress", &sensor, name, sizeof name, why, size) < 0)
        return -1;
    queue = mq_open(name, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
    if (queue == (mqd_t)-1) {
        snprintf(why, size, "queue %s: %s", name, strerror(errno));
        disconnect_sensor();
        return -1;
    }
    memset(&body, 0, sizeof body);
    dbus_put_u32(&body, 8);
    dbus_put_u32(&body, 0x2001);
    dbus_put_u32(&body, 0x2002);
    if (dbus_call_why(&sensor, NULL, "/com/contiautomotive/sensorserver", "com.contiautomotive.sensor.ISensorServer",
                      "registerFor", "ai", &body, NULL, why, size) < 0) {
        disconnect_sensor();
        return -1;
    }
    return 0;
}

static double read_double(struct rd *r)
{
    double v = 0;
    dbus_align(r, 8);
    if (r->bad || r->i + 8 > r->n) {
        r->bad = 1;
        return 0;
    }
    memcpy(&v, r->d + r->i, 8);
    r->i += 8;
    return v;
}

/* TomTom's limit from its signal, in km/h: 1 when m was one */
static int tomtom_limit(struct dbus_message *m, int *kmh)
{
    if (m->type != 4 || strcmp(m->member, "SpeedLimitChanged") || strcmp(m->signature, "d"))
        return 0;
    double v = read_double(&m->body) * 3.6;
    if (m->body.bad)
        return 0;
    *kmh = v > 0 && v < 254.5 ? (int)(v + 0.5) : 0;
    return 1;
}

/* How far TomTom thinks the car is from here; negative: it doesn't say */
static double tomtom_distance(double lat, double lon)
{
    struct dbus_message reply;
    struct dbus_buffer body;
    double at[2];
    int have = 0;
    if (calls.fd < 0 && dbus_open(&calls) < 0)
        return -1;
    memset(&body, 0, sizeof body);
    dbus_put_u32(&body, 4);             /* LATITUDE 160 and LONGITUDE 161, two u16 */
    dbus_put_u32(&body, 160 | 161 << 16);
    if (dbus_call(&calls, TOMTOM_POSITION, "/org/genivi/navigationcore", TOMTOM_POSITION, "GetPosition", "aq",
                  &body, &reply) < 0) {
        dbus_close(&calls);
        return -1;
    }
    struct rd r = dbus_array(&reply.body, 8);   /* a{qv} */
    while (!r.bad && r.i < r.n) {
        dbus_align(&r, 8);
        unsigned key = dbus_byte(&r);
        key |= dbus_byte(&r) << 8;
        /* the variant: its signature, "d" here */
        if (dbus_byte(&r) != 1 || dbus_byte(&r) != 'd' || dbus_byte(&r) != 0)
            break;
        double v = read_double(&r);
        if (!r.bad && (key == 160 || key == 161)) {
            at[key - 160] = v;
            have |= 1 << (key - 160);
        }
    }
    dbus_free(&reply);
    return have == 3 ? speedmap_distance(lat, lon, at[0], at[1]) : -1;
}

/* ---- the thread ---------------------------------------------------------------- */

static int conf_on(const char *text, const char *key)
{
    int on = 0;
    for (const char *line = text; line && *line; line = strchr(line, '\n'), line = line ? line + 1 : NULL) {
        char k[32], v[32];
        if (sscanf(line, " %31[A-Z_] = %31[0-9]", k, v) == 2 && !strcmp(k, key))
            on = !strcmp(v, "1");
    }
    return on;
}

static void read_conf(int *enabled, int *logging)
{
    char path[512], text[4096];
    snprintf(path, sizeof path, "%s/" SPEEDLIMIT_CONF, settings_dir());
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    ssize_t n = fd < 0 ? -1 : read(fd, text, sizeof text - 1);
    if (fd >= 0)
        close(fd);
    text[n > 0 ? n : 0] = '\0';
    *enabled = conf_on(text, "ENABLED");
    *logging = conf_on(text, "LOG");
}

static FILE *log_file;

static void close_log(void)
{
    if (log_file)
        fclose(log_file);
    log_file = NULL;
}

static void write_log(const struct speedlimit_fix *fix, const struct speedmap_match *m, const struct speedlimit_input *in,
                      const struct speedlimit_state *s, int value, int patched)
{
    if (log_file && ftell(log_file) > LOG_MAX) {
        close_log();
        rename(SPEEDLIMIT_LOG, SPEEDLIMIT_LOG ".1");
    }
    if (!log_file) {
        int fd = open(SPEEDLIMIT_LOG, O_WRONLY | O_CREAT | O_APPEND | O_NOFOLLOW | O_CLOEXEC, 0600);
        log_file = fd < 0 ? NULL : fdopen(fd, "a");
        if (!log_file) {
            if (fd >= 0)
                close(fd);
            return;
        }
        fprintf(log_file, "time ms,lat,lon,valid,speed m/s,heading,valid,map limit,metres,road,tomtom limit,"
                          "tomtom metres,from,sent,navigation\n");
    }
    fprintf(log_file, "%u,%.6f,%.6f,%u,%.1f,%.0f,%u,", (unsigned)now_ms(), fix->lat, fix->lon, fix->position_valid,
            fix->speed, fix->heading, fix->course_valid);
    if (m)
        fprintf(log_file, "%d,%.1f,%s,", m->limit, m->distance, m->name);
    else
        fprintf(log_file, ",,,");
    fprintf(log_file, "%d,%.0f,%s,%d,%s\n", in->tomtom, in->tomtom_distance,
            s->from == SPEEDLIMIT_FROM_MAP ? "map" : s->from == SPEEDLIMIT_FROM_TOMTOM ? "tomtom" : "-", value,
            patched ? "ours" : "its own");
    fflush(log_file);
}

struct sender {
    int sent;                           /* -1: nothing yet */
    uint32_t sent_at, patch_at;
    int patched, tried, failing;
};

/* NavigationApp sends the value itself, and it goes out now when it changed */
static void send_value(struct sender *o, int value, uint32_t now)
{
    int changed = value != o->sent;
    if (changed || !o->tried || now - o->patch_at >= PATCH_MS) {
        const char *why = "";
        int got = navspeed_set(value, &why) > 0;
        if (!o->tried || got != o->patched) {
            if (got)
                fprintf(stderr, "speedlimit: the NAC's own navigation sends this limit too\n");
            else
                fprintf(stderr, "speedlimit: the NAC's own navigation goes on sending its own limit: %s\n", why);
        }
        o->patched = got;
        o->tried = 1;
        o->patch_at = now;
    }
    if (!changed && now - o->sent_at < (o->failing ? RETRY_MS : o->patched ? REPEAT_MS : REPEAT_OVER_MS))
        return;
    int failed = cluster_send_signal(SPEEDLIMIT_SIGNAL, (unsigned char)value) != 0;
    if (failed && !o->failing)
        fprintf(stderr, "speedlimit: the limit can't be sent: %s\n", cluster_last_error());
    o->failing = failed;
    o->sent = value;
    o->sent_at = now;
}

static void show_state(const struct speedlimit_state *s, int value, int failing)
{
    if (failing)
        set_state("The limit can't be sent to the car");
    else if (s->from == SPEEDLIMIT_FROM_MAP && value != SPEEDLIMIT_NONE)
        set_state("%d km/h from the map%s%.100s", value, s->name[0] ? ": " : "", s->name);
    else if (s->from == SPEEDLIMIT_FROM_MAP)
        set_state("No limit on this road%s%.100s", s->name[0] ? ": " : "", s->name);
    else if (s->from == SPEEDLIMIT_FROM_TOMTOM)
        set_state("%d km/h from the NAC's own navigation", value);
    else if (!s->have_fix)
        set_state("Waiting for a GPS position");
    else if (!nmaps)
        set_state("No map installed");
    else
        set_state("The limit isn't known here");
}

/* Until it is switched off */
static void run(int *logging)
{
    struct speedlimit_state state = {0};
    struct speedlimit_fix fix = {0};
    struct sender out = {.sent = -1};
    struct timespec maps_seen = {.tv_sec = -1};
    unsigned char *message = malloc(8192);
    char previous[128] = "", why[320] = "", said[320] = "";
    int tomtom = 0, enabled = 1;
    uint32_t maps_at = 0, retry_at = now_ms(), events_at = retry_at, heard_at = 0;
    uint32_t alive_at = retry_at, ask_at = retry_at;
    int given_up = 0;
    if (!message)
        return;
    look_for_maps(&maps_seen);
    set_state("Waiting for a GPS position");
    while (enabled) {
        uint32_t now = now_ms();
        if (now - maps_at >= MAPS_MS) {
            look_for_maps(&maps_seen);
            maps_at = now;
        }
        if (sensor.fd < 0 && (int32_t)(now - retry_at) >= 0) {
            if (connect_gnss(why, sizeof why) == 0) {
                fprintf(stderr, "speedlimit: connected to the satellite receiver\n");
                said[0] = '\0';
                heard_at = now_ms();
            } else if (strcmp(why, said)) {
                fprintf(stderr, "speedlimit: no positions, retrying: %s\n", why);
                strcpy(said, why);
            }
            retry_at = now_ms() + RETRY_MS;
        }
        if (signals.fd < 0 && (int32_t)(now - events_at) >= 0) {
            if (dbus_open(&signals) == 0 && dbus_add_match(&signals, TOMTOM_MATCH) < 0)
                dbus_close(&signals);
            events_at = now_ms() + RETRY_MS;
        }

        /* poll() skips the ones that aren't open */
        struct pollfd wait[] = {{.fd = (int)queue, .events = POLLIN},
                                {.fd = sensor.fd, .events = POLLIN},
                                {.fd = signals.fd, .events = POLLIN}};
        poll(wait, 3, 1000);
        int got_fix = 0, got_message = 0;
        if (queue != (mqd_t)-1 && wait[0].revents) {
            ssize_t n;
            usleep(SETTLE_US);
            while ((n = mq_receive(queue, (char *)message, 8192, NULL)) >= 0) {
                int kind = speedlimit_message(message, (size_t)n, &fix);
                got_fix |= kind == 1 && (fix.position_valid & 3) == 3;
                got_message |= kind == 1;
                heard_at = now_ms();
            }
        }
        struct dbus_message m;
        int lost = 0;
        if (sensor.fd >= 0 && wait[1].revents) {
            int got = dbus_read(&sensor, &m, 100);
            if (got > 0)
                dbus_free(&m);
            lost = got < 0;
        }
        now = now_ms();
        if (sensor.fd >= 0 && (lost || now - heard_at > SILENT_MS)) {
            fprintf(stderr, "speedlimit: the satellite receiver's connection ended\n");
            disconnect_sensor();
            retry_at = now + RETRY_MS;
        }
        if (signals.fd >= 0 && wait[2].revents) {
            int got = dbus_read(&signals, &m, 100);
            if (got > 0) {
                tomtom_limit(&m, &tomtom);
                dbus_free(&m);
            } else if (got < 0) {
                dbus_close(&signals);
                tomtom = 0;
                events_at = now + RETRY_MS;
            }
        }

        struct speedmap_match match;
        struct speedlimit_input in = {.fix = got_fix, .tomtom = tomtom, .tomtom_distance = -1};
        int found = 0;
        if (got_fix) {
            int moving = (fix.course_valid & 5) == 5 && fix.speed >= SPEEDLIMIT_MOVING;
            in.speed = fix.course_valid & 1 ? fix.speed : SPEEDLIMIT_MOVING;
            found = find_road(fix.lat, fix.lon, moving ? fix.heading : -1, previous, &match);
            if (found) {
                in.match = &match;
                if (match.name[0] && moving)
                    strcpy(previous, match.name);
            }
            if (tomtom && (int32_t)(now - ask_at) >= 0) {
                in.tomtom_distance = tomtom_distance(fix.lat, fix.lon);
                if (in.tomtom_distance < 0)
                    ask_at = now_ms() + ASK_MS;
            }
        }
        read_conf(&enabled, logging);
        if (sensor.fd >= 0)
            alive_at = now;
        if (now - alive_at > GIVE_UP_MS) {
            /* Better TomTom's limit than none for good */
            if (!given_up) {
                fprintf(stderr, "speedlimit: no satellite receiver, the limit is the NAC's own navigation's\n");
                navspeed_set(-1, NULL);
                cluster_send_signal(SPEEDLIMIT_SIGNAL, (unsigned char)(tomtom ? tomtom : SPEEDLIMIT_NONE));
                memset(&out, 0, sizeof out);
                out.sent = -1;
                set_state("The GPS receiver doesn't answer");
            }
            given_up = 1;
            continue;
        }
        given_up = 0;
        int value = speedlimit_step(&state, &in, now);
        send_value(&out, value, now);
        show_state(&state, value, out.failing);
        if (*logging && got_message)
            write_log(&fix, found ? &match : NULL, &in, &state, value, out.patched);
        else if (!*logging)
            close_log();
    }

    /* everything as it was */
    navspeed_set(-1, NULL);
    cluster_send_signal(SPEEDLIMIT_SIGNAL, (unsigned char)(tomtom ? tomtom : SPEEDLIMIT_NONE));
    disconnect_sensor();
    dbus_close(&signals);
    dbus_close(&calls);
    close_maps();
    close_log();
    free(message);
}

static void *limit_thread(void *arg)
{
    (void)arg;
    int enabled = 0, logging = 0;
    /* one that crashed left its number in NavigationApp */
    if (navspeed_set(-1, NULL) == 2)
        fprintf(stderr, "speedlimit: the NAC's own navigation sends its own limit again\n");
    for (;;) {
        read_conf(&enabled, &logging);
        if (enabled) {
            fprintf(stderr, "speedlimit: on\n");
            run(&logging);
            set_state("Off");
            fprintf(stderr, "speedlimit: off\n");
        }
        sleep(1);
    }
    return NULL;
}

void speedlimit_start(void)
{
    pthread_attr_t attr;
    pthread_t t;
    pthread_attr_init(&attr);
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    pthread_attr_setstacksize(&attr, 128 * 1024);
    if (pthread_create(&t, &attr, limit_thread, NULL) != 0)
        fprintf(stderr, "speedlimit: no thread\n");
    pthread_attr_destroy(&attr);
}
