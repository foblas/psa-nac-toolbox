#include "nav.h"
#include "hash.h"

#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

struct item {
    int set;
    uint32_t ms;
    char json[NAV_MAX_MESSAGE];
};

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static struct item turn, distance;
static int focus_set, focus_mode;
static uint32_t focus_ms;
static unsigned long messages;
static char mon_path[sizeof(((struct sockaddr_un *)0)->sun_path)];

static uint32_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint32_t)(ts.tv_sec * 1000u + ts.tv_nsec / 1000000u);
}

/* Anything on the NAC may write to the socket, and the objects go into the
 * reply as they are: only one JSON object of printable text is taken, of a
 * type the hook sends. */
static int acceptable(const char *msg, int len)
{
    if (len < 2 || len >= NAV_MAX_MESSAGE || msg[0] != '{' || msg[len - 1] != '}')
        return 0;
    int depth = 0, in_string = 0;
    for (int i = 0; i < len; i++) {
        unsigned char c = (unsigned char)msg[i];
        if (c < 0x20 || c == 0x7f)
            return 0;
        if (in_string) {
            if (c == '\\' && i + 1 < len)
                i++;
            else if (c == '"')
                in_string = 0;
        } else if (c == '"') {
            in_string = 1;
        } else if (c == '{' || c == '[') {
            depth++;
        } else if (c == '}' || c == ']') {
            if (--depth < 0 || (depth == 0 && i != len - 1))
                return 0;
        }
    }
    return depth == 0 && !in_string;
}

static int has(const char *msg, const char *needle)
{
    return strstr(msg, needle) != NULL;
}

int nav_feed(const char *msg, int len, uint32_t now)
{
    char buf[NAV_MAX_MESSAGE];
    if (!acceptable(msg, len))
        return 0;
    memcpy(buf, msg, (size_t)len);
    buf[len] = 0;
    struct item *it = NULL;
    if (has(buf, "\"type\":\"turn\""))
        it = &turn;
    else if (has(buf, "\"type\":\"distance\""))
        it = &distance;
    else if (!has(buf, "\"type\":\"focus\"") && !has(buf, "\"type\":\"status\""))
        return 0;
    pthread_mutex_lock(&lock);
    messages++;
    if (it) {
        memcpy(it->json, buf, (size_t)len + 1);
        it->ms = now;
        it->set = 1;
    } else if (has(buf, "\"type\":\"focus\"")) {
        const char *m = strstr(buf, "\"mode\":");
        focus_mode = m ? atoi(m + 7) : 0;
        focus_ms = now;
        focus_set = 1;
    }
    pthread_mutex_unlock(&lock);
    return 1;
}

static size_t put_item(char *out, const char *name, const struct item *it, uint32_t now)
{
    if (!it->set)
        return (size_t)sprintf(out, ",\"%s\":null,\"%sAgeMs\":null", name, name);
    return (size_t)sprintf(out, ",\"%s\":%s,\"%sAgeMs\":%u", name, it->json, name, (unsigned)(now - it->ms));
}

char *nav_reply(uint32_t now)
{
    char *out = malloc(256 + 2 * NAV_MAX_MESSAGE);
    if (!out)
        return NULL;
    pthread_mutex_lock(&lock);
    int active = turn.set && now - turn.ms < NAV_STALE_MS &&
                 !(focus_set && focus_mode == 1 && (int32_t)(focus_ms - turn.ms) >= 0);
    size_t n = (size_t)sprintf(out, "{\"ok\":true,\"data\":{\"source\":\"android-auto\",\"active\":%s,\"messages\":%lu",
                               active ? "true" : "false", messages);
    n += put_item(out + n, "turn", &turn, now);
    n += put_item(out + n, "distance", &distance, now);
    if (focus_set)
        n += (size_t)sprintf(out + n, ",\"focus\":%d,\"focusAgeMs\":%u", focus_mode, (unsigned)(now - focus_ms));
    else
        n += (size_t)sprintf(out + n, ",\"focus\":null,\"focusAgeMs\":null");
    strcpy(out + n, "}}");
    pthread_mutex_unlock(&lock);
    return out;
}

/* "key":123 in one of the hook's objects; -1 when missing */
static int json_int(const char *json, const char *key)
{
    char k[48];
    snprintf(k, sizeof k, "\"%s\":", key);
    const char *p = strstr(json, k);
    return p ? atoi(p + strlen(k)) : -1;
}

static void put_utf8(char *out, size_t size, size_t *n, unsigned cp)
{
    unsigned char b[4];
    size_t len = cp < 0x80 ? 1 : cp < 0x800 ? 2 : 3;
    if (len == 1) b[0] = (unsigned char)cp;
    else if (len == 2) { b[0] = (unsigned char)(0xc0 | cp >> 6); b[1] = (unsigned char)(0x80 | (cp & 0x3f)); }
    else { b[0] = (unsigned char)(0xe0 | cp >> 12); b[1] = (unsigned char)(0x80 | ((cp >> 6) & 0x3f));
           b[2] = (unsigned char)(0x80 | (cp & 0x3f)); }
    if (*n + len < size) { memcpy(out + *n, b, len); *n += len; }
}

/* "key":"text" with its escapes undone (\" \\ \/ \uXXXX; UTF-8 passes as it is) */
static void json_str(const char *json, const char *key, char *out, size_t size)
{
    char k[48];
    size_t n = 0;
    snprintf(k, sizeof k, "\"%s\":\"", key);
    const char *p = strstr(json, k);
    if (p)
        for (p += strlen(k); *p && *p != '"'; p++) {
            if (*p == '\\' && p[1] == 'u' && p[2] && p[3] && p[4] && p[5]) {
                char hex[5] = {p[2], p[3], p[4], p[5], 0};
                put_utf8(out, size, &n, (unsigned)strtoul(hex, NULL, 16));
                p += 5;
                continue;
            }
            if (*p == '\\' && p[1])
                p++;
            if (n + 1 < size)
                out[n++] = *p;
        }
    out[n] = 0;
}

char *nav_image_reply(const char *image_path)
{
    FILE *f = fopen(image_path ? image_path : NAV_IMAGE, "rb");
    unsigned char *png = f ? malloc(NAV_IMAGE_MAX + 1) : NULL;
    size_t n = png ? fread(png, 1, NAV_IMAGE_MAX + 1, f) : 0;
    if (f)
        fclose(f);
    int seq = -1;
    pthread_mutex_lock(&lock);
    if (turn.set)
        seq = json_int(turn.json, "imageSeq");
    pthread_mutex_unlock(&lock);

    static const unsigned char signature[8] = {0x89, 'P', 'N', 'G', '\r', '\n', 0x1a, '\n'};
    char *out;
    if (!png || n < 24 || n > NAV_IMAGE_MAX || memcmp(png, signature, 8) != 0) {
        out = strdup("{\"ok\":true,\"data\":{\"seq\":null,\"png\":null}}");
    } else {
        unsigned w = (unsigned)png[16] << 24 | (unsigned)png[17] << 16 | (unsigned)png[18] << 8 | png[19];
        unsigned h = (unsigned)png[20] << 24 | (unsigned)png[21] << 16 | (unsigned)png[22] << 8 | png[23];
        size_t size = 4 * ((n + 2) / 3) + 200;
        out = malloc(size);
        if (out) {
            int k = snprintf(out, size, "{\"ok\":true,\"data\":{\"seq\":%d,\"type\":\"image/png\",\"width\":%u,"
                             "\"height\":%u,\"bytes\":%zu,\"png\":\"", seq < 0 ? 0 : seq, w, h, n);
            base64(png, n, out + k);
            strcat(out + k, "\"}}");
        }
    }
    free(png);
    return out;
}

void nav_snapshot(struct nav_state *s, uint32_t now)
{
    pthread_mutex_lock(&lock);
    s->active = turn.set && now - turn.ms < NAV_STALE_MS &&
                !(focus_set && focus_mode == 1 && (int32_t)(focus_ms - turn.ms) >= 0);
    s->turn_age = turn.set ? now - turn.ms : 0;
    s->distance_age = distance.set ? now - distance.ms : 0;
    s->released = focus_set && focus_mode == 1 && (int32_t)(focus_ms - turn.ms) >= 0;
    s->event = turn.set ? json_int(turn.json, "event") : -1;
    s->side = turn.set ? json_int(turn.json, "side") : -1;
    s->number = turn.set ? json_int(turn.json, "number") : -1;
    s->angle = turn.set ? json_int(turn.json, "angle") : -1;
    int distance_fresh = distance.set && now - distance.ms < NAV_STALE_MS;
    s->meters = distance_fresh ? json_int(distance.json, "meters") : -1;
    s->distance_for_turn = distance_fresh && (int32_t)(distance.ms - turn.ms) >= 0;
    s->meters_ms = distance_fresh ? distance.ms : 0;
    s->dest_meters = distance_fresh ? json_int(distance.json, "destMeters") : -1;
    s->eta[0] = 0;
    if (distance_fresh)
        json_str(distance.json, "eta", s->eta, sizeof s->eta);
    s->road[0] = 0;
    s->lanes[0] = 0;
    if (turn.set) {
        json_str(turn.json, "road", s->road, sizeof s->road);
        json_str(turn.json, "lanes", s->lanes, sizeof s->lanes);
    }
    pthread_mutex_unlock(&lock);
}

static void *reader_thread(void *arg)
{
    int fd = (int)(intptr_t)arg;
    int mon = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    struct sockaddr_un to;
    memset(&to, 0, sizeof to);
    to.sun_family = AF_UNIX;
    snprintf(to.sun_path, sizeof to.sun_path, "%s", mon_path);
    char buf[NAV_MAX_MESSAGE + 1];
    for (;;) {
        ssize_t n = recv(fd, buf, sizeof buf, 0);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            fprintf(stderr, "nav: recv: %s\n", strerror(errno));
            sleep(1);
            continue;
        }
        if (n == 0 || n > NAV_MAX_MESSAGE)
            continue;
        if (nav_feed(buf, (int)n, now_ms()) && mon >= 0)
            sendto(mon, buf, (size_t)n, MSG_DONTWAIT, (struct sockaddr *)&to, sizeof to);  /* nobody: dropped */
    }
    return NULL;
}

void nav_start(const char *socket_path)
{
    if (!socket_path || !*socket_path)
        return;
    struct sockaddr_un sun;
    memset(&sun, 0, sizeof sun);
    sun.sun_family = AF_UNIX;
    if (strlen(socket_path) + strlen(NAV_MON_SUFFIX) >= sizeof sun.sun_path) {
        fprintf(stderr, "nav: socket path too long: %s\n", socket_path);
        return;
    }
    snprintf(sun.sun_path, sizeof sun.sun_path, "%s", socket_path);
    snprintf(mon_path, sizeof mon_path, "%s%s", socket_path, NAV_MON_SUFFIX);
    int fd = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    unlink(socket_path);
    if (fd < 0 || bind(fd, (struct sockaddr *)&sun, sizeof sun) < 0) {
        fprintf(stderr, "nav: can't bind %s: %s\n", socket_path, strerror(errno));
        if (fd >= 0)
            close(fd);
        return;
    }
    chmod(socket_path, 0666);  /* the Android Auto service runs as user conaap */
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    pthread_attr_setstacksize(&attr, 64 * 1024);
    pthread_t t;
    if (pthread_create(&t, &attr, reader_thread, (void *)(intptr_t)fd) != 0) {
        fprintf(stderr, "nav: no thread\n");
        close(fd);
    }
    pthread_attr_destroy(&attr);
}
